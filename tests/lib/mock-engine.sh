#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/mock-engine.sh
# Purpose     : Qualify engine transport, media, staging, and destination contracts.
# ==============================================================================

# Caller-owned globals: declare names without assigning values or changing
# their existing readonly/export/array attributes, including function sourcing.
declare -g \
    TEST_ROOT TEST_ROOT_FD TEST_ROOT_IDENTITY GUI_UNDER_TEST OUTPUT_DIR \
    PROJECT_DIR MOCK_PLAN_CALL_LOG MOCK_POST_CALL_LOG \
    MOCK_ARG_LOG MOCK_ARIA2_ARG_LOG MOCK_PLAN_ARG_LOG \
    ASSERT_STDOUT ASSERT_STDERR ASSERT_OUTPUT \
    MOCK_BIN MOCK_GROUP

# Sourced by mock-integration.sh in the same Bash process. Helpers and tests
# share its PROJECT_DIR, private TEST_ROOT paths, command doubles and assertions;
# invocation remains under the entry point's options, traps and group dispatch.

# Require exactly one comparison on the current producer invocation. A
# missing observer, an unreadable input and a mismatch all fail closed.
assert_result_input_observed() {
    local receipt="${MOCK_POST_CALL_LOG}.comparison"
    local -a comparison
    [[ -f ${receipt} && ! -L ${receipt} ]] || test_error 'Missing initial result record receipt.'
    if printf '0\n' | cmp -s -- - "${receipt}"; then
        return 0
    else
        comparison=("${PIPESTATUS[@]}")
    fi
    # Only a clean inequality permits another read to classify the mismatch.
    if ((comparison[0] == 0 && comparison[1] == 1)) && printf '1\n' | cmp -s -- - "${receipt}"; then
        fail 'Mismatched initial result record.'
    fi
    test_error 'Cannot verify initial result record receipt.'
}

# Apply a restrictive caller mask only to the engine under test. The public
# media mode must not depend on the launching terminal's default permissions.
run_mock_engine_with_private_umask() (
    umask 077 || exit 2
    exec "$@"
)

# The engine publishes exactly its normalized filesystem path and one LF.
# The audio scenario also supplies the private receipt from its structural probe.
assert_mock_result_path() {
    (($# == 3 || $# == 4)) || test_error "assert_mock_result_path requires 3 or 4 arguments; got $#."
    local record=$1 expected=$2 label=$3
    local media_identity='' status=0
    assert_readable_file "${record}" "${label}"
    [[ -n ${expected} && ${expected} != *$'\n'* ]] \
        || test_error "${label}: expected a single nonempty result path."

    media_identity=$(
        python3 -IB - "${record}" "${expected}" "${@:4}" <<'PY_RESULT_PATH'
import os
import sys

expected = os.fsencode(sys.argv[2]) + b"\n"
try:
    with open(sys.argv[1], "rb") as stream:
        record = stream.read(len(expected) + 1)
    if record != expected:
        raise SystemExit(3)
    if len(sys.argv) == 4:
        media = os.stat(record[:-1])
        print(f"{media.st_dev}:{media.st_ino}")
except OSError:
    raise SystemExit(2)
PY_RESULT_PATH
    ) || status=$?
    case ${status} in
        0) ;;
        3) fail "${label}: result record must contain exactly the expected path and one LF" ;;
        *) test_error "${label}: cannot verify the result path record (status ${status})." ;;
    esac
    if (($# == 4)); then
        local -a probe_identity=()
        read_arguments "$4" probe_identity
        assert_equals 1 "${#probe_identity[@]}" 'exactly one FFprobe audio file identity'
        # A malformed receipt cannot identify a file. Keep its private bytes out of diagnostics.
        local decimal='(0|[123456789][0123456789]*)'
        [[ ${probe_identity[0]} =~ ^${decimal}:${decimal}$ ]] || test_error 'Invalid FFprobe audio file identity receipt.'
        builtin test "${probe_identity[0]}" = "${media_identity}" || fail 'FFprobe inspected the reported audio file'
    fi
}

test_mock_engine_log_retention() {
    local old_retained_log recent_retained_log rotation_config_home
    local rotation_log_dir rotation_state_home symlink_log symlink_target
    local unrelated_old_file preserved_file comparison link_text
    local initial_identities final_identities identity_pattern='^([0123456789]+:[0123456789]+:){4}$'
    local -a preserved_files

    # Retained diagnostic logs older than 15 days are removed at GUI startup.
    # Newer logs, unrelated files, and symbolic links must remain untouched.
    rotation_state_home="${TEST_ROOT}/rotation-state"
    rotation_config_home="${TEST_ROOT}/rotation-config"
    rotation_log_dir="${rotation_state_home}/yt-dlp-aria2-downloader"
    old_retained_log="${rotation_log_dir}/download-old.log"
    recent_retained_log="${rotation_log_dir}/download-recent.log"
    unrelated_old_file="${rotation_log_dir}/unrelated-old.txt"
    symlink_target="${rotation_log_dir}/symlink-target.txt"
    symlink_log="${rotation_log_dir}/download-symlink.log"

    preserved_files=("${recent_retained_log}" "${unrelated_old_file}" "${symlink_target}")
    mkdir -p -- "${rotation_log_dir}" "${rotation_config_home}"
    : >"${old_retained_log}"
    for preserved_file in "${preserved_files[@]}"; do
        printf '%s\n' "${preserved_file##*/}" >"${preserved_file}"
    done
    chmod 600 -- "${old_retained_log}" "${recent_retained_log}"
    LC_ALL=C touch -d '16 days ago' -- \
        "${old_retained_log}" "${unrelated_old_file}" "${symlink_target}"
    LC_ALL=C touch -d '14 days ago' -- "${recent_retained_log}"
    ln -s -- "${symlink_target}" "${symlink_log}"

    # Sample the three files and the link itself without pinning a pruner input.
    initial_identities=$(LC_ALL=C stat --printf='%d:%i:' -- "${preserved_files[@]}" "${symlink_log}" 2>/dev/null) \
        || test_error 'Cannot identify the retention fixtures before the GUI run.'
    [[ ${initial_identities} =~ ${identity_pattern} ]] \
        || test_error 'Incomplete retention identities before the GUI run.'

    prepare_argument_log 'log-retention'
    env XDG_STATE_HOME="${rotation_state_home}" \
        XDG_CONFIG_HOME="${rotation_config_home}" \
        MOCK_USE_DEFAULT_PROFILE=1 \
        "${GUI_UNDER_TEST}"
    assert_no_test_processes 'log-retention GUI run left worker processes'

    [[ ! -e ${old_retained_log} && ! -L ${old_retained_log} ]] \
        || fail 'A retained diagnostic log older than 15 days was not removed.'
    for preserved_file in "${preserved_files[@]}"; do
        [[ -f ${preserved_file} && ! -L ${preserved_file} ]] \
            || fail "Log cleanup removed or replaced ${preserved_file##*/}."
        comparison=0
        {
            cmp -s -- "${preserved_file}" - || comparison=$?
        } <<<"${preserved_file##*/}" || test_error 'Cannot supply the expected retention fixture.'
        case ${comparison} in
            0) ;;
            1) fail "Log cleanup changed the contents of ${preserved_file##*/}." ;;
            *) test_error "Cannot read the retention fixture ${preserved_file##*/} (status ${comparison})." ;;
        esac
    done
    [[ -L ${symlink_log} ]] || fail 'Log cleanup removed or replaced the symbolic link.'
    # The marker retains any trailing LF in the link text across command substitution.
    link_text=$(readlink -n -- "${symlink_log}" 2>/dev/null && printf '.') \
        || test_error 'Cannot read the retained symbolic link.'
    builtin test "${link_text}" = "${symlink_target}." \
        || fail 'Log cleanup changed the symbolic link target.'

    final_identities=$(LC_ALL=C stat --printf='%d:%i:' -- "${preserved_files[@]}" "${symlink_log}" 2>/dev/null) \
        || test_error 'Cannot identify the retention fixtures after the GUI run.'
    [[ ${final_identities} =~ ${identity_pattern} ]] \
        || test_error 'Incomplete retention identities after the GUI run.'
    builtin test "${initial_identities}" = "${final_identities}" \
        || fail 'Log cleanup replaced a preserved retention entry.'

    # The log-retention scenario exercises GUI/log lifecycle only. Remove its
    # successful media artifact before subsequent engine scenarios reuse the
    # shared output directory. The private aria2 commit path intentionally
    # refuses to overwrite an existing destination.
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

# The PLAN double records each batch's first line. Keep the
# initially empty receipt linked in the private test root across the command.
assert_audio_input_reaches_ytdlp() {
    (($# >= 3)) || test_error 'assert_audio_input_reaches_ytdlp requires a label, expected URL and command.'
    local label=$1 expected=$2 capture='' comparison=0
    shift 2
    capture=$(mktemp -d -- "${TEST_ROOT}/audio-url-read.XXXXXXXX") \
        || test_error 'Cannot prepare the mock audio URL capture directory.'
    : >"${capture}/seen" || test_error 'Cannot prepare the mock audio URL receipt.'
    ln -PT -- "${capture}/seen" "${capture}/held" 2>/dev/null \
        || test_error 'Cannot retain the mock audio URL receipt.'
    assert_status 0 "${label}" env MOCK_PLAN_URL_SEEN_LOG="${capture}/seen" "$@"
    [[ -f ${capture}/held && ! -L ${capture}/held && ! -L ${capture}/seen && ${capture}/seen -ef ${capture}/held ]] \
        || test_error "${label}: the mock audio URL receipt changed."
    {
        cmp -s -- "${capture}/held" - || comparison=$?
    } <<<"${expected}" || test_error 'Cannot supply the expected mock audio URL.'
    case ${comparison} in
        0) ;;
        1) fail "${label}: yt-dlp PLAN did not report the expected URL exactly once." ;;
        *) test_error "${label}: could not read the mock audio URL receipt." ;;
    esac
}

test_mock_engine_audio_downloads() {
    local aria2_option content_video_result
    local expected_directory expected_output_template ffprobe_argument_log
    local ffprobe_media_identity_log forbidden_audio_format
    local injection_marker malicious_url missing_target_result
    local normalized_result_file plan_call_count post_call_count result_file
    local runtime_lock_dir runtime_lock_file url_file url_seen_log
    local -a arguments aria2_arguments aria_without_netrc_arguments
    local -a aria_without_netrc_direct_arguments ffprobe_arguments plan_arguments
    local -a runtime_lock_files

    # Scenario: audio mode covers quoting, locale stabilization, option/value pairing,
    # and result-path reporting.
    prepare_argument_log 'audio-engine'
    result_file="${TEST_ROOT}/engine-%-result.txt"
    ffprobe_argument_log="${TEST_ROOT}/ffprobe-audio-args.bin"
    ffprobe_media_identity_log=$(mktemp -- "${TEST_ROOT}/ffprobe-audio-identity.XXXXXXXX") \
        || test_error 'Cannot allocate the FFprobe audio file identity receipt.'
    url_seen_log="${TEST_ROOT}/private-url-seen.txt"
    injection_marker="${TEST_ROOT}/must-not-exist"
    malicious_url="https://example.com/watch?v=abc123&x=\$(touch\$IFS${injection_marker})"
    assert_status 0 'audio engine succeeds under a hostile inherited locale' \
        run_mock_engine_with_private_umask env LC_ALL=fr_FR.UTF-8 LANG=fr_FR.UTF-8 \
        MOCK_FFPROBE_ARG_LOG="${ffprobe_argument_log}" \
        MOCK_FFPROBE_SUMMARY_IDENTITY_LOG="${ffprobe_media_identity_log}" \
        MOCK_URL_SEEN_LOG="${url_seen_log}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --mode audio \
        --machine-progress \
        --result-file "${result_file}" \
        -- "${malicious_url}"
    assert_mock_result_path "${result_file}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm" 'engine result path' "${ffprobe_media_identity_log}"
    assert_path_mode "${OUTPUT_DIR}/Mock media [abc123].webm" 644 'validated audio permissions'
    assert_path_mode "${result_file}" 600 'private audio result record'
    # shellcheck disable=SC2034 # Read indirectly through nameref assertion helpers.
    ffprobe_arguments=()
    read_arguments "${ffprobe_argument_log}" ffprobe_arguments
    assert_option_value ffprobe_arguments '-show_entries' \
        'format=start_time,duration:stream=codec_type:stream_disposition=attached_pic' \
        'audio result uses the combined FFprobe media summary'
    [[ ! -e ${injection_marker} ]] || fail 'The URL was interpreted as shell code.'

    plan_call_count=$(wc -l <"${MOCK_PLAN_CALL_LOG}")
    post_call_count=$(wc -l <"${MOCK_POST_CALL_LOG}")
    assert_equals '1' "${plan_call_count}" 'audio engine performs one yt-dlp PLAN invocation'
    assert_equals '1' "${post_call_count}" 'audio engine performs one yt-dlp POST invocation'

    arguments=()
    read_arguments "${MOCK_ARG_LOG}" arguments
    assert_no_http_url_in_argv "${arguments[@]}"
    assert_array_contains arguments '--ignore-config' 'yt-dlp ignores user configuration'
    assert_array_contains arguments '--no-plugin-dirs' 'yt-dlp clears plugin directories'
    assert_array_contains arguments '--no-update' 'yt-dlp cannot self-update'
    assert_array_contains arguments '--no-playlist' 'yt-dlp disables playlists'
    assert_array_contains arguments '--no-overwrites' 'yt-dlp final-file overwrite protection'
    assert_array_contains arguments '--no-post-overwrites' 'yt-dlp post-processing overwrite protection'
    assert_ytdlp_option_value arguments '--print' 'post_process:YTDLP_POSTPROCESS|started|MediaPostprocessing' \
        'real post-processing phase uses constant stdout reporting' 2
    assert_ytdlp_option_value arguments '--parse-metadata' ':(?P<meta_purl>)' \
        'embedded purl URL metadata is cleared' 1
    assert_ytdlp_option_value arguments '--parse-metadata' ':(?P<meta_comment>)' \
        'embedded comment URL metadata is cleared' 2
    assert_array_not_contains arguments '--supervised-session' 'internal session option isolation'
    assert_array_not_contains arguments '--remote-components' 'generic extraction avoids remote EJS'
    assert_ytdlp_option_value arguments '--format' 'ba/b' 'audio format selector'
    assert_array_contains arguments '--extract-audio' 'audio extraction postprocessor'
    assert_ytdlp_option_value arguments '--audio-format' 'best' 'audio output format'
    assert_ytdlp_option_value arguments '--audio-quality' '0' 'fallback conversion quality'
    assert_ytdlp_option_value arguments '--downloader' 'dash,m3u8:native' \
        'fragmented DASH/HLS streams remain on the native yt-dlp downloader'
    assert_array_not_contains arguments 'aria2c' \
        'yt-dlp no longer receives aria2c as an external downloader'
    # shellcheck disable=SC2034 # Read through nameref assertion helpers.
    aria2_arguments=()
    read_arguments "${MOCK_ARIA2_ARG_LOG}" aria2_arguments
    assert_no_http_url_in_argv "${aria2_arguments[@]}"

    assert_array_contains_prefix aria2_arguments '--input-file=' \
        'private aria2 input-file argument'
    assert_array_contains_prefix aria2_arguments '--dir=' \
        'private aria2 staging directory argument'
    assert_array_contains_prefix aria2_arguments '--load-cookies=' \
        'private aria2 cookie-file argument'
    assert_array_contains aria2_arguments '--no-netrc=true' \
        'aria2 disables netrc when supported'
    assert_array_contains aria2_arguments '--summary-interval=1' \
        'machine-progress aria2 summary interval'
    assert_array_contains aria2_arguments '--max-concurrent-downloads=1' \
        'machine-progress aria2 keeps one observable transfer item active at a time'
    assert_array_contains aria2_arguments '--show-console-readout=true' \
        'machine-progress aria2 console readout'
    assert_array_contains aria2_arguments '--stderr=false' \
        'machine-progress aria2 progress remains on stdout'

    assert_array_not_contains arguments '--machine-progress' \
        'internal wrapper option isolation'
    for forbidden_audio_format in mp3 m4a opus; do
        assert_array_not_contains arguments "${forbidden_audio_format}" \
            "removed audio format ${forbidden_audio_format}"
    done
    assert_array_not_contains arguments "${malicious_url}" \
        'private URL is absent from yt-dlp arguments'
    # shellcheck disable=SC2034 # Read through nameref assertion helpers.
    plan_arguments=()
    read_arguments "${MOCK_PLAN_ARG_LOG}" plan_arguments

    assert_array_contains plan_arguments '--batch-file' \
        'yt-dlp PLAN receives a private URL batch file'
    assert_array_contains plan_arguments '--dump-single-json' \
        'yt-dlp PLAN emits the private transfer plan'
    assert_array_contains plan_arguments '--skip-download' \
        'yt-dlp PLAN performs extraction without downloading'

    assert_array_not_contains arguments '--batch-file' \
        'yt-dlp POST no longer receives the source URL batch file'
    assert_array_contains arguments '--load-info-json' \
        'yt-dlp POST resumes from the private info JSON'
    assert_file_has_line "${url_seen_log}" "${malicious_url}" \
        'private URL batch file preserves the exact URL'
    local literal_dollar='%(id&$|$)s'
    expected_directory=${OUTPUT_DIR//%/%%}
    expected_directory=${expected_directory//\$/"${literal_dollar}"}
    expected_output_template="${expected_directory}/%(title).160B [%(id).64B].%(ext)s"
    assert_ytdlp_option_value plan_arguments '--output' "${expected_output_template}" \
        'absolute escaped planning template'
    assert_ytdlp_option_value arguments '--output' "${expected_directory}/Mock media [abc123].webm" \
        'audio replay uses the escaped, admitted filename'
    assert_array_not_contains arguments '--paths' 'legacy path option is absent'

    # Audio-mode final validation must reject a real content-video stream even
    # when the audio stream remains present.
    # The preceding successful audio-engine scenario leaves its media
    # artifact in the shared mock output directory. The next scenario must
    # start from a clean destination so it can reach FFprobe validation.
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'machine-output-channel-contract'
    assert_status_split 0 'machine output keeps human banners on stderr' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio --machine-progress \
        -- 'https://example.com/watch?v=machine-output-channel-contract'
    assert_text_not_contains "${ASSERT_STDOUT}" \
        'download-video.sh version' \
        'machine stdout excludes the human version banner'
    assert_text_not_contains "${ASSERT_STDOUT}" \
        'Download completed successfully.' \
        'machine stdout excludes the human completion banner'
    assert_text_contains "${ASSERT_STDERR}" \
        'download-video.sh version' \
        'machine stderr contains the human version banner'
    assert_text_contains "${ASSERT_STDERR}" \
        'Download completed successfully.' \
        'machine stderr contains the human completion banner'
    assert_text_contains "${ASSERT_STDOUT}" 'ARIA2_PLAN|1' \
        'machine stdout retains transfer records'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'audio-content-video-validation'
    content_video_result="${TEST_ROOT}/audio-content-video-result.txt"
    rm -f -- "${content_video_result}"
    assert_status 65 'audio mode rejects a retained content-video stream' \
        run_mock_engine_with_private_umask env MOCK_FFPROBE_CONTENT_VIDEO=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        --result-file "${content_video_result}" \
        -- 'https://example.com/watch?v=audio-content-video'
    assert_mock_result_absent "${content_video_result}" \
        'Audio mode published a result-file while content video remained.'
    assert_path_mode "${OUTPUT_DIR}/Mock media [abc123].webm" 600 'rejected audio stays private'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'the final media file failed validation:' \
        'audio content-video rejection diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Media validation reason: unexpected-content-video' \
        'audio content-video bounded reason'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[MEDIA_VALIDATION] Final audio validation found a content video stream.' \
        'audio validation advice follows the verified reason'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    # A distro build may omit the optional netrc feature entirely. Such a build
    # must remain usable and must not receive an unsupported --no-netrc argument.
    prepare_argument_log 'aria2-without-netrc-capability'
    assert_status 0 'aria2 build without optional netrc support remains usable' \
        env MOCK_ARIA2_NO_NETRC_UNAVAILABLE=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio --machine-progress \
        -- 'https://example.com/watch?v=aria2-without-netrc'
    # shellcheck disable=SC2034 # Read indirectly through nameref assertion helpers.
    aria_without_netrc_arguments=()
    read_arguments "${MOCK_ARG_LOG}" aria_without_netrc_arguments
    # shellcheck disable=SC2034 # Read through nameref assertion helpers.
    aria_without_netrc_direct_arguments=()
    read_arguments \
        "${MOCK_ARIA2_ARG_LOG}" \
        aria_without_netrc_direct_arguments

    assert_array_contains_prefix aria_without_netrc_direct_arguments '--input-file=' \
        'aria2 ran without netrc support'
    for aria2_option in "${aria_without_netrc_direct_arguments[@]}"; do
        # The direct engine uses separate numeric short operands and inline file options.
        if builtin test "${aria2_option%%=*}" = '--no-netrc' \
            || builtin test "${aria2_option#-n}" != "${aria2_option}"; then
            fail 'aria2 arguments use the unsupported optional netrc capability'
        fi
    done

    runtime_lock_dir="/tmp/yt-dlp-aria2-downloader-${EUID}"
    [[ -d ${runtime_lock_dir} && ! -L ${runtime_lock_dir} ]] \
        || fail 'The engine did not create the stable private destination lock directory.'
    assert_path_mode "${runtime_lock_dir}" 700 \
        'stable destination lock-directory permissions'
    shopt -s nullglob
    runtime_lock_files=("${runtime_lock_dir}"/*.lock)
    shopt -u nullglob
    ((${#runtime_lock_files[@]} > 0)) \
        || fail 'The engine did not create a destination lock file.'
    for runtime_lock_file in "${runtime_lock_files[@]}"; do
        [[ -f ${runtime_lock_file} && ! -L ${runtime_lock_file} ]] \
            || fail "Unsafe runtime lock entry: ${runtime_lock_file}"
        assert_path_mode "${runtime_lock_file}" 600 \
            'destination lock-file permissions'
    done

    # The preceding successful direct-transfer scenario leaves its
    # media artifact in the shared mock output directory. Remove only that
    # completed artifact so result-path-normalization can exercise its own
    # result-file semantics without weakening the no-overwrite policy.
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'result-path-normalization'
    normalized_result_file="${TEST_ROOT}/normalized-result.txt"
    printf '%s\n' "${OUTPUT_DIR}/stale-result.webm" "${OUTPUT_DIR}/Mock media [abc123].webm" \
        >"${MOCK_POST_CALL_LOG}.expected"
    : >"${MOCK_POST_CALL_LOG}.comparison"
    assert_status 0 'result path record is normalized to one valid line' \
        env MOCK_PREPEND_STALE_RESULT=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        --result-file "${normalized_result_file}" \
        -- 'https://example.com/watch?v=result-normalization'
    assert_result_input_observed
    assert_mock_result_path "${normalized_result_file}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm" 'normalized result path content'

    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    missing_target_result="${TEST_ROOT}/missing-target-result.txt"
    prepare_argument_log 'missing-result-target'
    assert_status 1 'a result path whose target is absent is rejected' \
        env MOCK_RESULT_TARGET_MISSING=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        --result-file "${missing_target_result}" \
        -- 'https://example.com/watch?v=missing-result-target'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'yt-dlp did not report a valid final media path inside the destination directory.' \
        'missing or outside result target diagnostic'
    assert_mock_result_absent "${missing_target_result}" \
        'An invalid result path was published.'

    # Scenario: positional separator handling.
    prepare_argument_log 'terminal-separator'
    assert_audio_input_reaches_ytdlp 'terminal -- is accepted' \
        'https://example.com/watch?v=terminal-separator' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        'https://example.com/watch?v=terminal-separator' --
    assert_status 2 'two URLs split by -- are rejected' \
        "${PROJECT_DIR}/src/download-video.sh" \
        'https://example.com/a' -- 'https://example.com/b'
    assert_text_contains "${ASSERT_OUTPUT}" 'exactly one video URL is required.' \
        'duplicate URL after -- diagnostic'

    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    url_file="${TEST_ROOT}/private-url-input.txt"
    printf '%s\n' 'https://example.com/watch?v=private-url-mode' >"${url_file}"
    chmod 0644 -- "${url_file}"
    assert_status 2 'URL file rejects group/other access' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio --url-file "${url_file}"
    assert_text_contains "${ASSERT_OUTPUT}" \
        'URL file must not be accessible by group or other users.' \
        'URL file permission diagnostic'

    chmod 0600 -- "${url_file}"
    prepare_argument_log 'private-url-file-mode'
    assert_audio_input_reaches_ytdlp 'private owner-only URL file is accepted' \
        'https://example.com/watch?v=private-url-mode' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio --url-file "${url_file}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    assert_status 2 'a positional URL rejects a raw BEL control byte' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- $'https://example.com/\007private-control-token'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'the URL must not contain control characters.' \
        'URL control-character diagnostic'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'private-control-token' \
        'URL rejection does not echo private input'
    assert_status 2 'a positional URL rejects a raw DEL control byte' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- $'https://example.com/\177private-control-token'
    assert_text_contains "${ASSERT_OUTPUT}" 'the URL must not contain control characters.' \
        'DEL rejection identifies the control byte'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'private-control-token' \
        'DEL rejection does not echo private input'

    printf '%s\n' $'https://example.com/\033private-control-token' >"${url_file}"
    assert_status 2 'a private URL file rejects a raw ESC control byte' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio --url-file "${url_file}"
    assert_text_contains "${ASSERT_OUTPUT}" \
        'the URL must not contain control characters.' \
        'private URL file control-character diagnostic'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'private-control-token' \
        'ESC rejection does not echo private input'

    printf 'https://example.com/\0private-control-token\n' >"${url_file}"
    assert_status 2 'a private URL file rejects a raw NUL control byte' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio --url-file "${url_file}"
    assert_text_contains "${ASSERT_OUTPUT}" \
        'the URL must not contain control characters.' \
        'private URL file NUL diagnostic'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'private-control-token' \
        'NUL rejection does not echo private input'

    # Reject raw control bytes without narrowing valid Unicode or encoded URL data.
    printf '%s\n' 'https://exemple.fr/été?q=東京&encoded=%07' >"${url_file}"
    prepare_argument_log 'unicode-private-url-file'
    assert_audio_input_reaches_ytdlp 'Unicode and percent-encoded URL bytes remain accepted' \
        'https://exemple.fr/été?q=東京&encoded=%07' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio --url-file "${url_file}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

# The launcher owns the descriptor and keeps it out of the engine. A matching
# line in another file, or among additional bytes, cannot prove preservation.
assert_mock_preserved_media() {
    (($# == 4)) || test_error 'assert_mock_preserved_media requires a file, descriptor, line and label.'
    local file=$1 descriptor=$2 expected=$3 label=$4 comparison=0
    [[ -f ${file} && ! -L ${file} && ${file} -ef /proc/self/fd/${descriptor} ]] \
        || fail "${label}: the original file was removed or replaced."
    {
        cmp -s -- "${file}" - || comparison=$?
    } <<<"${expected}" || test_error 'Cannot supply the expected media bytes.'
    case ${comparison} in
        0) ;;
        1) fail "${label}: the original bytes changed." ;;
        *) test_error "${label}: cannot compare the original media." ;;
    esac
}

test_mock_engine_video_downloads() {
    local activity_logs argument enabled_readout existing_audio_fd existing_audio_path
    local -a arguments video_aria2_arguments

    # Scenario: video mode.
    # The preceding successful direct-transfer scenario leaves the
    # shared mock media artifact behind. Remove only that completed artifact
    # so video-engine starts with a clean destination and can exercise the
    # video-specific pipeline.
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'video-engine'
    assert_status 0 'video engine invocation' \
        run_mock_engine_with_private_umask "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        -- 'https://example.com/watch?v=video'
    assert_path_mode "${OUTPUT_DIR}/Mock media [abc123].webm" 644 'validated video permissions'
    arguments=()
    read_arguments "${MOCK_ARG_LOG}" arguments
    assert_ytdlp_option_value arguments '--format' 'bv*+ba/b' 'video format selector'
    assert_ytdlp_option_value arguments '--merge-output-format' 'mkv' 'video merge container'
    assert_ytdlp_option_value arguments '--remux-video' 'mkv' 'video remux container'
    # shellcheck disable=SC2034 # Read through nameref assertion helpers.
    video_aria2_arguments=()
    read_arguments "${MOCK_ARIA2_ARG_LOG}" video_aria2_arguments

    assert_array_contains video_aria2_arguments '--summary-interval=0' \
        'ordinary CLI aria2 summary interval'
    # The summary interval controls periodic output. Check both documented spellings
    # of explicit machine readout separately from aria2's own console default.
    for enabled_readout in '--show-console-readout' '--show-console-readout=true'; do
        assert_array_not_contains video_aria2_arguments "${enabled_readout}" \
            'ordinary CLI explicitly enables aria2 machine readout'
    done
    for argument in "${arguments[@]}"; do
        assert_text_not_contains "${argument}" '--show-console-readout=true' \
            'machine progress disabled in ordinary CLI mode'
    done

    # video-engine succeeds immediately before this validation scenario
    # and leaves its committed direct-transfer artifact in the shared mock
    # output directory. Remove only that completed artifact so the next run
    # can reach its intended FFprobe missing-audio validation.
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'video-missing-audio-validation'
    assert_status 65 'complete-video mode rejects a result without audio' \
        env MOCK_FFPROBE_MISSING_AUDIO=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        -- 'https://example.com/watch?v=video-without-audio'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'final media file failed validation' \
        'missing-audio validation diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Media validation reason: missing-audio' \
        'missing-audio bounded reason'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[MEDIA_VALIDATION] Final media validation found no audio stream.' \
        'missing-audio advice follows the verified reason'

    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log 'video-cover-art-only-validation'
    assert_status 65 'complete-video mode rejects audio plus attached cover art' \
        env MOCK_FFPROBE_COVER_ART_ONLY=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        -- 'https://example.com/watch?v=video-cover-art-only'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'final media file failed validation' \
        'cover-art-only validation diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[MEDIA_VALIDATION] Final media validation found no content video stream.' \
        'cover-art-only advice follows the verified reason'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    existing_audio_path="${OUTPUT_DIR}/Mock media [abc123].webm"
    printf '%s\n' 'preserve existing audio result' >"${existing_audio_path}"
    exec {existing_audio_fd}<"${existing_audio_path}"
    prepare_argument_log 'existing-media-no-overwrite'
    activity_logs=$(capture_empty_mock_logs "${MOCK_ARIA2_ARG_LOG}") || exit "$?"
    assert_status 1 'engine refuses to overwrite an existing final media file' \
        env MOCK_ENFORCE_NO_OVERWRITE=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=existing-media' {existing_audio_fd}<&-
    assert_mock_preserved_media "${existing_audio_path}" "${existing_audio_fd}" 'preserve existing audio result' \
        'existing final media is preserved'
    exec {existing_audio_fd}<&-
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[DESTINATION_EXISTS]' \
        'existing media collision helper diagnostic identifier'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'final media destination already exists; refusing to overwrite it' \
        'existing media collision controlled reason'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'Mock media [abc123].webm' \
        'existing collision diagnostics exclude the private media basename'
    assert_mock_logs_stayed_empty "${activity_logs}" \
        'Existing media collision started an unnecessary aria2 transfer.' "${MOCK_ARIA2_ARG_LOG}"
    rm -f -- "${existing_audio_path}"
}

assert_youtube_hls_remux_input() {
    local -n remux_argv=$1
    local expected_input=$2 label=$3
    local inputs=0 mappings=0 output_codec=''
    local -A option_kind=(
        [-i]=operand [-map]=operand [-c]=operand [-progress]=operand
        [-stats_period]=operand [-loglevel]=operand
        [-hide_banner]=flag [-nostdin]=flag [-nostats]=flag [-dn]=flag
        [-ignore_unknown]=flag [-y]=flag
    )

    # The ordinary YouTube profile remuxes every eligible stream from one
    # repaired file. Consume option operands so their text cannot impersonate
    # another input or map. The final output pathname belongs to the mock.
    set -- "${remux_argv[@]}"
    while (($# > 1)); do
        [[ -n $1 ]] || fail "${label}: empty single-input FFmpeg argument"
        # An associative lookup keeps option spellings literal under nocasematch.
        case ${option_kind["$1"]:-unknown} in
            operand)
                (($# >= 3)) || fail "${label}: missing FFmpeg option operand before output"
                if builtin test "$1" = '-i'; then
                    ((inputs += 1))
                    assert_equals "${expected_input}" "$2" "${label}: FFmpeg input"
                elif builtin test "$1" = '-map'; then
                    ((inputs > 0)) || fail "${label}: FFmpeg stream mapping precedes its input"
                    ((mappings += 1))
                    assert_equals '0' "$2" "${label}: FFmpeg stream mapping"
                elif ((inputs > 0)) && builtin test "$1" = '-c'; then
                    # FFmpeg uses the last matching codec before the output.
                    output_codec=$2
                fi
                shift 2
                ;;
            flag)
                shift
                ;;
            *)
                fail "${label}: unexpected single-input FFmpeg argument"
                ;;
        esac
    done
    (($# == 1)) && [[ $1 == /* ]] || fail "${label}: missing absolute FFmpeg output"
    assert_equals 1 "${inputs}" "${label}: FFmpeg input count"
    assert_equals 1 "${mappings}" "${label}: FFmpeg stream mapping count"
    builtin test "${output_codec}" = copy || fail "${label}: FFmpeg output must use stream copy"
}

# Observe a name directly below the admitted parent (the test root by default).
# A broken link still occupies the name. An inspection error has its own status.
assert_mock_result_absent() {
    (($# == 2 || $# == 3)) || test_error 'assert_mock_result_absent requires a path, label and optional parent descriptor.'
    local path=$1 label=$2 status=0
    python3 -IB - "${path}" "${3-${TEST_ROOT_FD}}" <<'PY_RACE_RESULT' || status=$?
import os
import sys

parent, name = os.path.split(sys.argv[1])
try:
    root = int(sys.argv[2])
    if not name or not os.path.samestat(os.stat(parent, follow_symlinks=False), os.fstat(root)):
        raise SystemExit(2)
    try:
        os.stat(name, dir_fd=root, follow_symlinks=False)
    except FileNotFoundError:
        raise SystemExit(0)
except (OSError, ValueError):
    raise SystemExit(2) from None
raise SystemExit(3)
PY_RACE_RESULT
    case ${status} in
        0) ;;
        3) fail "${label}" ;;
        *) test_error 'Cannot inspect the mock result name.' ;;
    esac
}

# The fixture pins the transaction object. Inspect the reference and the exact
# mock payload (the remux output by default, or its input in a refusal case).
# An admitted parent descriptor also binds the observed source name.
assert_retained_mock_hls_remux() {
    (($# >= 3 && $# <= 5)) || test_error 'assert_retained_mock_hls_remux requires a path, reference, label and optional payload and parent descriptor.'
    local path=$1 reference=$2 label=$3 status=0
    python3 -IB - "${path}" "${reference}" "${4-mock remuxed media payload}" "${@:5}" <<'PY_RETAINED_REMUX' || status=$?
import os
import stat
import sys

path, reference, payload, *parent_fd = sys.argv[1:]
expected = payload.encode("ascii") + b"\n"


def compare_bytes(fd):
    offset = 0
    while True:
        chunk = os.pread(fd, len(expected) + 1 - offset, offset)
        if not chunk:
            return 0 if offset == len(expected) else 3
        if chunk != expected[offset:offset + len(chunk)]:
            return 3
        offset += len(chunk)


status = 2
try:
    directory = None
    name = path
    if parent_fd:
        directory = int(parent_fd[0])
        parent, name = os.path.split(path)
        if not name or not os.path.samestat(os.stat(parent, follow_symlinks=False), os.fstat(directory)):
            raise SystemExit(2)
    try:
        named = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        parent = os.stat(os.path.dirname(path), follow_symlinks=False)
        if stat.S_ISDIR(parent.st_mode):
            status = 3
    else:
        if not stat.S_ISREG(named.st_mode):
            raise SystemExit(3)
        held = os.stat(reference, follow_symlinks=False)
        if stat.S_ISREG(held.st_mode):
            if not os.path.samestat(named, held):
                status = 3
            else:
                descriptor = os.open(reference, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    if os.path.samestat(held, os.fstat(descriptor)):
                        status = compare_bytes(descriptor)
                finally:
                    try:
                        os.close(descriptor)
                    except OSError:
                        status = 4 if status == 3 else 2
except (OSError, ValueError, OverflowError):
    status = 2
raise SystemExit(status)
PY_RETAINED_REMUX
    case ${status} in
        0) ;;
        3) fail "${label}" ;;
        4) fail "${label}"$'\nTEST ERROR: Cannot close the retained HLS remux.' ;;
        *) test_error 'Cannot verify the retained HLS remux.' ;;
    esac
}

# Distinguish an empty response delivered successfully from a failed probe.
# An optional decimal argument requires that value and its terminating LF.
assert_hls_duration_reply() {
    (($# == 2 || $# == 3)) || test_error 'Expected duration capture directory, phase and optional value.'
    local directory=$1 phase=$2 objects status=0
    local -a replies=()
    objects=$(LC_ALL=C find "${directory}" -mindepth 1 -maxdepth 1 \
        \( -type f -name 'reply.????????.ok' -printf '+' -o -printf '?' \) 2>/dev/null) \
        || test_error "Cannot inspect the mock ${phase}-duration capture."
    [[ ${objects} == '+' ]] \
        || fail "The mock ${phase}-duration probe did not deliver exactly one complete reply."
    replies=("${directory}"/reply.????????.ok)
    if (($# == 3)); then
        {
            cmp -s -- "${replies[0]}" - || status=$?
        } <<<"$3" || test_error 'Cannot supply the expected mock source duration.'
    else
        cmp -s -- "${replies[0]}" /dev/null || status=$?
    fi
    case ${status} in
        0) ;;
        1) fail "The mock ${phase}-duration probe did not deliver the expected duration." ;;
        *) test_error "Cannot read the mock ${phase}-duration reply." ;;
    esac
}

test_mock_engine_youtube_hls() {
    local hls_collision_result hls_existing_fd hls_existing_target hls_mkv_source_ffmpeg_args
    local hls_hardlink_fallback_result hardlink_failure_receipt
    local hls_mkv_source_result hls_publish_collision_result retained_reference
    local hls_publish_replacement_result hls_temp_replacement_result
    local oversized_hls_duration youtube_hls_failed_result activity_logs
    local duration_capture hls_output_fd
    local youtube_hls_ffmpeg_args youtube_hls_final_duration_result
    local youtube_hls_result youtube_hls_source_duration_result
    local -a youtube_hls_arguments youtube_hls_ffmpeg_arguments
    local -a hls_publish_collision_temps hls_publish_replacement_temps
    local -a hls_temp_replacement_temps
    local -a youtube_hls_path_files

    # Bind all name observations to the output directory admitted for this group.
    exec {hls_output_fd}<"${OUTPUT_DIR}" || test_error 'Cannot pin the HLS output directory.'

    # Live refusal applies before the Firefox profile can start a media child.
    prepare_argument_log 'youtube-hls-live-refusal'
    youtube_hls_result="${TEST_ROOT}/youtube-hls-live-result.txt"
    youtube_hls_ffmpeg_args=$(mktemp --tmpdir="${TEST_ROOT}" 'youtube-hls-live-ffmpeg.XXXXXXXX' 2>/dev/null) \
        || test_error 'Cannot prepare the live HLS FFmpeg activity log.'
    activity_logs=$(capture_empty_mock_logs "${youtube_hls_ffmpeg_args}") || exit "$?"
    assert_status 65 'YouTube HLS live refuses private external downloading' \
        env MOCK_PLAN_IS_LIVE=true MOCK_FFMPEG_ARG_LOG="${youtube_hls_ffmpeg_args}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox --machine-progress \
        --result-file "${youtube_hls_result}" \
        -- 'https://www.youtube.com/watch?v=synthetic-live' {hls_output_fd}<&-
    assert_text_contains "${ASSERT_OUTPUT}" '[HLS_LIVE_UNSAFE]' \
        'YouTube HLS live refusal diagnostic'
    assert_mock_result_absent "${youtube_hls_result}" \
        'Refused live HLS launched FFmpeg or published a result.'
    assert_mock_logs_stayed_empty "${activity_logs}" \
        'Refused live HLS launched FFmpeg or published a result.' "${youtube_hls_ffmpeg_args}"

    # yt-dlp finds out that a recording needs FFmpeg only after reading its
    # playlist. The refusal must stop before the media pass and the HLS remux.
    prepare_argument_log 'youtube-hls-ffmpeg-refusal'
    youtube_hls_result="${TEST_ROOT}/youtube-hls-refused-result.txt"
    youtube_hls_ffmpeg_args=$(mktemp --tmpdir="${TEST_ROOT}" 'youtube-hls-refused-ffmpeg.XXXXXXXX' 2>/dev/null) \
        || test_error 'Cannot prepare the refused HLS FFmpeg activity log.'
    activity_logs=$(capture_empty_mock_logs "${youtube_hls_ffmpeg_args}") || exit "$?"
    assert_status 1 'YouTube HLS refuses a stream that only FFmpeg can open' \
        env MOCK_ISOLATED_EXIT_STATUS=1 MOCK_FFMPEG_ARG_LOG="${youtube_hls_ffmpeg_args}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox --machine-progress \
        --result-file "${youtube_hls_result}" \
        -- 'https://www.youtube.com/watch?v=synthetic-delegated' {hls_output_fd}<&-
    assert_text_contains "${ASSERT_OUTPUT}" '[YTDLP_FFMPEG_REFUSED]' \
        'YouTube HLS FFmpeg refusal diagnostic'
    assert_mock_receipt "${MOCK_POST_CALL_LOG}" 'isolated' 'Refused HLS transfer passes'
    assert_mock_result_absent "${youtube_hls_result}" \
        'Refused HLS transfer published a result.'
    assert_mock_logs_stayed_empty "${activity_logs}" \
        'Refused HLS transfer launched FFmpeg.' "${youtube_hls_ffmpeg_args}"

    # Scenario: authenticated YouTube HLS profile.
    prepare_argument_log 'youtube-hls-engine'
    youtube_hls_result="${TEST_ROOT}/youtube-hls-result.txt"
    youtube_hls_ffmpeg_args="${TEST_ROOT}/youtube-hls-ffmpeg-args.bin"
    assert_status 0 'authenticated YouTube HLS engine invocation' \
        run_mock_engine_with_private_umask env MOCK_FFMPEG_ARG_LOG="${youtube_hls_ffmpeg_args}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox --machine-progress \
        --result-file "${youtube_hls_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls' {hls_output_fd}<&-
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    youtube_hls_arguments=()
    read_arguments "${MOCK_ARG_LOG}" youtube_hls_arguments
    assert_ytdlp_option_value youtube_hls_arguments '--cookies-from-browser' 'firefox' \
        'YouTube HLS Firefox cookies'
    assert_ytdlp_option_value youtube_hls_arguments '--extractor-args' \
        'youtube:player_client=web_safari' 'YouTube HLS player client'
    assert_array_not_contains youtube_hls_arguments '--remote-components' \
        'YouTube HLS uses bundled EJS instead of remote components'
    assert_ytdlp_option_value youtube_hls_arguments '--format' \
        '(bv*+ba/b)[protocol^=m3u8]' 'YouTube HLS format selector'
    assert_ytdlp_option_value youtube_hls_arguments '--fixup' 'force' \
        'YouTube HLS MPEG-TS fixup policy'
    assert_ytdlp_option_value youtube_hls_arguments '--downloader' 'dash,m3u8:native' \
        'YouTube HLS native downloader'
    assert_isolated_mock_transfer youtube_hls_arguments 'YouTube HLS'
    assert_array_not_contains youtube_hls_arguments '--remux-video' \
        'yt-dlp remux is deferred until after HLS fixup'
    assert_array_not_contains youtube_hls_arguments '--merge-output-format' \
        'YouTube HLS combined stream does not request an early merge'
    assert_mock_result_path "${youtube_hls_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'YouTube HLS result publishes the final MKV path'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'YTDLP_POSTPROCESS|finished|FFmpegVideoRemuxer' \
        'YouTube HLS remux emits a finished machine record'
    [[ -f "${OUTPUT_DIR}/Mock media [abc123].mkv" ]] \
        || fail 'The custom YouTube HLS remux did not create the MKV file.'
    assert_path_mode "${OUTPUT_DIR}/Mock media [abc123].mkv" 644 'validated HLS remux permissions'
    assert_path_mode "${youtube_hls_result}" 600 'private HLS result record'
    assert_mock_result_absent "${OUTPUT_DIR}/Mock media [abc123].mp4" \
        'The repaired YouTube HLS MP4 intermediate was not removed.' "${hls_output_fd}"
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    youtube_hls_ffmpeg_arguments=()
    read_arguments "${youtube_hls_ffmpeg_args}" youtube_hls_ffmpeg_arguments
    assert_youtube_hls_remux_input youtube_hls_ffmpeg_arguments \
        "${OUTPUT_DIR}/Mock media [abc123].mp4" \
        'YouTube HLS remux reads the fixed MP4 intermediate'

    rm -f -- \
        "${youtube_hls_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].mkv"
    hls_hardlink_fallback_result="${TEST_ROOT}/youtube-hls-hardlink-fallback.txt"
    hardlink_failure_receipt="${TEST_ROOT}/hls-hardlink-refusal"
    : >"${hardlink_failure_receipt}"
    prepare_argument_log 'youtube-hls-hardlink-fallback'
    assert_status 0 'YouTube HLS supports filesystems without hard links' \
        env MOCK_HARDLINK_UNAVAILABLE_AT="${OUTPUT_DIR}/Mock media [abc123].mkv" \
        MOCK_HARDLINK_FAILURE_RECEIPT="${hardlink_failure_receipt}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox \
        --result-file "${hls_hardlink_fallback_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-hardlink-fallback' {hls_output_fd}<&-
    assert_file_has_line "${hardlink_failure_receipt}" 'refused descriptor link' \
        'HLS hard-link refusal was injected'
    assert_mock_result_path "${hls_hardlink_fallback_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'HLS hard-link fallback publishes the final path'
    assert_file_has_line "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'mock remuxed media payload' \
        'HLS hard-link fallback publishes the verified remux'
    rm -f -- \
        "${hls_hardlink_fallback_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].mkv"

    hls_existing_target="${OUTPUT_DIR}/Mock media [abc123].mkv"
    printf 'preserve existing MKV\n' >"${hls_existing_target}"
    exec {hls_existing_fd}<"${hls_existing_target}"
    hls_collision_result="${TEST_ROOT}/youtube-hls-collision-result.txt"
    prepare_argument_log 'youtube-hls-existing-target'
    activity_logs=$(capture_empty_mock_logs "${MOCK_POST_CALL_LOG}") || exit "$?"
    assert_status 1 'YouTube HLS refuses an existing MKV before transfer' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox \
        --result-file "${hls_collision_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-collision' {hls_output_fd}<&- {hls_existing_fd}<&-
    assert_mock_preserved_media "${hls_existing_target}" "${hls_existing_fd}" 'preserve existing MKV' \
        'existing YouTube HLS MKV is preserved'
    exec {hls_existing_fd}<&-
    assert_text_contains "${ASSERT_OUTPUT}" \
        'final media destination already exists; refusing to overwrite it' \
        'existing YouTube HLS MKV diagnostic'
    assert_mock_result_absent "${hls_collision_result}" \
        'An HLS target collision published a result file.'
    assert_mock_result_absent "${OUTPUT_DIR}/Mock media [abc123].mp4" \
        'An HLS target collision started a transfer before admission.' "${hls_output_fd}"
    assert_mock_logs_stayed_empty "${activity_logs}" \
        'An HLS target collision started a transfer before admission.' "${MOCK_POST_CALL_LOG}"
    rm -f -- "${hls_existing_target}" "${OUTPUT_DIR}/Mock media [abc123].mp4"

    # yt-dlp can already expose the repaired HLS artifact with an MKV suffix.
    # Publish the verified remux under a distinct no-clobber name: shell `mv`
    # cannot atomically replace a path only when its inode still matches.
    prepare_argument_log 'youtube-hls-mkv-source'
    hls_mkv_source_result="${TEST_ROOT}/youtube-hls-mkv-source-result.txt"
    hls_mkv_source_ffmpeg_args="${TEST_ROOT}/youtube-hls-mkv-source-ffmpeg.bin"
    assert_status 0 'YouTube HLS remux accepts a transaction-owned MKV source' \
        env MOCK_YOUTUBE_HLS_SOURCE_EXT=mkv \
        MOCK_FFMPEG_ARG_LOG="${hls_mkv_source_ffmpeg_args}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox \
        --result-file "${hls_mkv_source_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-mkv-source' {hls_output_fd}<&-
    assert_mock_result_path "${hls_mkv_source_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].remuxed.mkv" \
        'transaction-owned MKV source result path'
    assert_file_has_line "${OUTPUT_DIR}/Mock media [abc123].remuxed.mkv" \
        'mock remuxed media payload' \
        'transaction-owned MKV source publishes a verified remux'
    assert_mock_result_absent "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'Validated transaction-owned MKV source was not removed.' "${hls_output_fd}"
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    youtube_hls_ffmpeg_arguments=()
    read_arguments \
        "${hls_mkv_source_ffmpeg_args}" youtube_hls_ffmpeg_arguments
    assert_youtube_hls_remux_input youtube_hls_ffmpeg_arguments \
        "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'YouTube HLS remux reads the transaction-owned MKV source'
    rm -f -- \
        "${hls_mkv_source_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].remuxed.mkv"

    # GNU mv -n reports success when a target appears during publication while
    # leaving the source in place. Preserve that already-verified remux instead
    # of deleting it from EXIT cleanup.
    prepare_argument_log 'youtube-hls-publication-race'
    hls_publish_collision_result="${TEST_ROOT}/youtube-hls-publication-race-result.txt"
    assert_status 13 'YouTube HLS publication race preserves the verified remux' \
        env MOCK_HLS_PUBLISH_COLLISION=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox \
        --result-file "${hls_publish_collision_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-publication-race' {hls_output_fd}<&-
    assert_mock_result_absent "${hls_publish_collision_result}" \
        'An HLS publication race published a result file.'
    assert_file_has_line "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'preserve racing MKV destination' \
        'racing YouTube HLS destination is not overwritten'
    shopt -s nullglob
    hls_publish_collision_temps=(
        "${OUTPUT_DIR}"/.yt-dlp-retained-remux.*.mkv
    )
    shopt -u nullglob
    assert_equals '1' "${#hls_publish_collision_temps[@]}" \
        'publication race retains one verified remux'
    assert_text_contains "${ASSERT_OUTPUT}" \
        "The verified remuxed MKV was retained at: ${hls_publish_collision_temps[0]}" \
        'publication race reports the retained remux path'
    retained_reference="${TEST_ROOT}/private-retained-hls-remux"
    ln -PT -- "${hls_publish_collision_temps[0]}" "${retained_reference}" >/dev/null 2>&1 \
        || test_error 'Cannot retain the HLS remux for comparison.'
    assert_retained_mock_hls_remux "${hls_publish_collision_temps[0]}" "${retained_reference}" \
        'The HLS publication race did not retain the verified remux.'
    LC_ALL=C touch -h -d '2 days ago' -- "${retained_reference}" 2>/dev/null \
        || test_error 'Cannot age the retained HLS remux for the next session.'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].mkv"
    prepare_argument_log 'retained-hls-remux-survives-next-session'
    assert_status 0 'explicitly retained HLS remux survives the next session' \
        env MOCK_MEDIA_BASENAME='Independent media [def456]' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=retained-hls-remux' {hls_output_fd}<&-
    assert_retained_mock_hls_remux "${hls_publish_collision_temps[0]}" "${retained_reference}" \
        'The next session did not preserve the retained HLS remux.'
    rm -- "${retained_reference}" 2>/dev/null || test_error 'Cannot release the retained HLS remux reference.'
    assert_mock_result_absent "${hls_publish_collision_result}" \
        'An unrelated session created the previous HLS result file.'
    rm -f -- \
        "${hls_publish_collision_result}" \
        "${hls_publish_collision_temps[@]}" \
        "${OUTPUT_DIR}/Independent media [def456].webm" \
        "${OUTPUT_DIR}/Mock media [abc123].webm" \
        "${OUTPUT_DIR}/Mock media [abc123].mp4" \
        "${OUTPUT_DIR}/Mock media [abc123].mkv"

    # Mutation test: FFmpeg success cannot authorize a replacement inode for
    # validation, preservation, publication, or EXIT cleanup.
    prepare_argument_log 'youtube-hls-remux-temp-replacement'
    hls_temp_replacement_result="${TEST_ROOT}/youtube-hls-temp-replacement-result.txt"
    assert_status 13 'YouTube HLS rejects a replaced temporary remux inode' \
        env MOCK_REPLACE_HLS_REMUX_AFTER_WRITE=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox \
        --result-file "${hls_temp_replacement_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-temp-replacement' {hls_output_fd}<&-
    assert_text_contains "${ASSERT_OUTPUT}" \
        'temporary MKV remux changed while FFmpeg was running' \
        'temporary HLS remux identity diagnostic'
    shopt -s nullglob
    hls_temp_replacement_temps=("${OUTPUT_DIR}"/.yt-dlp-remux.*.mkv)
    shopt -u nullglob
    assert_equals 1 "${#hls_temp_replacement_temps[@]}" \
        'one changed temporary HLS remux is preserved'
    assert_file_has_line "${hls_temp_replacement_temps[0]}" \
        'foreign HLS remux replacement' \
        'changed temporary HLS remux inode survives cleanup'
    [[ -f "${OUTPUT_DIR}/Mock media [abc123].mp4" ]] \
        || fail 'Temporary remux replacement did not preserve the HLS source.'
    assert_mock_result_absent "${hls_temp_replacement_result}" \
        'Temporary remux replacement published a result file.'
    rm -f -- \
        "${hls_temp_replacement_temps[@]}" \
        "${OUTPUT_DIR}/Mock media [abc123].mp4"

    # Mutation test: replace the temporary pathname after its descriptor has
    # been authenticated. Descriptor-linked publication must still select the
    # verified inode and must leave the injected replacement untouched.
    prepare_argument_log 'youtube-hls-remux-publication-replacement'
    hls_publish_replacement_result="${TEST_ROOT}/youtube-hls-publish-replacement-result.txt"
    assert_status 0 'YouTube HLS publishes the descriptor-bound remux inode' \
        env MOCK_REPLACE_HLS_REMUX_DURING_PUBLISH=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox \
        --result-file "${hls_publish_replacement_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-publish-replacement' {hls_output_fd}<&-
    assert_file_has_line "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'mock remuxed media payload' \
        'descriptor-bound publication keeps the verified HLS remux inode'
    assert_mock_result_path "${hls_publish_replacement_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'descriptor-bound publication result path'
    shopt -s nullglob
    hls_publish_replacement_temps=("${OUTPUT_DIR}"/.yt-dlp-remux.*.mkv)
    shopt -u nullglob
    assert_equals 1 "${#hls_publish_replacement_temps[@]}" \
        'publication replacement remains under its injected temporary name'
    assert_file_has_line "${hls_publish_replacement_temps[0]}" \
        'foreign HLS publication replacement' \
        'publication does not move or remove the injected replacement'
    assert_mock_result_absent "${OUTPUT_DIR}/Mock media [abc123].mp4" \
        'Successful descriptor-bound publication retained the HLS source.' "${hls_output_fd}"
    rm -f -- \
        "${hls_publish_replacement_result}" \
        "${hls_publish_replacement_temps[@]}" \
        "${OUTPUT_DIR}/Mock media [abc123].mkv"

    # 2^64+1 seconds must be rejected before Bash arithmetic. Converting first
    # wraps this value to 1 on a typical 64-bit shell and can turn an absurd
    # source duration into a plausible one-second value. The upper bound
    # also applies to fractional digits beyond microsecond precision.
    retained_reference="${TEST_ROOT}/oversized-hls-source.reference"
    for oversized_hls_duration in \
        '18446744073709551617.000000' \
        '0000000000000000000018446744073709551617.000000' \
        '9000000000000.0000001'; do
        prepare_argument_log "youtube-hls-duration-overflow-${oversized_hls_duration//[^[:alnum:]]/_}"
        oversized_duration_result="${TEST_ROOT}/youtube-hls-duration-overflow.result"
        rm -f -- "${oversized_duration_result}" \
            "${OUTPUT_DIR}/Mock media [abc123].mp4" \
            "${OUTPUT_DIR}/Mock media [abc123].mkv"
        duration_capture=$(mktemp -d --tmpdir="${TEST_ROOT}" 'hls-duration.XXXXXXXX' 2>/dev/null) \
            || test_error 'Cannot prepare the mock source-duration capture.'
        assert_status 65 'oversized HLS source duration is rejected before arithmetic' \
            env MOCK_FFPROBE_DURATION="${oversized_hls_duration}" \
            MOCK_YTDLP_RETAINED_SOURCE="${retained_reference}" \
            MOCK_FFPROBE_DURATION_CAPTURE="${duration_capture}" \
            MOCK_FFPROBE_DURATION_SOURCE="${OUTPUT_DIR}/Mock media [abc123].mp4" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${OUTPUT_DIR}" --mode video \
            --youtube-hls-firefox --machine-progress \
            --result-file "${oversized_duration_result}" \
            -- 'https://www.youtube.com/watch?v=youtube-hls-duration-overflow' {hls_output_fd}<&-
        assert_text_contains "${ASSERT_OUTPUT}" \
            'unable to determine the remux source duration' \
            'oversized HLS duration diagnostic'
        assert_hls_duration_reply "${duration_capture}" source "${oversized_hls_duration}"
        assert_mock_result_absent "${oversized_duration_result}" \
            'Oversized HLS duration published a result file.'
        assert_retained_mock_hls_remux "${OUTPUT_DIR}/Mock media [abc123].mp4" "${retained_reference}" \
            'Oversized HLS duration did not retain the repaired source.' 'mock media payload' "${hls_output_fd}"
        assert_mock_result_absent "${OUTPUT_DIR}/Mock media [abc123].mkv" \
            'Oversized HLS duration published an MKV.' "${hls_output_fd}"
        rm -- "${retained_reference}" "${OUTPUT_DIR}/Mock media [abc123].mp4"
    done

    prepare_argument_log 'youtube-hls-source-duration-missing'
    youtube_hls_source_duration_result="${TEST_ROOT}/youtube-hls-source-duration-result.txt"
    rm -f -- "${youtube_hls_source_duration_result}"
    duration_capture=$(mktemp -d --tmpdir="${TEST_ROOT}" 'hls-duration.XXXXXXXX' 2>/dev/null) \
        || test_error 'Cannot prepare the mock source-duration capture.'
    assert_status 65 'YouTube HLS refuses a remux with an unknown source duration' \
        env MOCK_FFPROBE_DURATION_EMPTY=1 MOCK_FFPROBE_DURATION_CAPTURE="${duration_capture}" \
        MOCK_FFPROBE_DURATION_SOURCE="${OUTPUT_DIR}/Mock media [abc123].mp4" \
        "${PROJECT_DIR}/src/download-video.sh" --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox --machine-progress --result-file "${youtube_hls_source_duration_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-source-duration' {hls_output_fd}<&-
    assert_hls_duration_reply "${duration_capture}" source
    assert_text_contains "${ASSERT_OUTPUT}" 'unable to determine the remux source duration' 'unknown HLS source duration diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" 'YTDLP_POSTPROCESS|error|FFmpegVideoRemuxer' 'unknown HLS source duration machine error'
    assert_mock_result_absent "${youtube_hls_source_duration_result}" \
        'Unknown HLS source duration published a result file.'
    [[ -f "${OUTPUT_DIR}/Mock media [abc123].mp4" ]] || fail 'Unknown HLS source duration did not retain the repaired MP4.'
    assert_mock_result_absent "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'Unknown HLS source duration published an MKV.' "${hls_output_fd}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].mp4"

    prepare_argument_log 'youtube-hls-final-duration-missing'
    youtube_hls_final_duration_result="${TEST_ROOT}/youtube-hls-final-duration-result.txt"
    rm -f -- "${youtube_hls_final_duration_result}"
    duration_capture=$(mktemp -d --tmpdir="${TEST_ROOT}" 'hls-duration.XXXXXXXX' 2>/dev/null) \
        || test_error 'Cannot prepare the mock final-duration capture.'
    youtube_hls_ffmpeg_args=$(mktemp --tmpdir="${TEST_ROOT}" 'hls-duration-ffmpeg.XXXXXXXX' 2>/dev/null) \
        || test_error 'Cannot prepare the remux output log.'
    assert_status 65 'YouTube HLS refuses an MKV with an unknown remuxed duration' \
        env MOCK_FFPROBE_MKV_DURATION_EMPTY=1 MOCK_FFPROBE_DURATION_CAPTURE="${duration_capture}" \
        MOCK_FFMPEG_ARG_LOG="${youtube_hls_ffmpeg_args}" \
        "${PROJECT_DIR}/src/download-video.sh" --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox --machine-progress --result-file "${youtube_hls_final_duration_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-final-duration' {hls_output_fd}<&-
    assert_hls_duration_reply "${duration_capture}" final
    assert_text_contains "${ASSERT_OUTPUT}" 'unable to determine the remuxed MKV duration' 'unknown remuxed MKV duration diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" 'YTDLP_POSTPROCESS|error|FFmpegVideoRemuxer' 'unknown remuxed MKV duration machine error'
    assert_mock_result_absent "${youtube_hls_final_duration_result}" \
        'Unknown remuxed MKV duration published a result file.'
    [[ -f "${OUTPUT_DIR}/Mock media [abc123].mp4" ]] || fail 'Unknown remuxed MKV duration did not retain the repaired MP4.'
    assert_mock_result_absent "${OUTPUT_DIR}/Mock media [abc123].mkv" \
        'Unknown remuxed MKV duration published a final MKV.' "${hls_output_fd}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].mp4"

    prepare_argument_log 'youtube-hls-remux-failure'
    youtube_hls_failed_result="${TEST_ROOT}/youtube-hls-failed-result.txt"
    assert_status 9 'YouTube HLS remux failure is propagated' \
        env MOCK_FFMPEG_EXIT_STATUS=9 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox --machine-progress \
        --result-file "${youtube_hls_failed_result}" \
        -- 'https://www.youtube.com/watch?v=youtube-hls-failure' {hls_output_fd}<&-
    assert_text_contains "${ASSERT_OUTPUT}" \
        'YTDLP_POSTPROCESS|error|FFmpegVideoRemuxer' \
        'YouTube HLS remux failure emits an error machine record'
    assert_mock_result_absent "${youtube_hls_failed_result}" \
        'A failed YouTube HLS remux published a result file.'
    [[ -f "${OUTPUT_DIR}/Mock media [abc123].mp4" ]] \
        || fail 'A failed YouTube HLS remux did not preserve the fixed MP4 intermediate.'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].mp4"

    prepare_argument_log 'youtube-hls-cli-no-result'
    local cli_final cli_root cli_root_fd cli_metadata cli_logs
    local -a cli_transactions=()
    cli_final="${OUTPUT_DIR}/Mock media [abc123].mkv"
    cli_root=$(python3 -IB "${PROJECT_DIR}/src/private-aria2-plan.py" private-root {hls_output_fd}<&-) \
        || test_error 'Cannot locate the private HLS fixture root.'
    exec {cli_root_fd}<"${cli_root}" || test_error 'Cannot open the private HLS fixture root.'
    assert_mock_result_absent "${cli_final}" 'The HLS CLI fixture already contains its final MKV.' "${hls_output_fd}"
    cli_logs="${MOCK_POST_CALL_LOG}.hls-cli"
    mkdir -m 700 -- "${cli_logs}" || test_error 'Cannot prepare the private HLS POST log directory.'
    (umask 077 && : >"${cli_logs}/transactions.nul") || test_error 'Cannot prepare the private HLS transaction receipt.'
    assert_status 0 'YouTube HLS CLI invocation without a result file' \
        env MOCK_ARG_LOG="${cli_logs}/arguments.nul" "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --youtube-hls-firefox \
        -- 'https://www.youtube.com/watch?v=youtube-hls-no-result' {cli_root_fd}<&- {hls_output_fd}<&-
    # The fresh final name has no independent transaction reference. Check its
    # current regular inode and the exact bytes emitted by the FFmpeg fixture.
    assert_retained_mock_hls_remux "${cli_final}" "${cli_final}" \
        'The HLS CLI did not publish the expected mock MKV.' 'mock remuxed media payload' "${hls_output_fd}"
    # The POST double observed the live private transaction before engine cleanup.
    read_arguments "${cli_logs}/transactions.nul" cli_transactions
    # The isolated transfer and the media pass share one transaction.
    ((${#cli_transactions[@]} == 2)) || test_error 'Invalid HLS CLI transaction count.'
    cli_metadata=${cli_transactions[0]}
    assert_equals "${cli_metadata}" "${cli_transactions[1]}" 'HLS CLI passes share one private transaction'
    if ! builtin test "${cli_metadata%/*}" = "${cli_root}" \
        || ! (shopt -u nocasematch && [[ ${cli_metadata##*/} == .yt-dlp-aria2.???????? ]]); then
        test_error 'Cannot identify the HLS CLI private transaction.'
    fi
    read_arguments "${cli_logs}/arguments.nul" youtube_hls_arguments
    assert_ytdlp_option_value youtube_hls_arguments --load-info-json "${cli_metadata}/transfer-plan.json" \
        'HLS CLI private transaction'
    assert_mock_result_absent "${cli_metadata}" \
        'The HLS CLI run left its private transaction directory.' "${cli_root_fd}"
    shopt -s nullglob
    youtube_hls_path_files=("${OUTPUT_DIR}"/.yt-dlp-path.*)
    shopt -u nullglob
    ((${#youtube_hls_path_files[@]} == 0)) \
        || fail 'The YouTube HLS CLI run left an internal result-path file.'
    rm -- "${cli_final}"
    exec {hls_output_fd}<&- || test_error 'Cannot close the HLS output directory.'
    exec {cli_root_fd}<&- || test_error 'Cannot close the private HLS fixture root.'

    assert_status 2 'YouTube HLS profile rejects audio mode' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --mode audio --youtube-hls-firefox \
        -- 'https://www.youtube.com/watch?v=youtube-audio'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '--youtube-hls-firefox is available only with --mode video.' \
        'YouTube HLS audio-mode diagnostic'

    assert_status 2 'YouTube HLS profile rejects non-YouTube URLs' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --mode video --youtube-hls-firefox \
        -- 'https://example.com/video'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '--youtube-hls-firefox requires a YouTube URL.' \
        'YouTube HLS URL diagnostic'

    assert_status 2 'YouTube HLS rejects an incompatible provider before track defaults' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --mode video --youtube-hls-firefox \
        -- 'https://www.arte.tv/fr/videos/000000-000-A/fixture/'
    assert_equals 'Error: --youtube-hls-firefox requires a YouTube URL.' "${ASSERT_OUTPUT}" \
        'The implicit track preset must not mask the explicit profile error.'
}

# Pin the replacement before starting the engine. The mock root owns both
# possible destinations and reclaims them only after child quiescence.
assert_mock_record_exchange() {
    (($# >= 5)) || test_error 'Expected record kind, status, label and engine arguments.'
    local kind=$1 expected=$2 label=$3 replacement held identity directory entry
    local -a records=()
    shift 3
    [[ -d ${TEST_ROOT} && ! -L ${TEST_ROOT} && ${TEST_ROOT} -ef /proc/self/fd/${TEST_ROOT_FD} ]] \
        || test_error 'Cannot authenticate the record exchange root.'
    [[ ${kind} == result || ${kind} == path ]] || test_error 'Unexpected record kind.'
    replacement=$(mktemp --tmpdir="${TEST_ROOT}" "mock-${kind}.XXXXXXXX") \
        || test_error 'Cannot prepare the mock record.'
    printf '%s\n' 'foreign result-record replacement' >"${replacement}" \
        || test_error 'Cannot write the mock record.'
    exec {held}<"${replacement}" || test_error 'Cannot retain the mock record.'
    identity=$(stat -Lc '%d:%i' -- "/proc/self/fd/${held}") \
        || test_error 'Cannot identify the mock record.'
    assert_status "${expected}" "${label}" \
        env MOCK_REPLACE_RESULT_RECORD_AFTER_WRITE=1 \
        MOCK_RECORD_ROOT_ID="${TEST_ROOT_IDENTITY}" \
        MOCK_RECORD_SOURCE="${replacement##*/}" MOCK_RECORD_SOURCE_ID="${identity}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio "$@" {held}<&-
    [[ -d ${TEST_ROOT} && ! -L ${TEST_ROOT} && ${TEST_ROOT} -ef /proc/self/fd/${TEST_ROOT_FD} ]] \
        || test_error 'The record exchange root changed.'
    [[ ! -e ${replacement} && ! -L ${replacement} ]] \
        || fail 'The replacement was not moved into the record slot.'
    if [[ ${kind} == result ]]; then
        directory=${TEST_ROOT}
    else
        directory=$(mock_private_metadata_directory) || exit "$?"
        for entry in plan.json cookies.txt aria2.input manifest.json; do
            [[ ! -e ${directory}/${entry} && ! -L ${directory}/${entry} ]] \
                || fail 'Preserved internal-record replacement retained authentication metadata.'
        done
    fi
    records=("${directory}/.yt-dlp-${kind}."????????)
    ((${#records[@]} == 1)) || fail 'Expected exactly one exchanged path record.'
    assert_mock_preserved_media "${records[0]}" "${held}" 'foreign result-record replacement' "${label}"
    exec {held}<&- || test_error 'Cannot close the mock record.'
}

# The final 75 alone does not identify which member of the PLAN pipeline
# failed. Observe both doubles and the engine's diagnosis independently.
assert_mock_plan_filter_failure() {
    (($# == 3)) || test_error 'Expected producer status, URL and label.'
    local expected=$1 url=$2 label=$3 proof post_reference status=0
    [[ ${expected} == 0 || ${expected} == 23 ]] || test_error 'Unexpected PLAN producer status.'
    proof=$(mktemp -d --tmpdir="${TEST_ROOT}" 'plan-filter.XXXXXXXX') \
        || test_error 'Cannot prepare PLAN receipts.'
    post_reference=$(capture_empty_mock_logs "${MOCK_POST_CALL_LOG}" "${MOCK_ARG_LOG}") \
        || test_error 'Cannot prepare POST activity observations.'
    env MOCK_PLAN_EXIT_STATUS="${expected}" MOCK_PIPELINE_REDACTOR_FAILURE=1 \
        MOCK_PLAN_OUTCOMES="${proof}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio -- "${url}" \
        >"${proof}/stdout" 2>"${proof}/stderr" || status=$?
    assert_equals 75 "${status}" "${label}"
    cmp -s -- "${MOCK_PLAN_CALL_LOG}" - <<<'call' \
        || test_error 'Expected exactly one PLAN attempt.'
    if [[ ! -f ${proof}/producer || -L ${proof}/producer ]] \
        || ! cmp -s -- "${proof}/producer" - <<<"${expected}"; then
        test_error 'Cannot confirm the PLAN producer exit.'
    fi
    if [[ ! -f ${proof}/filter || -L ${proof}/filter ]] \
        || ! cmp -s -- "${proof}/filter" - <<<'75'; then
        test_error 'Cannot confirm the diagnostic filter exit.'
    fi
    assert_file_has_line "${proof}/stderr" \
        '[YTDLP_DIAGNOSTIC_FILTER_FAILED] Cannot safely process yt-dlp diagnostics.' \
        'PLAN filter failure diagnostic'
    assert_file_has_line "${proof}/stderr" 'Download failed during format planning with exit code 75.' \
        'PLAN filter status diagnostic'
    assert_mock_logs_stayed_empty "${post_reference}" \
        'Failed PLAN allowed unexpected POST activity.' "${MOCK_POST_CALL_LOG}" "${MOCK_ARG_LOG}"
}

test_mock_engine_failure_paths() {
    local atomic_result_file existing_result_file existing_result_fd held_lock_fd
    local result_comparison=0
    local lock_file lock_key lock_root scheme
    local result_hardlink_fallback_file hardlink_failure_receipt
    local replaced_result_file
    local unsafe_output_dir unsafe_output_parent shared_media
    local unsafe_result_parent
    local unsafe_runtime_dir unsafe_runtime_parent

    # Scenario group: engine failures before yt-dlp invocation.
    prepare_argument_log 'invalid-output'
    assert_status 1 'nonexistent output directory is rejected' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${TEST_ROOT}/does-not-exist" \
        -- 'https://example.com/watch?v=bad-output'
    assert_text_contains "${ASSERT_OUTPUT}" 'destination directory does not exist' \
        'nonexistent output diagnostic'

    unsafe_output_parent="${TEST_ROOT}/unsafe-output-parent"
    unsafe_output_dir="${unsafe_output_parent}/destination"
    mkdir -p -- "${unsafe_output_dir}"
    chmod 0777 -- "${unsafe_output_parent}"
    chmod 0700 -- "${unsafe_output_dir}"
    prepare_argument_log 'shared-output-local-staging'
    assert_status 0 'shared non-sticky output ancestor uses local media staging' \
        run_mock_engine_with_private_umask "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${unsafe_output_dir}" \
        -- 'https://example.com/watch?v=unsafe-output-parent'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'requires local disk staging' \
        'shared output ancestor explicitly reports local media staging'
    shared_media="${unsafe_output_dir}/Mock media [abc123].webm"
    [[ ! -L ${shared_media} && -f ${shared_media} && -s ${shared_media} ]] \
        || fail 'Shared output ancestor did not receive the completed media.'
    assert_path_mode "${shared_media}" 644 'validated shared media permissions'
    rm -rf -- "${unsafe_output_parent}"

    unsafe_runtime_parent="${TEST_ROOT}/unsafe-runtime-parent"
    unsafe_runtime_dir="${unsafe_runtime_parent}/runtime"
    mkdir -p -- "${unsafe_runtime_dir}"
    chmod 0777 -- "${unsafe_runtime_parent}"
    chmod 0700 -- "${unsafe_runtime_dir}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log 'unsafe-runtime-fallback'
    assert_status 0 'unsafe XDG runtime ancestor uses the private /tmp fallback' \
        env XDG_RUNTIME_DIR="${unsafe_runtime_dir}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --mode audio \
        -- 'https://example.com/watch?v=unsafe-runtime-parent'
    assert_directory_empty "${unsafe_runtime_dir}" \
        'unsafe XDG runtime directory receives no private engine state'
    rm -rf -- "${unsafe_runtime_parent}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    assert_status 13 'missing result-file parent is rejected' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --result-file "${TEST_ROOT}/missing-parent/result.txt" \
        -- 'https://example.com/watch?v=bad-result-parent'
    assert_text_contains "${ASSERT_OUTPUT}" 'result-file directory is not writable' \
        'missing result parent diagnostic'

    unsafe_result_parent="${TEST_ROOT}/unsafe-result-parent"
    mkdir -p -- "${unsafe_result_parent}"
    chmod 0777 -- "${unsafe_result_parent}"
    assert_status 13 'shared non-sticky result-file ancestor is rejected' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --result-file "${unsafe_result_parent}/result.txt" \
        -- 'https://example.com/watch?v=unsafe-result-parent'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'result-file directory or one of its ancestors is unsafe' \
        'unsafe result-file ancestor diagnostic'
    assert_directory_empty "${unsafe_result_parent}" \
        'unsafe result-file ancestor creates no private record'
    chmod 0700 -- "${unsafe_result_parent}"
    rmdir -- "${unsafe_result_parent}"

    assert_status 2 'result-file line breaks are rejected' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --result-file "${TEST_ROOT}/bad"$'\n'"result.txt" \
        -- 'https://example.com/watch?v=bad-result-linebreak'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'result-file path must not contain line breaks' \
        'result-file line-break diagnostic'

    existing_result_file="${TEST_ROOT}/existing-result.txt"
    printf 'preserve this result\n' >"${existing_result_file}"
    exec {existing_result_fd}<"${existing_result_file}"
    prepare_argument_log 'existing-result-refusal'
    assert_status 13 'an existing result file is never overwritten' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --result-file "${existing_result_file}" \
        -- 'https://example.com/watch?v=existing-result' {existing_result_fd}<&-
    [[ -f ${existing_result_file} && ! -L ${existing_result_file} && ${existing_result_file} -ef /proc/self/fd/${existing_result_fd} ]] \
        || fail 'The existing result file was removed or replaced.'
    {
        cmp -s -- "${existing_result_file}" - || result_comparison=$?
    } <<<'preserve this result' || test_error 'Cannot supply the expected result-file bytes.'
    exec {existing_result_fd}<&-
    case ${result_comparison} in
        0) ;;
        1) fail 'The existing result file contents changed.' ;;
        *) test_error "Cannot compare the existing result file (status ${result_comparison})." ;;
    esac
    assert_text_contains "${ASSERT_OUTPUT}" \
        'result-file already exists; refusing to overwrite it' \
        'existing result refusal diagnostic'

    atomic_result_file="${TEST_ROOT}/atomic-result.txt"
    prepare_argument_log 'atomic-result-failure'
    printf '%s\n' "${OUTPUT_DIR}/Mock media [abc123].webm" >"${MOCK_POST_CALL_LOG}.expected"
    : >"${MOCK_POST_CALL_LOG}.comparison"
    assert_status 7 'failed engine run does not publish a result path' \
        env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_YTDLP_EXIT_STATUS=7 \
        MOCK_WRITE_RESULT_BEFORE_FAILURE=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --result-file "${atomic_result_file}" \
        -- 'https://example.com/watch?v=atomic-result'
    assert_result_input_observed
    [[ ! -e ${atomic_result_file} && ! -L ${atomic_result_file} ]] \
        || fail 'A failed engine run published a stale or partial result file.'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    result_hardlink_fallback_file="${TEST_ROOT}/result-hardlink-fallback.txt"
    hardlink_failure_receipt="${TEST_ROOT}/result-hardlink-refusal"
    : >"${hardlink_failure_receipt}"
    prepare_argument_log 'result-hardlink-fallback'
    assert_status 0 'result publication supports filesystems without hard links' \
        env MOCK_HARDLINK_UNAVAILABLE_AT="${result_hardlink_fallback_file}" \
        MOCK_HARDLINK_FAILURE_RECEIPT="${hardlink_failure_receipt}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        --result-file "${result_hardlink_fallback_file}" \
        -- 'https://example.com/watch?v=result-hardlink-fallback'
    assert_file_has_line "${hardlink_failure_receipt}" 'refused descriptor link' \
        'result hard-link refusal was injected'
    assert_mock_result_path "${result_hardlink_fallback_file}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm" \
        'result hard-link fallback publishes the verified path record'
    rm -f -- \
        "${result_hardlink_fallback_file}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm"

    # Mutation test: replace the temporary record after yt-dlp has written it.
    # The descriptor-bound record remains authoritative for normalization,
    # validation, and no-clobber publication; the foreign pathname is preserved.
    replaced_result_file="${TEST_ROOT}/replaced-result-record.txt"
    prepare_argument_log 'replaced-result-record'
    assert_mock_record_exchange result 13 'an unlinked authenticated result inode fails closed' \
        --result-file "${replaced_result_file}" \
        -- 'https://example.com/watch?v=replaced-result-record'
    [[ ! -e ${replaced_result_file} && ! -L ${replaced_result_file} ]] \
        || fail 'A replacement temporary record reached the public result path.'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'preserving a changed temporary path record' \
        'changed temporary result-record diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'private result-path pathname changed during publication' \
        'unlinked authenticated result-record refusal diagnostic'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'aria2-producer-status'
    assert_status 29 'aria2 pipeline preserves the transport status' \
        env LC_ALL=C.utf8 MOCK_ARIA2_EXIT_STATUS=29 \
        MOCK_ARIA2_INVALID_UTF8_DIAGNOSTIC=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=aria2-producer-status'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Download failed with exit code 29.' \
        'aria2 producer status diagnostic'
    assert_text_not_contains "${ASSERT_OUTPUT}" \
        'https://secret.example/private' \
        'aria2 producer diagnostic remains redacted'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'private-suffix-token' \
        'malformed UTF-8 cannot leave a private URL suffix unredacted'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Malformed diagnostic URL: [REDACTED_URL]' \
        'malformed UTF-8 URL is redacted under the inherited UTF-8 locale'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'CaseSensitive' \
        'aria2 diagnostics redact every supported HTTP scheme casing'
    for scheme in http https HTTP HTTPS hTtP hTtPs; do
        assert_text_contains "${ASSERT_OUTPUT}" "Scheme diagnostic ${scheme}: [REDACTED_URL]" \
            "aria2 preserves the redacted diagnostic for ${scheme}"
    done

    prepare_argument_log 'pipeline-redactor-status'
    assert_mock_plan_filter_failure 0 'https://example.com/watch?v=pipeline-redactor-status' \
        'a successful producer does not mask redactor failure'

    prepare_argument_log 'pipeline-redactor-priority'
    assert_mock_plan_filter_failure 23 'https://example.com/watch?v=pipeline-redactor-priority' \
        'redactor failure remains fatal when the producer also fails'

    # A second engine instance targeting the same canonical destination must fail
    # before yt-dlp can manipulate shared .part, merge, or remux files.
    # Destination locks are shared across all runtime-directory environments.
    lock_root="/tmp/yt-dlp-aria2-downloader-${EUID}"
    mkdir -p -- "${lock_root}"
    chmod 700 -- "${lock_root}"
    lock_key=$(printf '%s\0' "${OUTPUT_DIR}" | sha256sum)
    lock_key=${lock_key%% *}
    lock_file="${lock_root}/${lock_key}.lock"
    exec {held_lock_fd}>>"${lock_file}"
    chmod 600 -- "${lock_file}"
    flock --exclusive --nonblock "${held_lock_fd}"
    prepare_argument_log 'concurrent-output-lock'
    assert_status 75 'a concurrent writer to the same output directory is rejected' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --mode audio \
        -- 'https://example.com/watch?v=concurrent-output-lock'
    assert_text_contains "${ASSERT_OUTPUT}"$'\n' \
        "another download is already using the destination directory: ${OUTPUT_DIR}"$'\n' \
        'concurrent output lock diagnostic'
    assert_status 75 'the destination lock also excludes launches without XDG' \
        env -u XDG_RUNTIME_DIR \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=concurrent-output-lock-no-xdg'
    assert_text_contains "${ASSERT_OUTPUT}"$'\n' \
        "another download is already using the destination directory: ${OUTPUT_DIR}"$'\n' \
        'destination lock conflict without XDG'
    mkdir -m 700 -- "${TEST_ROOT}/alternate-runtime"
    assert_status 75 'the destination lock excludes another valid XDG root' \
        env XDG_RUNTIME_DIR="${TEST_ROOT}/alternate-runtime" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=concurrent-output-lock-other-xdg'
    assert_text_contains "${ASSERT_OUTPUT}"$'\n' \
        "another download is already using the destination directory: ${OUTPUT_DIR}"$'\n' \
        'destination lock conflict with another XDG root'
    flock --unlock "${held_lock_fd}"
    exec {held_lock_fd}>&-
}

# Callers have observed worker startup or the completed mutation.
# The PLAN and transfer vectors must already be complete and agree. Only the
# fixture's own runtime is eligible for test mutation or cleanup.
mock_private_metadata_directory() {
    local LC_ALL=C
    local argument parent cookie='' directory path
    local cookies=0 inputs=0 jars=0
    local -a plan_arguments=() transfer_arguments=()
    for path in "${MOCK_PLAN_CALL_LOG}" "${MOCK_PLAN_ARG_LOG}" "${MOCK_ARIA2_ARG_LOG}"; do
        [[ -f ${path} && ! -L ${path} ]] || test_error 'Missing or indirect metadata receipt.'
    done
    cmp -s -- "${MOCK_PLAN_CALL_LOG}" - <<<'call' \
        || test_error 'Expected one complete PLAN invocation.'
    read_arguments "${MOCK_PLAN_ARG_LOG}" plan_arguments
    read_arguments "${MOCK_ARIA2_ARG_LOG}" transfer_arguments

    local previous=''
    for argument in "${plan_arguments[@]}"; do
        if [[ ${previous} == --cookies ]]; then cookie=${argument}; fi
        case ${argument} in
            --cookies) ((cookies += 1)) ;;
            --cookies=*) test_error 'Unexpected inline PLAN cookie option.' ;;
            *) ;;
        esac
        previous=${argument}
    done
    parent="${TEST_ROOT}/runtime/yt-dlp-aria2-downloader-${EUID}"
    directory=${cookie%/*}
    [[ ${cookies} == 1 && ${cookie} == "${directory}/cookies.txt" &&
        ${directory%/*} == "${parent}" && ${directory##*/} =~ ^[.]yt-dlp-aria2[.][A-Za-z0-9]{8}$ ]] \
        || test_error 'Unexpected PLAN metadata location.'
    [[ -d ${TEST_ROOT} && ! -L ${TEST_ROOT} && ${TEST_ROOT} -ef /proc/self/fd/${TEST_ROOT_FD} ]] \
        || test_error 'The mock root changed before metadata inspection.'
    for path in "${TEST_ROOT}/runtime" "${parent}" "${directory}"; do
        [[ ! -L ${path} && -d ${path} && -O ${path} ]] \
            || test_error 'Unsafe mock metadata directory.'
    done
    for argument in "${transfer_arguments[@]}"; do
        case ${argument} in
            "--input-file=${directory}/aria2.input") ((inputs += 1)) ;;
            "--load-cookies=${cookie}") ((jars += 1)) ;;
            --input-file | --input-file=* | --load-cookies | --load-cookies=*)
                test_error 'PLAN and aria2 metadata receipts disagree.'
                ;;
            *) ;;
        esac
    done
    ((inputs == 1 && jars == 1)) || test_error 'Missing or duplicate aria2 metadata options.'
    printf '%s\n' "${directory}"
}

# Only the four fixed, quiescent synthetic trees are read. The separate
# post-crash workspace may still have live users and is not a fixture.
mock_staging_fingerprint() {
    (($# == 4)) || return 2
    python3 -IB - "$@" <<'PY_STAGING_FINGERPRINT'
"""Compare private test fixtures without echoing paths or file contents."""
import hashlib
import os
from pathlib import Path
import stat
import sys

MARKER = '.yt-dlp-aria2-owner-v1'
LEGACY = {'plan.json', 'cookies.txt'}
MARKED = LEGACY | {MARKER, 'aria2.input', 'manifest.json', 'foreign.txt'}


def identity(info):
    """Keep object identity and metadata, except access time affected by inspection."""
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def fingerprint():
    """A missing or altered test object is distinct from an inspection error."""
    records = []
    for path, names, mode in zip(sys.argv[1:], (LEGACY, MARKED, {MARKER}, {MARKER}),
                                 (0o700, 0o700, 0o755, 0o700), strict=True):
        root = Path(path)
        info = root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != mode
                or info.st_uid != os.geteuid() or set(os.listdir(root)) != names):
            return 'changed'
        records.append(identity(info))
        for name in sorted(names):
            entry = root / name
            info = entry.lstat()
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.geteuid() or not 0 < info.st_size <= 256):
                return 'changed'
            with entry.open('rb') as stream:
                data = stream.read(257)
                held = os.fstat(stream.fileno())
                if len(data) != info.st_size or identity(held) != identity(info):
                    raise OSError('incomplete fixture observation')
            records.append((name, identity(info), hashlib.sha256(data).hexdigest()))
    return hashlib.sha256(repr(records).encode('ascii')).hexdigest()


try:
    print(fingerprint())
except FileNotFoundError:
    print('changed')
except OSError:
    sys.exit(2)
PY_STAGING_FINGERPRINT
}

# The direct transfer uses one inline --dir and a generated name.
assert_aria2_staging_argument() {
    local LC_ALL=C
    local argument count=0 prefix="--dir=$1/.yt-dlp-aria2."
    shift
    for argument in "$@"; do
        case ${argument} in
            --dir=*)
                ((count += 1))
                [[ ${argument} =~ ^"${prefix}"[A-Za-z0-9]{8}$ ]] \
                    || fail 'Unexpected aria2 staging path.'
                ;;
            --dir | -d*) fail 'Unexpected alternate aria2 directory option.' ;;
            *) ;;
        esac
    done
    ((count == 1)) || fail 'Expected exactly one aria2 staging directory.'
}

test_mock_engine_private_staging() {
    local active_file_log active_file_pid active_file_plan active_file_replacement
    local active_file_result active_file_staging active_file_started
    local active_file_status active_file_termination_marker
    local ambiguous_marked attempt crash_log crash_pid crash_result crash_output
    local crash_start_time crash_status
    local crash_staging crash_started crash_started_seen cross_candidate
    local invalid_mode legacy_exact other_output owned_staging_leftover
    local initial_staging final_staging preserved_staging warning_status
    local warning_prefix='Warning: preserving legacy staging for manual inspection: '
    local -a staging_fixtures
    local prepared_logs=''
    local replacement_log replacement_original replacement_pid
    local replacement_result replacement_staging replacement_started
    local replacement_status replacement_termination_marker
    local successful_mutation_diagnostic successful_mutation_file
    local successful_mutation_name other_transfer_file
    local replacement_identities replacement_status_code
    local successful_mutation_staging successful_mutation_variable
    local -a successful_mutation_cases=(input manifest)
    local -a setgid_arguments sticky_arguments
    local setgid_output_dir setgid_protocol setgid_directory setgid_template
    local literal_dollar='%(id&$|$)s'
    local sticky_directory sticky_output_dir sticky_output_parent sticky_staging_leftover
    local staging_symlink_target symlink_candidate symlink_text
    local successful_mode successful_media

    # A root- or current-user-owned sticky shared ancestor protects private
    # children from other UIDs and must remain a supported destination shape.
    sticky_output_parent="${TEST_ROOT}/sticky-output-parent"
    sticky_output_dir="${sticky_output_parent}/destination"
    mkdir -p -- "${sticky_output_dir}"
    chmod 1777 -- "${sticky_output_parent}"
    chmod 0700 -- "${sticky_output_dir}"
    prepare_argument_log 'private-staging-sticky-output-parent'
    assert_status 0 'sticky shared output ancestor permits private staging' \
        env MOCK_OUTPUT_DIR="${sticky_output_dir}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${sticky_output_dir}" \
        --mode audio \
        -- 'https://example.com/watch?v=sticky-output-parent'
    sticky_directory=$(realpath -e -- "${sticky_output_dir}") \
        || test_error 'Cannot resolve the destination below the sticky parent.'
    read_arguments "${MOCK_ARIA2_ARG_LOG}" sticky_arguments
    assert_no_http_url_in_argv "${sticky_arguments[@]}"
    assert_aria2_staging_argument "${sticky_directory}" "${sticky_arguments[@]}"
    sticky_staging_leftover=$(find "${sticky_output_dir}" \
        -mindepth 1 -maxdepth 1 -name '.yt-dlp-aria2.*' -print -quit) \
        || test_error 'Cannot check for staging below the sticky parent.'
    [[ -z ${sticky_staging_leftover} ]] \
        || fail 'Sticky shared output ancestor retained private staging.'
    rm -rf -- "${sticky_output_parent}"

    # A local setgid destination must keep its own mode while the private
    # transfer directory beneath it must be exactly 0700, including on cleanup.
    for setgid_protocol in http http_dash_segments; do
        setgid_output_dir="${TEST_ROOT}/setgid-${setgid_protocol}"
        mkdir -- "${setgid_output_dir}"
        chmod -- 2755 "${setgid_output_dir}"
        assert_path_mode "${setgid_output_dir}" 2755 'setgid destination fixture'
        if [[ ${setgid_protocol} == http ]]; then
            prepare_argument_log 'private-staging-setgid-output'
        else
            prepare_argument_log 'private-staging-setgid-native'
            prepared_logs=$(capture_empty_mock_logs "${MOCK_ARIA2_ARG_LOG}") || exit "$?"
        fi
        assert_status 0 "setgid destination permits ${setgid_protocol} staging" \
            env MOCK_OUTPUT_DIR="${setgid_output_dir}" MOCK_PLAN_PROTOCOL="${setgid_protocol}" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${setgid_output_dir}" --mode audio \
            -- 'https://example.com/watch?v=setgid-output'
        # Both routes must exercise the local directory with the setgid bit.
        setgid_directory=$(realpath -e -- "${setgid_output_dir}") \
            || test_error 'Cannot resolve the setgid destination.'
        if [[ ${setgid_protocol} == http ]]; then
            read_arguments "${MOCK_ARIA2_ARG_LOG}" setgid_arguments
            assert_no_http_url_in_argv "${setgid_arguments[@]}"
            assert_array_contains_prefix setgid_arguments '--input-file=' \
                'direct transfer used the private aria2 input'
            assert_aria2_staging_argument "${setgid_directory}" "${setgid_arguments[@]}"
        else
            assert_mock_logs_stayed_empty "${prepared_logs}" \
                'Native transfer unexpectedly used aria2.' "${MOCK_ARIA2_ARG_LOG}"
            read_arguments "${MOCK_ARG_LOG}" setgid_arguments
            setgid_template=${setgid_directory//%/%%}
            setgid_template=${setgid_template//\$/"${literal_dollar}"}
            assert_ytdlp_option_value setgid_arguments '--output' \
                "${setgid_template}/Mock media [abc123].webm" 'native transfer used the setgid destination'
        fi
        successful_media="${setgid_output_dir}/Mock media [abc123].webm"
        [[ ! -L ${successful_media} && -f ${successful_media} && -s ${successful_media} ]] \
            || fail "No completed media for ${setgid_protocol} in the setgid destination."
        assert_text_not_contains "${ASSERT_OUTPUT}" 'requires local disk staging' \
            'setgid alone does not redirect the transfer'
        assert_text_not_contains "${ASSERT_OUTPUT}" 'preserving ambiguous active private aria2 staging' \
            'successful transfer cleans its staging directory'
        assert_path_mode "${setgid_output_dir}" 2755 'unchanged setgid destination'
        owned_staging_leftover=$(find "${setgid_output_dir}" \
            -mindepth 1 -maxdepth 1 -name '.yt-dlp-aria2.*' -print -quit)
        [[ -z ${owned_staging_leftover} ]] \
            || fail 'Setgid destination retained private staging.'
    done

    # Regression guard: active private staging cleanup must not follow a
    # pathname that has been replaced by a different filesystem object.
    replacement_started="${TEST_ROOT}/private-staging-replacement-started"
    replacement_result="${TEST_ROOT}/private-staging-replacement-result.txt"
    replacement_log="${TEST_ROOT}/private-staging-replacement.log"
    replacement_original="${TEST_ROOT}/private-staging-original"
    replacement_termination_marker="${TEST_ROOT}/private-staging-replacement-terminated"

    rm -f -- \
        "${replacement_started}" \
        "${replacement_result}" \
        "${replacement_log}" \
        "${replacement_termination_marker}"
    rm -rf -- "${replacement_original}"

    prepare_argument_log 'private-staging-active-replacement'

    env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_LONG_DOWNLOAD=1 \
        MOCK_STARTED_MARKER="${replacement_started}" \
        MOCK_TERMINATION_MARKER="${replacement_termination_marker}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --mode audio \
        --result-file "${replacement_result}" \
        -- 'https://example.com/watch?v=private-staging-active-replacement' \
        >"${replacement_log}" 2>&1 &
    replacement_pid=$!

    wait_for_file "${replacement_started}" 10 \
        'private staging replacement worker startup'

    replacement_staging=''
    for ((attempt = 0; attempt < 100; attempt++)); do
        replacement_staging=$(find "${OUTPUT_DIR}" \
            -mindepth 1 -maxdepth 1 -type d \
            -name '.yt-dlp-aria2.????????' -print -quit 2>/dev/null || true)
        [[ -n ${replacement_staging} ]] && break
        sleep 0.05
    done

    [[ -n ${replacement_staging} && -d ${replacement_staging} ]] \
        || fail 'Replacement scenario did not create private aria2 staging.'
    [[ -f ${replacement_staging}/.yt-dlp-aria2-owner-v1 ]] \
        || fail 'Replacement scenario staging ownership marker is missing.'

    # Move the transaction-owned directory away and create a different
    # directory at exactly the pathname retained by PRIVATE_ARIA2_STAGING.
    mv -- "${replacement_staging}" "${replacement_original}"

    mkdir -- "${replacement_staging}"
    chmod 700 -- "${replacement_staging}"

    printf '%s\n' 'yt-dlp-aria2-private-staging-v1' \
        >"${replacement_staging}/.yt-dlp-aria2-owner-v1"
    # Use an eligible basename so only the directory identity bars removal.
    printf '%s\n' 'foreign replacement must survive active cleanup' \
        >"${replacement_staging}/item-000.download"

    chmod 600 -- \
        "${replacement_staging}/.yt-dlp-aria2-owner-v1" \
        "${replacement_staging}/item-000.download"

    local replacement_fd
    exec {replacement_fd}<"${replacement_staging}/item-000.download"

    # TERM drives the real engine shutdown/EXIT cleanup path. The worker was
    # synchronized above; no timing window or arbitrary production sleep is
    # required to reproduce the replacement condition.
    kill -TERM -- "${replacement_pid}" 2>/dev/null \
        || fail 'Unable to terminate private staging replacement worker.'

    replacement_status=0
    wait "${replacement_pid}" 2>/dev/null || replacement_status=$?

    assert_equals '143' "${replacement_status}" \
        'private staging replacement TERM exit status'
    wait_for_file "${replacement_termination_marker}" 10 \
        'private staging replacement worker receives TERM'
    assert_mock_term_receipt "${replacement_termination_marker}" \
        "private staging replacement worker"
    assert_no_test_processes \
        'private staging replacement left worker processes'

    assert_mock_preserved_media "${replacement_staging}/item-000.download" "${replacement_fd}" \
        'foreign replacement must survive active cleanup' 'replacement staging'
    exec {replacement_fd}<&-
    [[ -d ${replacement_original} ]] \
        || fail 'Active cleanup unexpectedly followed the moved original staging.'

    assert_file_contains "${replacement_log}" \
        'preserving ambiguous active private aria2 staging directory' \
        'active staging replacement preservation diagnostic'

    rm -rf -- \
        "${replacement_staging}" \
        "${replacement_original}"
    rm -f -- \
        "${replacement_started}" \
        "${replacement_result}" \
        "${replacement_log}" \
        "${replacement_termination_marker}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm"

    # Replacing one identity-bound sensitive file inside the original staging
    # must preserve that replacement while still removing the remaining secret
    # metadata. Structural allowlisting alone must not erase the foreign inode.
    active_file_started="${TEST_ROOT}/private-staging-file-replacement-started"
    active_file_result="${TEST_ROOT}/private-staging-file-replacement-result.txt"
    active_file_log="${TEST_ROOT}/private-staging-file-replacement.log"
    active_file_termination_marker="${TEST_ROOT}/private-staging-file-replacement-terminated"
    rm -f -- \
        "${active_file_started}" \
        "${active_file_result}" \
        "${active_file_log}" \
        "${active_file_termination_marker}"

    prepare_argument_log 'private-staging-active-file-replacement'
    env MOCK_LONG_DOWNLOAD=1 \
        MOCK_STARTED_MARKER="${active_file_started}" \
        MOCK_TERMINATION_MARKER="${active_file_termination_marker}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        --mode audio \
        --result-file "${active_file_result}" \
        -- 'https://example.com/watch?v=private-staging-active-file-replacement' \
        >"${active_file_log}" 2>&1 &
    active_file_pid=$!

    wait_for_file "${active_file_started}" 10 \
        'private staging sensitive-file replacement worker startup'
    active_file_staging=$(mock_private_metadata_directory) || exit "$?"
    [[ -n ${active_file_staging} && -d ${active_file_staging} ]] \
        || fail 'Sensitive-file replacement staging was not created.'
    active_file_plan="${active_file_staging}/plan.json"
    [[ -f ${active_file_plan} && -f ${active_file_staging}/aria2.input &&
        -f ${active_file_staging}/manifest.json ]] \
        || fail 'Sensitive-file replacement metadata was not initialized.'

    active_file_replacement="${active_file_plan}.foreign-replacement"
    printf '%s\n' 'foreign allowlisted-name replacement must survive cleanup' \
        >"${active_file_replacement}"
    chmod 600 -- "${active_file_replacement}"
    local active_plan_fd
    exec {active_plan_fd}<"${active_file_replacement}"
    mv -Tf -- "${active_file_replacement}" "${active_file_plan}"
    kill -TERM -- "${active_file_pid}" 2>/dev/null \
        || fail 'Unable to terminate sensitive-file replacement worker.'
    active_file_status=0
    wait "${active_file_pid}" 2>/dev/null || active_file_status=$?

    assert_equals '143' "${active_file_status}" \
        'private staging sensitive-file replacement TERM exit status'
    wait_for_file "${active_file_termination_marker}" 10 \
        'private staging sensitive-file replacement receives TERM'
    assert_mock_term_receipt "${active_file_termination_marker}" \
        "private staging sensitive-file replacement worker"
    assert_mock_preserved_media "${active_file_plan}" "${active_plan_fd}" \
        'foreign allowlisted-name replacement must survive cleanup' \
        'identity-changed private plan replacement'
    exec {active_plan_fd}<&-
    local removed_metadata
    for removed_metadata in cookies.txt aria2.input manifest.json; do
        [[ ! -e ${active_file_staging}/${removed_metadata} && ! -L ${active_file_staging}/${removed_metadata} ]] \
            || fail 'Sensitive-file replacement cleanup retained transaction secrets.'
    done
    assert_file_contains "${active_file_log}" \
        'preserving ambiguous private aria2 authentication metadata' \
        'sensitive-file replacement preservation diagnostic'
    assert_no_test_processes \
        'private staging sensitive-file replacement left worker processes'
    # Leave all three metadata cases to the descriptor-anchored root cleanup.
    # Never recursively remove a path derived from recorded arguments.
    rm -f -- \
        "${active_file_started}" \
        "${active_file_result}" \
        "${active_file_log}" \
        "${active_file_termination_marker}"

    # Mutation tests: even after aria2 and commit report success, cleanup may
    # remove only the exact sensitive inode recorded at creation time.
    for successful_mutation_name in "${successful_mutation_cases[@]}"; do
        case ${successful_mutation_name} in
            input)
                successful_mutation_variable=MOCK_REPLACE_ARIA2_INPUT_BEFORE_EXIT
                successful_mutation_file=aria2.input
                other_transfer_file=manifest.json
                successful_mutation_diagnostic='unable to remove the private aria2 input file'
                ;;
            manifest)
                successful_mutation_variable=MOCK_REPLACE_ARIA2_MANIFEST_BEFORE_EXIT
                successful_mutation_file=manifest.json
                other_transfer_file=aria2.input
                successful_mutation_diagnostic='unable to remove the private aria2 transfer manifest'
                ;;
            *) fail "Unknown successful mutation case: ${successful_mutation_name}" ;;
        esac
        replacement_identities=$(mktemp --tmpdir="${TEST_ROOT}" 'aria2-replacement.XXXXXXXX') \
            || test_error 'Cannot create the aria2 replacement identity receipt.'
        prepare_argument_log \
            "private-staging-success-${successful_mutation_name}-replacement"
        assert_status 13 \
            "successful transfer preserves replaced aria2 ${successful_mutation_name}" \
            env "${successful_mutation_variable}=1" \
            MOCK_ARIA2_REPLACEMENT_IDENTITIES="${replacement_identities}" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${OUTPUT_DIR}" \
            --mode audio \
            -- "https://example.com/watch?v=successful-${successful_mutation_name}-replacement"
        assert_text_contains "${ASSERT_OUTPUT}" \
            "${successful_mutation_diagnostic}" \
            "replaced aria2 ${successful_mutation_name} removal diagnostic"
        successful_mutation_staging=$(mock_private_metadata_directory) || exit "$?"
        [[ -n ${successful_mutation_staging} ]] || test_error 'Cannot locate the private aria2 staging directory.'
        replacement_status_code=0
        python3 -IB - "${replacement_identities}" "${successful_mutation_staging}" \
            "${successful_mutation_file}" "${other_transfer_file}" <<'PY_REPLACEMENT_IDENTITY' || replacement_status_code=$?
import os
import re
import stat
import sys


def check_entries(directory, receipt_name, leaf_name, other_name):
    try:
        leaf = os.stat(leaf_name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return 4
    if not stat.S_ISREG(leaf.st_mode):
        return 4
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    descriptor = os.open(receipt_name, flags)
    with os.fdopen(descriptor, "rb") as receipt:
        if not stat.S_ISREG(os.fstat(receipt.fileno()).st_mode):
            return 2
        # A Linux device and inode fit 20 decimal digits each, plus colon and NUL.
        record = receipt.read(43)
    match = re.fullmatch(rb"(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})\x00", record)
    if not match or any(int(part) >= 1 << 64 for part in match.groups()):
        return 2
    pinned = os.stat(receipt_name + "." + leaf_name, follow_symlinks=False)
    if not stat.S_ISREG(pinned.st_mode) or tuple(map(int, match.groups())) != (pinned.st_dev, pinned.st_ino):
        return 2
    if not os.path.samestat(leaf, pinned):
        return 3
    for sibling in ("plan.json", "cookies.txt", other_name):
        try:
            os.stat(sibling, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        return 5
    return 0


record_path, stage_path, leaf_name, other_name = sys.argv[1:]
try:
    stage = os.open(stage_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
except FileNotFoundError:
    raise SystemExit(4)
except OSError:
    raise SystemExit(2)
status = 2
try:
    status = check_entries(stage, record_path, leaf_name, other_name)
except OSError:
    pass
finally:
    try:
        os.close(stage)
    except OSError:
        status = status or 2
raise SystemExit(status)
PY_REPLACEMENT_IDENTITY
        case ${replacement_status_code} in
            0) ;;
            3) fail "Replaced aria2 ${successful_mutation_name} inode changed." ;;
            4) fail "Replaced aria2 ${successful_mutation_name} inode was removed." ;;
            5) fail "Replaced aria2 ${successful_mutation_name} retained other secrets." ;;
            *) test_error "Cannot verify the aria2 replacement identity (status ${replacement_status_code})." ;;
        esac
        assert_text_contains "${ASSERT_OUTPUT}" \
            'preserving ambiguous private aria2 authentication metadata' \
            "replaced aria2 ${successful_mutation_name} preservation diagnostic"
        rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm" "${replacement_identities}" \
            "${replacement_identities}.${successful_mutation_file}"
    done

    # The conservative replacement protection must not turn ordinary owned
    # staging into a leak: a normal successful transaction still cleans it.
    for successful_mode in audio video; do
        prepare_argument_log "private-staging-normal-cleanup-${successful_mode}"
        assert_status 0 "owned active ${successful_mode} staging is cleaned normally" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${OUTPUT_DIR}" \
            --mode "${successful_mode}" \
            -- 'https://example.com/watch?v=private-staging-normal-cleanup'
        # The mock reports WEBM for both modes; real-tool qualification also
        # checks the actual audio extraction and video remux outputs.
        successful_media="${OUTPUT_DIR}/Mock media [abc123].webm"
        [[ ! -L ${successful_media} && -f ${successful_media} && -s ${successful_media} ]] \
            || fail "Successful ${successful_mode} transaction did not publish its final media."
        assert_text_not_contains "${ASSERT_OUTPUT}" 'preserving ambiguous' \
            "normal ${successful_mode} cleanup has no ambiguity"

        owned_staging_leftover=$(find "${OUTPUT_DIR}" \
            -mindepth 1 -maxdepth 1 \
            -name '.yt-dlp-aria2.*' -print -quit)
        [[ -z ${owned_staging_leftover} ]] \
            || fail 'A normal transaction left owned private aria2 staging behind.'

        rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    done

    # SIGKILL cannot run cleanup. A later session must preserve all legacy
    # residues because familiar names and markers do not authenticate the
    # previous session's identities or prove its descendants have stopped.
    # Keep the deliberately active crash checkpoint separate from later
    # scenarios; all crash/residue assertions still share this destination.
    crash_output="${TEST_ROOT}/private-staging-crash-output"
    mkdir -p -- "${crash_output}"
    crash_started="${TEST_ROOT}/private-staging-crash-started"
    crash_result="${TEST_ROOT}/private-staging-crash-result.txt"
    crash_log="${TEST_ROOT}/private-staging-crash.log"
    rm -f -- "${crash_started}" "${crash_result}" "${crash_log}"
    prepare_argument_log 'private-staging-crash'

    setsid env \
        MOCK_OUTPUT_DIR="${crash_output}" \
        YTDLP_ARIA2_SUPERVISED_SESSION=true \
        MOCK_LONG_DOWNLOAD=1 \
        MOCK_STARTED_MARKER="${crash_started}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${crash_output}" \
        --mode audio \
        --result-file "${crash_result}" \
        -- 'https://example.com/watch?v=private-staging-crash' \
        >"${crash_log}" 2>&1 &
    crash_pid=$!
    # shellcheck disable=SC2310 # An unavailable launch generation must abort the crash fixture.
    read_mock_process_start_time crash_start_time "${crash_pid}" \
        || fail 'Unable to capture the private-staging crash launcher identity.'

    crash_started_seen=false
    for ((attempt = 0; attempt < 200; attempt++)); do
        if [[ -f ${crash_started} ]]; then
            crash_started_seen=true
            break
        fi
        sleep 0.05
    done
    [[ ${crash_started_seen} == true ]] \
        || fail 'Private staging crash worker did not start.'

    crash_staging=''
    for ((attempt = 0; attempt < 100; attempt++)); do
        crash_staging=$(find "${crash_output}" \
            -mindepth 1 -maxdepth 1 -type d \
            -name '.yt-dlp-aria2.????????' -print -quit 2>/dev/null || true)
        [[ -n ${crash_staging} ]] && break
        sleep 0.05
    done
    [[ -n ${crash_staging} && -d ${crash_staging} ]] \
        || fail 'Crash scenario did not create a private aria2 staging directory.'
    [[ -f ${crash_staging}/.yt-dlp-aria2-owner-v1 ]] \
        || fail 'Crash staging ownership marker is missing.'

    mock_private_metadata_directory >/dev/null
    wait_for_worker_registration_cleanup 5 \
        'Crash worker readiness cleanup'

    # The crash launcher is our direct child and owns its new session. Keep
    # its generation and pidfd as the authority for the group signal.
    python3 -I -B - "${PROJECT_DIR}/tests/process-observer.py" \
        "${crash_pid}" "${crash_start_time}" "${BASHPID}" <<'PY_OWNED_STAGING_CRASH'
import importlib.util
import os
import signal
import sys

helper, raw_pid, raw_start, raw_owner = sys.argv[1:]
pid, start, owner = map(int, (raw_pid, raw_start, raw_owner))
spec = importlib.util.spec_from_file_location('staging_crash_observer', helper)
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)
marker = b'YTDLP_ARIA2_MOCK_PROCESS_TOKEN=' + os.environb[b'YTDLP_ARIA2_MOCK_PROCESS_TOKEN']
descriptor = None
status = 0
phase = 'pidfd open'
try:
    descriptor = os.pidfd_open(pid)
    phase = 'owned session verification'
    row = observer.current_process(pid)
    if (row is None or row['state'] in ('Z', 'X', 'x') or row['start'] != start
            or row['parent'] != owner or row['group'] != pid or row['session'] != pid
            or not observer.token_process_is_live(pid, marker)):
        raise ValueError('unconfirmed staging session')
    phase = 'group signal'
    # Linux UAPI <linux/pidfd.h> binds this operation to the pidfd's group.
    pidfd_signal_process_group = 1 << 2
    signal.pidfd_send_signal(descriptor, signal.SIGKILL, None, pidfd_signal_process_group)
except (OSError, ValueError):
    print(f'FAIL: staging crash {phase} refused.', file=sys.stderr)
    status = 70
finally:
    if descriptor is not None:
        try:
            os.close(descriptor)
        except OSError:
            print('FAIL: staging crash pidfd close refused.', file=sys.stderr)
            status = 70
    try:
        observer.close_utilities()
    except OSError:
        print('FAIL: staging crash observer close refused.', file=sys.stderr)
        status = 70
sys.exit(status)
PY_OWNED_STAGING_CRASH
    crash_status=0
    wait "${crash_pid}" || crash_status=$?
    assert_equals 137 "${crash_status}" 'owned private-staging crash SIGKILL status'
    assert_no_test_processes 'private staging crash left a live mock process'

    [[ -d ${crash_staging} ]] \
        || fail 'SIGKILL unexpectedly ran private staging cleanup.'
    assert_mock_result_absent "${crash_result}" \
        'SIGKILL crash published a result-file.'

    legacy_exact="${crash_output}/.yt-dlp-aria2.LEGACY01"
    ambiguous_marked="${crash_output}/.yt-dlp-aria2.AMBIG001"
    invalid_mode="${crash_output}/.yt-dlp-aria2.BADMODE1"
    staging_symlink_target="${TEST_ROOT}/private-staging-symlink-target"
    symlink_candidate="${crash_output}/.yt-dlp-aria2.SYMLINK1"
    other_output="${TEST_ROOT}/private-staging-other-output"
    cross_candidate="${other_output}/.yt-dlp-aria2.CROSS001"

    mkdir -p -- "${legacy_exact}" "${ambiguous_marked}" \
        "${invalid_mode}" "${staging_symlink_target}" "${cross_candidate}"
    chmod 700 -- "${legacy_exact}" "${ambiguous_marked}" \
        "${staging_symlink_target}" "${other_output}" "${cross_candidate}"
    chmod 755 -- "${invalid_mode}"

    printf '%s\n' '{}' >"${legacy_exact}/plan.json"
    printf '%s\n' '# Netscape HTTP Cookie File' >"${legacy_exact}/cookies.txt"
    chmod 600 -- "${legacy_exact}/plan.json" "${legacy_exact}/cookies.txt"

    printf '%s\n' 'yt-dlp-aria2-private-staging-v1' \
        >"${ambiguous_marked}/.yt-dlp-aria2-owner-v1"
    printf '%s\n' '{"url":"https://secret.example/private"}' \
        >"${ambiguous_marked}/plan.json"
    printf '%s\n' '# Netscape HTTP Cookie File' \
        >"${ambiguous_marked}/cookies.txt"
    printf '%s\n' \
        'https://secret.example/signed?token=do-not-retain' \
        '  header=Authorization: Bearer do-not-retain' \
        >"${ambiguous_marked}/aria2.input"
    printf '%s\n' \
        '{"output_dir":"/private/output","items":[]}' \
        >"${ambiguous_marked}/manifest.json"
    printf '%s\n' 'foreign payload' >"${ambiguous_marked}/foreign.txt"
    chmod 600 -- \
        "${ambiguous_marked}/.yt-dlp-aria2-owner-v1" \
        "${ambiguous_marked}/plan.json" \
        "${ambiguous_marked}/cookies.txt" \
        "${ambiguous_marked}/aria2.input" \
        "${ambiguous_marked}/manifest.json" \
        "${ambiguous_marked}/foreign.txt"

    printf '%s\n' 'yt-dlp-aria2-private-staging-v1' \
        >"${invalid_mode}/.yt-dlp-aria2-owner-v1"
    chmod 600 -- "${invalid_mode}/.yt-dlp-aria2-owner-v1"

    printf '%s\n' 'target must survive' >"${staging_symlink_target}/sentinel"
    ln -s -- "${staging_symlink_target}" "${symlink_candidate}"

    printf '%s\n' 'yt-dlp-aria2-private-staging-v1' \
        >"${cross_candidate}/.yt-dlp-aria2-owner-v1"
    chmod 600 -- "${cross_candidate}/.yt-dlp-aria2-owner-v1"

    staging_fixtures=("${legacy_exact}" "${ambiguous_marked}" "${invalid_mode}" "${cross_candidate}")
    initial_staging=$(mock_staging_fingerprint "${staging_fixtures[@]}") \
        || test_error 'Cannot inspect staging fixture before launch.'
    [[ ${initial_staging} =~ ^[0123456789abcdef]{64}$ ]] \
        || test_error 'Cannot admit initial staging fixture.'

    prepare_argument_log 'private-staging-crash-reservation'
    prepared_logs=$(capture_empty_mock_logs "${MOCK_POST_CALL_LOG}" "${MOCK_ARIA2_ARG_LOG}") \
        || exit "$?"
    assert_status_split 75 'uncertain crash keeps conflicting media reserved' \
        env MOCK_OUTPUT_DIR="${crash_output}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${crash_output}" --mode audio \
        -- 'https://example.com/watch?v=private-staging-crash'
    assert_mock_receipt "${MOCK_PLAN_CALL_LOG}" call 'conflicting retry reached planning'
    _text_contains_literal $'\n'"${ASSERT_STDERR}"$'\n' \
        $'\nError: [RESOURCE_BUSY] media resources remain reserved after an unconfirmed shutdown; inspect the preserved session\n' \
        || fail 'The retry did not encounter the active crash checkpoint.'
    assert_mock_logs_stayed_empty "${prepared_logs}" \
        'An unconfirmed crash allowed another transfer into its resources.' \
        "${MOCK_POST_CALL_LOG}" "${MOCK_ARIA2_ARG_LOG}"

    prepare_argument_log 'private-staging-preservation'
    assert_status 0 'abandoned private staging preservation' \
        env MOCK_OUTPUT_DIR="${crash_output}" \
        MOCK_MEDIA_BASENAME='Independent media [def456]' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${crash_output}" \
        --mode audio \
        -- 'https://example.com/watch?v=private-staging-preservation'

    [[ -d ${crash_staging} ]] \
        || fail 'A previous-session marker incorrectly authorized crash cleanup.'
    [[ -d ${legacy_exact} ]] \
        || fail 'Legacy filenames incorrectly authorized deletion.'
    [[ -d ${ambiguous_marked} ]] \
        || fail 'Ambiguous marked staging was deleted.'
    [[ -f ${ambiguous_marked}/plan.json &&
        -f ${ambiguous_marked}/cookies.txt &&
        -f ${ambiguous_marked}/aria2.input &&
        -f ${ambiguous_marked}/manifest.json ]] \
        || fail 'Unauthenticated previous-session metadata was deleted automatically.'
    [[ -f ${ambiguous_marked}/foreign.txt ]] \
        || fail 'Abandoned marked staging inspection removed an unknown artifact.'
    [[ -d ${invalid_mode} ]] \
        || fail 'Invalid-mode staging was deleted.'
    [[ -L ${symlink_candidate} && -d ${staging_symlink_target} &&
        ! -L ${staging_symlink_target} && -f ${staging_symlink_target}/sentinel &&
        ! -L ${staging_symlink_target}/sentinel ]] \
        || fail 'Staging symlink or its target was modified.'
    # Preserve trailing newlines in the link text without copying it to diagnostics.
    symlink_text=$(readlink -n -- "${symlink_candidate}" 2>/dev/null && printf '.') \
        || test_error 'Cannot read the preserved staging symlink.'
    builtin test "${symlink_text}" = "${staging_symlink_target}." \
        || fail 'Staging symlink target changed.'
    assert_file_text_lf "${staging_symlink_target}/sentinel" 'target must survive' \
        'Staging symlink target sentinel contents changed.' 'Cannot verify staging symlink target sentinel'
    [[ -d ${cross_candidate} ]] \
        || fail 'A different output directory was cleaned cross-destination.'
    final_staging=$(mock_staging_fingerprint "${staging_fixtures[@]}") \
        || test_error 'Cannot inspect staging fixture after launch.'
    [[ ${final_staging} == changed || ${final_staging} =~ ^[0123456789abcdef]{64}$ ]] \
        || test_error 'Cannot inspect staging fixture from a malformed receipt.'
    [[ ${final_staging} == "${initial_staging}" ]] \
        || fail 'An abandoned staging fixture changed.'
    # One warning about a different directory is insufficient. Do not copy
    # the complete engine log into the test failure diagnostic.
    for preserved_staging in "${crash_staging}" "${legacy_exact}" "${ambiguous_marked}" \
        "${invalid_mode}" "${symlink_candidate}" "${cross_candidate}"; do
        warning_status=0
        _text_contains_literal $'\n'"${ASSERT_OUTPUT}"$'\n' \
            $'\n'"${warning_prefix}${preserved_staging##*/}"$'\n' \
            || warning_status=$?
        case ${warning_status} in
            0)
                [[ ${preserved_staging} != "${cross_candidate}" ]] \
                    || fail 'Cross-destination staging preservation warning.'
                ;;
            1)
                [[ ${preserved_staging} == "${cross_candidate}" ]] \
                    || fail 'Missing staging preservation warning.'
                ;;
            *) test_error 'Cannot inspect staging preservation warning.' ;;
        esac
    done

    rm -rf -- \
        "${crash_staging}" \
        "${legacy_exact}" \
        "${ambiguous_marked}" \
        "${invalid_mode}" \
        "${symlink_candidate}" \
        "${staging_symlink_target}" \
        "${other_output}"
    rm -f -- "${crash_output}/Independent media [def456].webm"
}

test_mock_engine_network_destination() {
    local scenario mode protocol network_output result_file phase_log final_path
    local legacy_staging legacy_identity current_legacy_identity
    local final_entries filesystem_magic
    local scenario_url='https://example.com/watch?v=network-fixture'
    local -a profile_arguments=()

    for scenario in direct-video direct-audio native-hls native-dash youtube-hls; do
        network_output="${TEST_ROOT}/network espace é % [${scenario}]"
        result_file="${TEST_ROOT}/network-${scenario}.result"
        final_path="${network_output}/Mock media [abc123].webm"
        phase_log="${TEST_ROOT}/network-${scenario}.phases"
        mkdir -- "${network_output}"
        chmod 0755 -- "${network_output}"
        legacy_staging="${network_output}/.yt-dlp-aria2.ABCDEFGH"
        mkdir -m 0755 -- "${legacy_staging}"
        printf '%s\n' 'yt-dlp-aria2-private-staging-v1' \
            >"${legacy_staging}/.yt-dlp-aria2-owner-v1"
        chmod 0755 -- "${legacy_staging}/.yt-dlp-aria2-owner-v1"
        legacy_identity=$(stat -c '%d:%i:%u:%a:%Y:%Z' -- \
            "${legacy_staging}" "${legacy_staging}/.yt-dlp-aria2-owner-v1")
        printf '%s\n' 'preexisting media' >"${network_output}/existing-media"
        filesystem_magic=0xfe534d42
        mode=video
        protocol=http
        profile_arguments=()
        scenario_url='https://example.com/watch?v=network-fixture'
        case ${scenario} in
            direct-audio)
                mode=audio
                filesystem_magic=0xff534d42
                ;;
            native-hls) protocol=m3u8_native ;;
            native-dash) protocol=http_dash_segments ;;
            youtube-hls)
                protocol=m3u8_native
                profile_arguments=(--youtube-hls-firefox)
                final_path="${network_output}/Mock media [abc123].mkv"
                scenario_url='https://www.youtube.com/watch?v=network-fixture'
                ;;
            *) ;;
        esac
        prepare_argument_log "network-${scenario}"
        assert_status 0 "permissive media destination ${scenario}" \
            run_mock_engine_with_private_umask env MOCK_NETWORK_PERMISSIONS=1 \
            MOCK_NETWORK_FS_MAGIC="${filesystem_magic}" \
            MOCK_MEDIA_BASENAME='Mock media [abc123]' MOCK_YOUTUBE_HLS_SOURCE_EXT=mp4 \
            MOCK_NETWORK_CHECK="${MOCK_BIN}/network-check.py" \
            MOCK_NETWORK_PHASE_LOG="${phase_log}" \
            MOCK_OUTPUT_DIR="${network_output}" \
            MOCK_NETWORK_DESTINATION="${network_output}" \
            MOCK_PLAN_PROTOCOL="${protocol}" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${network_output}" --mode "${mode}" \
            --result-file "${result_file}" "${profile_arguments[@]}" \
            -- "${scenario_url}"
        [[ ! -L ${result_file} && -f ${result_file} && -s ${result_file} ]] \
            || fail "No final result for ${scenario}."
        assert_mock_result_path "${result_file}" "${final_path}" "Network ${scenario} result"
        [[ ! -L ${final_path} && -f ${final_path} && -s ${final_path} ]] \
            || fail "Final media was not published to the selected destination for ${scenario}."
        assert_path_mode "${final_path}" 644 "validated shared media permissions for ${scenario}"
        assert_path_mode "${result_file}" 600 "private ${scenario} result record"
        assert_file_has_line "${phase_log}" "filesystem:${filesystem_magic}" \
            'non-local classification uses the selected destination descriptor'
        current_legacy_identity=$(stat -c '%d:%i:%u:%a:%Y:%Z' -- \
            "${legacy_staging}" "${legacy_staging}/.yt-dlp-aria2-owner-v1")
        assert_equals "${legacy_identity}" "${current_legacy_identity}" \
            'a preexisting staging directory and marker are untouched'
        assert_file_has_line "${network_output}/existing-media" 'preexisting media' \
            'preexisting media survives network publication'
        # shellcheck disable=SC2312 # The mock entry point enables pipefail for this counting pipeline.
        final_entries=$(find "${network_output}" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l)
        assert_equals 3 "${final_entries}" \
            'destination contains only final media and the two preexisting entries'
        assert_mock_network_records "${scenario}" "${phase_log}"
        assert_text_not_contains "${ASSERT_OUTPUT}" 'preserving ambiguous' \
            'normal network completion does not refuse active staging cleanup'

        assert_file_has_line "${phase_log}" 'plan:private' \
            "private metadata during ${scenario} extraction"
        assert_file_not_contains "${phase_log}" 'leaked' \
            "secrets absent from destination during ${scenario}"
        env MOCK_NETWORK_PHASE_LOG="${phase_log}" \
            MOCK_OUTPUT_DIR="${network_output}" \
            python3 -I -B "${MOCK_BIN}/network-check.py" final
        assert_text_not_contains "${ASSERT_OUTPUT}" 'NETWORK_FIXTURE_' \
            "diagnostics contain no sentinel for ${scenario}"
        if [[ ${protocol} == http ]]; then
            assert_file_has_line "${phase_log}" 'aria2:private' \
                'direct aria2 metadata remains private while in use'
        fi
        if [[ ${protocol} == m3u8_native ]]; then
            assert_file_has_line "${phase_log}" 'isolated:private' \
                "private metadata while FFmpeg is hidden for ${scenario}"
        fi
        assert_file_has_line "${phase_log}" 'native:private' \
            "yt-dlp transfer/postprocess metadata for ${scenario}"
    done
}

# Discover retained media from the fresh fixture, never from a diagnostic.
# Only cleanup_test_root may remove the fixture, after process quiescence.
read_retained_mock_workspace() {
    (($# == 3)) || test_error 'Expected an output name, private cache and workspace prefix.'
    local output_name=$1 cache=$2 prefix=$3
    local parent="${cache}/yt-dlp-aria2-downloader-${EUID}"
    local -a matches

    builtin test "${cache%/*}" = "${TEST_ROOT}" \
        || test_error 'Retained media cache must be a direct child of the mock root.'
    [[ ${TEST_ROOT} -ef /proc/self/fd/${TEST_ROOT_FD} && ! -L ${TEST_ROOT} &&
        -d ${cache} && ! -L ${cache} && -d ${parent} && ! -L ${parent} ]] \
        || test_error 'Cannot authenticate the retained media parent.'
    matches=("${parent}"/"${prefix}".????????)
    [[ ${#matches[@]} == 1 && -d ${matches[0]} && ! -L ${matches[0]} ]] \
        || fail 'Expected exactly one private retained workspace.'
    printf -v "${output_name}" '%s' "${matches[0]}"
}

# HTTP goes through aria2 and a native replay. HLS has no aria2 step, but a
# separate transfer runs while FFmpeg is hidden.
assert_retained_mock_transfer() {
    (($# == 4)) || test_error 'Expected phase log, workspace, protocol and diagnostics.'
    local log=$1 workspace=$2 protocol=$3 diagnostics=$4
    local expected=$'filesystem:0xfe534d42\nplan:private' paths=${workspace}
    local line reports=0

    case ${protocol} in
        http)
            expected+=$'\naria2:private'
            paths+=$'\n'"${workspace}"
            ;;
        m3u8_native)
            expected+=$'\nisolated:private'
            paths+=$'\n'"${workspace}"
            ;;
        *) test_error 'Unexpected retained transfer protocol.' ;;
    esac
    assert_mock_receipt "${log}" "${expected}"$'\nnative:private' \
        'retained workspace reached the expected private transfer phases'
    assert_mock_receipt "${log}.workspaces" "${paths}"$'\n'"${workspace}" \
        'every transfer phase used the retained workspace'
    while IFS= read -r line; do
        case ${line} in
            'Local media workspace: '*)
                builtin test "${line}" = "Local media workspace: ${workspace}" \
                    || fail 'Engine reported another recovery workspace.'
                ((reports += 1))
                ;;
            *) ;;
        esac
    done <<<"${diagnostics}"
    assert_equals 1 "${reports}" 'engine reports its retained workspace once'
}

# The first pass transfers every component while yt-dlp finds no FFmpeg. Only
# the media pass can use it, and that pass owns the result record.
assert_isolated_mock_transfer() {
    local media_arguments=$1
    local scenario=$2 option index=0 location=''
    local -a isolated_arguments=()

    assert_mock_receipt "${MOCK_POST_CALL_LOG}" $'isolated\ncall' "${scenario} transfer passes"
    read_arguments "${MOCK_ARG_LOG}.isolated" isolated_arguments
    assert_no_http_url_in_argv "${isolated_arguments[@]}"
    assert_ytdlp_option_value isolated_arguments '--fixup' 'never' "${scenario} isolated repair policy"
    for ((index = 0; index < ${#isolated_arguments[@]}; index++)); do
        [[ ${isolated_arguments[index]} != --ffmpeg-location ]] || location=${isolated_arguments[index + 1]}
    done
    [[ ${location##*/} == .yt-dlp-aria2.???????? ]] \
        || fail "${scenario} did not hide FFmpeg behind its private directory."
    for option in --embed-metadata --remux-video --extract-audio --print-to-file; do
        assert_array_not_contains isolated_arguments "${option}" "${scenario} isolated transfer processing"
    done
    assert_array_not_contains "${media_arguments}" '--ffmpeg-location' "${scenario} media pass tools"
    assert_ytdlp_option_value "${media_arguments}" '--fixup' 'force' "${scenario} media pass repair policy"
    assert_array_contains "${media_arguments}" '--embed-metadata' "${scenario} media pass metadata"
    assert_array_contains "${media_arguments}" '--print-to-file' "${scenario} media pass result record"

    local -n media_argv=${media_arguments}
    printf '%s\0' "${isolated_arguments[@]}" "${media_argv[@]}" \
        | python3 -IB "${BASH_SOURCE[0]%/*}/mock-ytdlp-options.py" \
            --isolated-reporting "${#isolated_arguments[@]}" "${#media_argv[@]}" || exit "$?"
}

test_mock_engine_network_failures() {
    local scenario output result phases variable expected protocol workspace cache
    local failure_value repaired_media
    local -a profile=()
    local -a remux_temps=()

    for scenario in plan aria2 native remux source-swap remux-swap; do
        output="${TEST_ROOT}/network-failure-${scenario}"
        result="${TEST_ROOT}/network-failure-${scenario}.result"
        phases="${TEST_ROOT}/network-failure-${scenario}.phases"
        mkdir -m 0700 -- "${output}"
        expected=23
        protocol=http
        profile=()
        case ${scenario} in
            plan) variable=MOCK_PLAN_EXIT_STATUS ;;
            aria2)
                variable=MOCK_ARIA2_EXIT_STATUS
                expected=29
                ;;
            native)
                variable=MOCK_YTDLP_EXIT_STATUS
                protocol=m3u8_native
                ;;
            remux)
                variable=MOCK_FFMPEG_EXIT_STATUS
                expected=9
                protocol=m3u8_native
                profile=(--youtube-hls-firefox)
                ;;
            source-swap)
                variable=MOCK_NETWORK_REPLACE_AT_PROBE
                expected=73
                ;;
            remux-swap)
                variable=MOCK_REPLACE_HLS_REMUX_AFTER_WRITE
                expected=13
                protocol=m3u8_native
                profile=(--youtube-hls-firefox)
                ;;
            *) fail "Unknown network failure scenario: ${scenario}" ;;
        esac
        failure_value=${expected}
        if [[ ${scenario} == remux-swap ]]; then
            failure_value=1
        fi
        cache="${phases}"'.cache % $'
        mkdir -m 0700 -- "${cache}"
        prepare_argument_log "network-failure-${scenario}"
        assert_status "${expected}" "network ${scenario} preserves failure status" \
            run_mock_engine_with_private_umask env XDG_CACHE_HOME="${cache}" MOCK_NETWORK_PERMISSIONS=1 \
            MOCK_NETWORK_CHECK="${MOCK_BIN}/network-check.py" \
            MOCK_NETWORK_PHASE_LOG="${phases}" \
            MOCK_NETWORK_DESTINATION="${output}" MOCK_OUTPUT_DIR="${output}" \
            MOCK_PLAN_PROTOCOL="${protocol}" "${variable}=${failure_value}" \
            MOCK_NETWORK_MUTATION_MARKER="${phases}.mutation" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${output}" --mode video --result-file "${result}" \
            "${profile[@]}" -- 'https://www.youtube.com/watch?v=network-failure'
        assert_mock_result_absent "${result}" \
            "Network ${scenario} published a failed result."
        assert_directory_empty "${output}" \
            "network ${scenario} leaves destination untouched on failure"
        assert_mock_network_records "${scenario}" "${phases}"
        if [[ ${scenario} == remux || ${scenario} == source-swap || ${scenario} == remux-swap ]]; then
            read_retained_mock_workspace workspace "${cache}" .media-work
            assert_retained_mock_transfer "${phases}" "${workspace}" "${protocol}" "${ASSERT_OUTPUT}"
            if [[ ${scenario} == remux || ${scenario} == remux-swap ]]; then
                repaired_media="${workspace}/Mock media [abc123].mp4"
                [[ -n ${workspace} && ! -L ${repaired_media} && -f ${repaired_media} && -s ${repaired_media} ]] \
                    || fail 'A network remux failure lost the valid repaired HLS source.'
                assert_path_mode "${repaired_media}" 600 "${scenario} HLS recovery source stays private"
                if [[ ${scenario} == remux-swap ]]; then
                    shopt -s nullglob
                    remux_temps=("${workspace}"/.yt-dlp-remux.*.mkv)
                    shopt -u nullglob
                    assert_equals 1 "${#remux_temps[@]}" \
                        'network remux cleanup preserves the replaced temporary'
                    assert_file_has_line "${remux_temps[0]}" \
                        'foreign HLS remux replacement' \
                        'network parent cleanup preserves the foreign remux inode'
                fi
            else
                assert_text_contains "${ASSERT_OUTPUT}" \
                    'the validated local media changed before publication' \
                    'source replacement during FFprobe cannot become validated'
                assert_file_has_line "${workspace}/Mock media [abc123].webm" \
                    'foreign media substituted during FFprobe' \
                    'foreign replaced source is preserved after rejected publication'
            fi
        fi
        assert_text_not_contains "${ASSERT_OUTPUT}" 'NETWORK_FIXTURE_' \
            "network ${scenario} diagnostics contain no secrets"
    done

    # Exercise retention at the actual native-transfer, validation and cleanup
    # boundaries. Media tools are controlled; workspace cleanup is the real
    # inode-bound helper, so assertions observe files rather than warning text.
    python3 -I -B - "${PROJECT_DIR}/src" "${TEST_ROOT}" <<'PY_ARTE_RECOVERY'
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import time

project = Path(sys.argv[1])
source = (project / 'download-video.sh').read_text().rsplit('\nmain "$@"', 1)[0]
source = source.replace('wait_for_download_exit() {', 'fixture_wait_for_download_exit() {', 1)
source = source.replace('run_supervised_command() {', 'fixture_run_supervised_command() {', 1)
root = Path(sys.argv[2]) / 'arte-completed-media-recovery'
root.mkdir(mode=0o700)
program = r'''
fixture_root=$1
fixture_case=$2
# The source-only engine skips the normal signal library initialization.
source "$3/private-process-signals.sh" || exit 66
PRIVATE_ARIA2_HELPER=$3/private-aria2-plan.py
ARTE_TRACKS_HELPER=fixture-tracks
ARTE_MEDIA_HELPER=fixture-media
PROCESS_SUPERVISOR=fixture-supervisor
ARTE_ENABLED=true
MODE=video
MACHINE_PROGRESS=false
if [[ ${fixture_case} == remux-ffmpeg* ]]; then MACHINE_PROGRESS=true; fi
YOUTUBE_HLS_FIREFOX=false
REUSE_CURRENT_SESSION=false
PRIVATE_TRANSPORT=native
YTDLP_BIN=fixture-ytdlp
YT_DLP_OPTIONS=()
MEDIA_WORKSPACE=${fixture_root}/media
OUTPUT_DIR=${MEDIA_WORKSPACE}
FINAL_OUTPUT_DIR=${fixture_root}/destination
PRIVATE_ARIA2_METADATA=${fixture_root}/metadata
PRIVATE_ARIA2_PLAN=${PRIVATE_ARIA2_METADATA}/plan.json
ARTE_EXPECTATION=${PRIVATE_ARIA2_METADATA}/expected.json
ARTE_SUBTITLE_REFERENCE=${PRIVATE_ARIA2_METADATA}/reference.json
YTDLP_BATCH_FILE_TMP=${PRIVATE_ARIA2_METADATA}/request
get_path_identity YTDLP_BATCH_PARENT_IDENTITY "${YTDLP_BATCH_FILE_TMP%/*}" directory
get_path_identity YTDLP_BATCH_FILE_IDENTITY "${YTDLP_BATCH_FILE_TMP}" regular-file
PATH_RECORD_FD_PATH=${fixture_root}/path-record
OUTPUT_LOCK_ROOT=${PRIVATE_ARIA2_METADATA}
get_path_identity MEDIA_WORKSPACE_IDENTITY "${MEDIA_WORKSPACE}" directory
get_path_identity PRIVATE_ARIA2_METADATA_IDENTITY "${PRIVATE_ARIA2_METADATA}" directory
get_path_identity PRIVATE_ARIA2_PLAN_IDENTITY "${PRIVATE_ARIA2_PLAN}" regular-file
get_path_identity FINAL_OUTPUT_IDENTITY "${FINAL_OUTPUT_DIR}" directory
python3() {
    if [[ $1 == -I && ${2-} == -S ]]; then
        command python3 "$@"
        return
    fi
    [[ $# -ge 3 && $1 == -I && $2 == -B ]] || exit 98
    if [[ $3 == fixture-tracks ]]; then
        return 0
    elif [[ $3 == fixture-media ]]; then
        if [[ $4 == cleanup-components && ${fixture_case} == cleanup-refused ]]; then
            return 65
        elif [[ $4 == remux-arguments ]]; then
            [[ $# == 10 && $5 == --expected && $6 == "$ARTE_EXPECTATION" &&
                $7 == --plan && $8 == "$PRIVATE_ARIA2_PLAN" &&
                $9 == --reference && ${10} == "$ARTE_SUBTITLE_REFERENCE" ]] || exit 92
            case ${fixture_case} in
                remux-partial) printf '%s\0%s\0%s' argc=2 -c copy ;;
                remux-prefix) printf '%s\0' argc=2 -c ;;
                remux-empty) printf '%s\0' argc=3 -c '' copy ;;
                *) printf '%s\0' argc=2 -c copy ;;
            esac
            printf 'remux reply %s\n' "${fixture_case}" >&2
        fi
        return 0
    elif [[ $3 == "${PRIVATE_ARIA2_HELPER}" && $4 == check-native-final ]]; then
        printf '%s\n' "${MEDIA_WORKSPACE}/Ring.mkv"
    else
        command python3 "$@"
    fi
}
run_supervised_ytdlp() {
    if [[ ${fixture_case} == reaped-signal ]]; then
        fixture_run_supervised_command bash -c 'exit 0'
        return
    elif [[ ${fixture_case} == stale-planning-status ]]; then
        [[ -z ${DOWNLOAD_WAITED_STATUS} ]] || exit 94
        kill -TERM "${BASHPID}"
        exit 93
    fi
    DOWNLOAD_STATUS=0
    if [[ ${fixture_case} == partial-cancel ]]; then
        DOWNLOAD_STATUS=130
        SHUTDOWN_REQUESTED=true
        REQUESTED_EXIT_STATUS=130
    fi
}
wait_for_download_exit() {
    local status=0
    fixture_wait_for_download_exit "$@" || status=$?
    if ((status == 0)) && [[ ${fixture_case} == reaped-signal &&
        ${DOWNLOAD_WAITED_STATUS} == 0 && -z ${DOWNLOAD_WORKER_PID} && -z ${DOWNLOAD_WORKER_PGID} ]]; then
        # The parent delivers TERM after the real native child was reaped,
        # while the caller still has not armed its pending-validation flag.
        [[ ${ARTE_MEDIA_VALIDATION_PENDING} == false && ${ARTE_AV_TRANSFER_ACTIVE} == true ]] || exit 92
        printf 'reaped\n' >"${fixture_root}/reaped.tmp" || exit 93
        mv -T -- "${fixture_root}/reaped.tmp" "${fixture_root}/reaped" || exit 93
        while :; do sleep 0.01; done
    fi
    return "${status}"
}
run_supervised_command() {
    DOWNLOAD_STATUS=0
    case " $* " in
        *' probe-components '*)
            [[ ${ARTE_MEDIA_VALIDATION_PENDING} == true ]] || exit 98
            if [[ ${fixture_case} == components ]]; then DOWNLOAD_STATUS=65; fi
            if [[ ${fixture_case} == components-cancel ]]; then
                DOWNLOAD_STATUS=130
                SHUTDOWN_REQUESTED=true
                REQUESTED_EXIT_STATUS=130
            fi
            ;;
        *' probe '*)
            [[ ${#MEDIA_RETAINED_PATHS[@]} == 1 ]] || exit 97
            if [[ ${fixture_case} == source ]]; then DOWNLOAD_STATUS=65; fi
            if [[ ${fixture_case} == source-cancel ]]; then
                DOWNLOAD_STATUS=143
                SHUTDOWN_REQUESTED=true
                REQUESTED_EXIT_STATUS=143
            fi
            ;;
        *' ffprobe '*)
            [[ ${fixture_case} == remux-ffmpeg* && $# == 17 && $1 == python3 &&
                $2 == -I && $3 == -B && $4 == fixture-supervisor &&
                $5 == --timeout && $6 == 15 && $7 == --grace && $8 == 2 && $9 == -- &&
                ${10} == ffprobe && ${11} == -v && ${12} == error &&
                ${13} == -show_entries && ${14} == format=duration && ${15} == -of &&
                ${16} == default=noprint_wrappers=1:nokey=1 && ${17} == "${MEDIA_WORKSPACE}/Ring.mkv" ]] || exit 91
            printf '4.000000\n'
            ;;
        *' ffmpeg '*)
            [[ ${fixture_case} == remux-ffmpeg* && $# == 16 && $1 == ffmpeg &&
                ${11} == -i && ${12} == "${MEDIA_WORKSPACE}/Ring.mkv" &&
                ${13} == -c && ${14} == copy && ${15} == -y &&
                -n ${HLS_REMUX_TMP} && ${16} == "${HLS_REMUX_TMP}" && -f ${16} ]] || exit 90
            printf 'injected remux failure\n' >&2
            case ${fixture_case} in
                remux-ffmpeg) DOWNLOAD_STATUS=9 ;;
                remux-ffmpeg-130) DOWNLOAD_STATUS=130 ;;
                remux-ffmpeg-cancel)
                    SHUTDOWN_REQUESTED=true
                    REQUESTED_EXIT_STATUS=130
                    DOWNLOAD_STATUS=130
                    ;;
                *) exit 89 ;;
            esac
            ;;
        *) exit 96 ;;
    esac
}
normalize_successful_path_record() { :; }
if [[ ${fixture_case} == success || ${fixture_case} == cleanup-refused ]]; then
    # Publication primitives are qualified independently; this isolates the
    # completed-success transition which releases retained staging.
    remux_hls_result() { :; }
    validate_and_publish_result() {
        [[ ${ARTE_MEDIA_VALIDATION_PENDING} == true ]] || exit 95
        cp -- "${MEDIA_WORKSPACE}/Ring.mkv" "${FINAL_OUTPUT_DIR}/Ring.tracks.mkv"
    }
fi
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
trap 'request_shutdown INT 130' INT
if [[ ${fixture_case} == stale-planning-status ]]; then
    DOWNLOAD_WAITED_STATUS=0
fi
execute_selected_transport
finalize_download
'''

def snapshot(directory):
    result = {}
    for path in sorted(directory.iterdir()):
        info = path.lstat()
        data = os.readlink(path) if path.is_symlink() else hashlib.sha256(path.read_bytes()).hexdigest()
        result[path.name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, data)
    return result

cases = {'components': 65, 'source': 65, 'components-cancel': 130, 'source-cancel': 143,
         'collision': 13, 'symlink': 13, 'remux-partial': 65, 'remux-empty': 65, 'remux-prefix': 65,
         'reaped-signal': 143, 'stale-planning-status': 143, 'remux-ffmpeg': 9,
         'remux-ffmpeg-130': 130, 'remux-ffmpeg-cancel': 130,
         'partial-cancel': 130, 'success': 0, 'cleanup-refused': 0}
for name, status in cases.items():
    case = root / name
    case.mkdir(mode=0o700)
    media, metadata, destination = (case / item for item in ('media', 'metadata', 'destination'))
    for directory in (media, metadata, destination):
        directory.mkdir(mode=0o700)
    for filename in ('Ring.mkv', 'Ring.fvideo.mp4', 'Ring.fjaponais_日.m4a'):
        (media / filename).write_bytes(('complete source ' + filename).encode())
    for filename in ('plan.json', 'request', 'expected.json', 'reference.json'):
        (metadata / filename).write_bytes(b'PRIVATE_RECOVERY_SENTINEL')
    (case / 'path-record').write_text(str(media / 'Ring.mkv') + '\n')
    external = case / 'external'
    external.write_bytes(b'foreign target remains unchanged')
    if name in ('collision', 'remux-partial', 'remux-empty', 'remux-prefix'):
        (media / 'Ring.tracks.mkv').write_bytes(b'foreign collision remains unchanged')
    elif name == 'symlink':
        (media / 'Ring.mkv').unlink()
        (media / 'Ring.mkv').symlink_to(external)
    before = snapshot(media)
    command = ['bash', '-s', '--', str(case), name, str(project)]
    if name == 'reaped-signal':
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        try:
            if process.stdin is None:
                raise RuntimeError("native signal barrier needs a private input pipe")
            process.stdin.write(source + program)
            process.stdin.close()
            process.stdin = None
            deadline = time.monotonic() + 5
            while not (case / 'reaped').exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            marker = case / 'reaped'
            if not marker.exists():
                outcome = process.poll()
                reason = 'timed out' if outcome is None else f'exited with status {outcome}'
                raise AssertionError(f'native child {reason} before the post-reap signal barrier')
            assert marker.read_bytes() == b'reaped\n', 'malformed native post-reap signal barrier'
            process.terminate()
            stdout, stderr = process.communicate(timeout=10)
            result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)
    else:
        result = subprocess.run(command, input=source + program, text=True, capture_output=True, timeout=10)
    assert result.returncode == status, (name, result.returncode, result.stderr)
    if name in ('components', 'components-cancel'):
        message = 'Error: Source component timing could not be verified; refusing publication.'
        assert result.stderr.splitlines().count(message) == int(name == 'components'), name
    if name in ('collision', 'remux-partial', 'remux-empty', 'remux-prefix'):
        assert result.stderr.splitlines().count('remux reply ' + name) == 1, name
        assert result.stderr.splitlines().count('Error: invalid remux arguments.') == int(name != 'collision'), name
    if name.startswith('remux-ffmpeg'):
        assert result.stderr.splitlines().count('injected remux failure') == 1, name
        assert result.stdout.splitlines() == ['YTDLP_POSTPROCESS|started|FFmpegVideoRemuxer',
                                             'FFMPEG_PROGRESS_DURATION|4000000',
                                             'YTDLP_POSTPROCESS|error|FFmpegVideoRemuxer'], name
        cancelled = name == 'remux-ffmpeg-cancel'
        lines = result.stderr.splitlines()
        failure = f'Error: unable to remux the intermediate file into MKV (status {status}).'
        assert lines.count(failure) == int(not cancelled), name
        assert lines.count('Remux interrupted (exit status 130).') == int(cancelled), name
        assert lines.count(f'Last known remux source path (verify before use): {media}/Ring.mkv') == 1, name
    if name == 'symlink':
        assert 'Error: the remux source is missing or unsafe.' in result.stderr, name
    assert not any(' HLS ' in line.split(': /', 1)[0] for line in result.stderr.splitlines()), name
    assert not metadata.exists(), (name, 'private extraction metadata survived cleanup', result.stderr)
    assert external.read_bytes() == b'foreign target remains unchanged', name
    assert 'PRIVATE_RECOVERY_SENTINEL' not in result.stdout + result.stderr, name
    if name in ('partial-cancel', 'stale-planning-status', 'success'):
        assert not media.exists(), (name, 'completed cleanup retained a disposable workspace', result.stderr)
    else:
        assert snapshot(media) == before, (name, 'validation cleanup changed completed or foreign media', result.stderr)
    if name in ('success', 'cleanup-refused'):
        assert (destination / 'Ring.tracks.mkv').read_bytes() == b'complete source Ring.mkv', name
        assert 'Download completed successfully.' in result.stdout, name
        assert 'preserving local media for inspection' not in result.stderr, name
        assert 'Check the destination for a completed download.' not in result.stderr, name
        warning = 'Warning: the validated MKV was published. Source component cleanup could not be confirmed.'
        assert result.stderr.splitlines().count(warning) == int(name == 'cleanup-refused'), name
    else:
        assert not list(destination.iterdir()), (name, 'refused media was published')
        assert all('Download completed successfully.' not in stream for stream in (result.stdout, result.stderr)), name
        if name not in ('partial-cancel', 'stale-planning-status'):
            assert 'preserving local media for inspection' in result.stderr, name
            assert 'Check the destination for a completed download.' in result.stderr, name
            assert 'will not be resumed or published automatically' in result.stderr, name
        else:
            assert 'preserving local media for inspection' not in result.stderr, name
print('ARTE completed-media retention, private metadata cleanup, partial cancellation, collisions and successful cleanup passed.')
PY_ARTE_RECOVERY
}

test_mock_engine_network_publication_failures() {
    local scenario output result phases expected workspace existing_identity current_identity

    for scenario in write-enospc rename-uncertain rename-term receipt-nul receipt-nul-end receipt-extra receipt-other; do
        output="${TEST_ROOT}/publication é % ${scenario}"
        result="${TEST_ROOT}/publication-${scenario}.result"
        phases="${TEST_ROOT}/publication-${scenario}.phases"
        mkdir -m 0700 -- "${output}"
        printf '%s\n' 'preexisting media' >"${output}/Existing media file.webm"
        existing_identity=$(stat -c '%d:%i:%s:%y:%z' -- "${output}/Existing media file.webm")
        expected=70
        [[ ${scenario} != rename-term ]] || expected=143
        [[ ${scenario} != receipt-* ]] || expected=73
        mkdir -m 0700 -- "${phases}.cache"
        prepare_argument_log "publication-${scenario}"
        assert_status "${expected}" "publication ${scenario} cannot report success" \
            run_mock_engine_with_private_umask env XDG_CACHE_HOME="${phases}.cache" MOCK_NETWORK_PERMISSIONS=1 \
            MOCK_NETWORK_CHECK="${MOCK_BIN}/network-check.py" \
            MOCK_NETWORK_PHASE_LOG="${phases}" \
            MOCK_NETWORK_DESTINATION="${output}" MOCK_OUTPUT_DIR="${output}" \
            MOCK_NETWORK_PUBLICATION_FAULT="${scenario}" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${output}" --mode video --result-file "${result}" \
            -- 'https://example.com/watch?v=publication-fixture'
        assert_mock_result_absent "${result}" \
            'Unconfirmed publication created a success record.'
        assert_file_has_line "${phases}.fault" "${scenario}" \
            'publication reached the injected failure boundary'
        if [[ ${scenario} == receipt-* ]]; then
            assert_text_contains "${ASSERT_OUTPUT}" 'unable to record the published media destination.' \
                'publication rejected the malformed receipt'
        fi
        assert_text_not_contains "${ASSERT_OUTPUT}" 'NETWORK_FIXTURE_' \
            'publication errors never expose exception payloads'
        current_identity=$(stat -c '%d:%i:%s:%y:%z' -- "${output}/Existing media file.webm")
        assert_equals "${existing_identity}" "${current_identity}" \
            'publication failure preserves preexisting inode and timestamps'
        # This independent snapshot checks actual recovery data, not a diagnostic
        # or the helper's identity predicate. No remote final is rolled back.
        read_retained_mock_workspace workspace "${phases}.cache" .media-work
        assert_retained_mock_transfer "${phases}" "${workspace}" http "${ASSERT_OUTPUT}"
        python3 -I -B - "${phases}.source" "${output}" "${scenario}" "${workspace}" <<'PY_PUBLICATION_RECOVERY'
import hashlib
import json
from pathlib import Path
import sys

record = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
source = Path(record["path"])
if source.parent != Path(sys.argv[4]) or source.is_symlink() or not source.is_file():
    raise SystemExit("publication source outside the retained fixture")
metadata = source.stat()
if metadata.st_mode & 0o7777 != 0o600:
    raise SystemExit("local recovery source lost private permissions")
assert (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns) == (
    record["device"], record["inode"], record["size"], record["mtime"]
), "validated local source identity changed"
assert hashlib.sha256(source.read_bytes()).hexdigest() == record["digest"], "local source changed"
output = Path(sys.argv[2])
assert (output / "Existing media file.webm").read_bytes() == b"preexisting media\n", "existing media changed"
expected = {"Existing media file.webm"}
if sys.argv[3] != "write-enospc":
    expected.add(source.name)
    assert hashlib.sha256((output / source.name).read_bytes()).hexdigest() == record["digest"], "server result changed"
assert {entry.name for entry in output.iterdir()} == expected, "unexpected remote residue"
assert {entry.name for entry in source.parent.iterdir()} == {source.name}, "unexpected private residue"
PY_PUBLICATION_RECOVERY
        assert_no_test_processes "publication ${scenario} left descendants"
    done
}

test_mock_engine_network_signals() {
    local scenario output result phases marker termination protocol
    local dialog_receipt
    local state_home log_dir
    local -a invocation=()
    local -a retained_logs=() result_targets=()

    for scenario in HUP INT TERM gui-direct gui-hls; do
        output="${TEST_ROOT}/network-cancel-${scenario}"
        result="${TEST_ROOT}/network-cancel-${scenario}.result"
        phases="${TEST_ROOT}/network-cancel-${scenario}.phases"
        marker="${TEST_ROOT}/network-cancel-${scenario}.started"
        termination="${TEST_ROOT}/network-cancel-${scenario}.terminated"
        mkdir -m 0700 -- "${output}"
        protocol=http
        case ${scenario} in
            INT | gui-hls) protocol=m3u8_native ;;
            TERM) protocol=http_dash_segments ;;
            *) ;;
        esac
        invocation=(
            env MOCK_NETWORK_PERMISSIONS=1
            MOCK_NETWORK_CHECK="${MOCK_BIN}/network-check.py"
            MOCK_NETWORK_CANCEL=1 MOCK_NETWORK_FS_MAGIC=0xfe534d42 MOCK_NETWORK_PHASE_LOG="${phases}"
            MOCK_NETWORK_DESTINATION="${output}" MOCK_OUTPUT_DIR="${output}"
            MOCK_PLAN_PROTOCOL="${protocol}" MOCK_LONG_DOWNLOAD=1
            MOCK_STARTED_MARKER="${marker}"
            MOCK_TERMINATION_MARKER="${termination}"
        )
        prepare_argument_log "network-cancel-${scenario}"
        if [[ ${scenario} == gui-* ]]; then
            # Cancellation retains a sanitized diagnostic. Keep each fixture's
            # state separate from the later successful GUI scenarios.
            state_home="${TEST_ROOT}/network-cancel-${scenario}.state"
            log_dir="${state_home}/yt-dlp-aria2-downloader"
            dialog_receipt="${TEST_ROOT}/network-cancel-${scenario}.status"
            : >"${dialog_receipt}"
            assert_status 130 "network ${scenario} cancellation" \
                "${invocation[@]}" XDG_STATE_HOME="${state_home}" MOCK_CANCEL=1 \
                MOCK_CANCEL_DIALOG_RECEIPT="${dialog_receipt}" \
                MOCK_CANCEL_RESULT_LOG="${result}" \
                MOCK_USE_DEFAULT_PROFILE=1 \
                MOCK_ZENITY_WAIT_FOR_WORKER_START=1 "${GUI_UNDER_TEST}"
            assert_mock_receipt "${dialog_receipt}" 1 "network ${scenario} cancel dialog"
            assert_mock_receipt "${result}.check" checked "network ${scenario} result before cleanup"
            read_arguments "${result}" result_targets
            assert_equals 1 "${#result_targets[@]}" "network ${scenario} engine result target"
            [[ ! -e ${result_targets[0]%/*} && ! -L ${result_targets[0]%/*} ]] \
                || fail "Network ${scenario} retained its GUI session."
            shopt -s nullglob
            retained_logs=("${log_dir}"/download-*.log)
            shopt -u nullglob
            assert_equals 1 "${#retained_logs[@]}" \
                "network ${scenario} retains one cancellation diagnostic"
            assert_path_mode "${retained_logs[0]}" 600 \
                "network ${scenario} cancellation diagnostic mode"
            assert_file_not_contains "${retained_logs[0]}" 'NETWORK_FIXTURE_' \
                "network ${scenario} cancellation diagnostic contains no secrets"
            assert_retained_log_identity_footer "${retained_logs[0]}" \
                "network ${scenario} cancellation diagnostic"
            assert_no_retained_log_staging "${log_dir}" \
                "network ${scenario} cancellation diagnostic"
        else
            assert_status 0 "network ${scenario} signal supervision" \
                "${invocation[@]}" python3 "${MOCK_BIN}/network-signal.py" \
                "${scenario}" "${PROJECT_DIR}/src/download-video.sh" \
                "${output}" "${result}" "${TEST_ROOT}/network-cancel-${scenario}.log"
            [[ ! -e ${result} && ! -L ${result} ]] || fail "Network ${scenario} cancellation published a result."
        fi
        assert_directory_empty "${output}" \
            "network ${scenario} leaves no remote partial media"
        assert_file_not_contains "${phases}" 'leaked' \
            "network ${scenario} private metadata during cancellation"
        # A stopped process alone cannot prove signal delivery or the phases
        # reached by the original transfer and the competing CLI plan.
        assert_mock_network_records "${scenario}" "${phases}" "${termination}"
        assert_no_test_processes "network ${scenario} left descendants"
    done
}

# The mocks have exited. Bind complete path records to the phases actually
# expected, including failures before any observer can publish a path.
assert_mock_network_records() {
    (($# == 2 || $# == 3)) || test_error 'Expected a network scenario, log and optional signal receipt.'
    local scenario=$1 observation_status=0
    python3 -IB - "$@" <<'PY_NETWORK_RECORDS' || observation_status=$?
"""Check the closed network logs after the worker and any competitor exit."""

import os
import re
import stat
import sys
from pathlib import Path


def receipt(path: str) -> bytes:
    """Only complete reads of regular non-link evidence are admissible."""
    source = Path(path)
    if not stat.S_ISREG(source.lstat().st_mode):
        raise SystemExit(2)
    return source.read_bytes()


def paths(path: str, count: int) -> list[bytes]:
    """The fixture writes one absolute name per LF-terminated record."""
    *entries, tail = receipt(path).split(b"\n")
    if tail or len(entries) != count:
        raise SystemExit(4)
    for entry in entries:
        if not entry.startswith(b"/") or b"\0" in entry or b".." in entry.split(b"/"):
            raise SystemExit(4)
    return entries


def require_removed(path: bytes, *, status: int = 5) -> None:
    """Only ENOENT proves absence. A dangling symlink is still an entry."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return
    raise SystemExit(status)


def verify_cleanup(phases: str, gui: bool, direct: bool) -> None:
    """Check one workspace per engine and report any surviving entry."""
    work = paths(phases + ".workspaces", 2 if gui else 3)
    metadata = paths(phases + ".paths", 4 if gui else 6)
    first, last = os.path.dirname(metadata[0]), os.path.dirname(metadata[-1])
    if work[0] != work[1] or (not gui and (work[0] == work[2] or first == last)):
        raise SystemExit(4)
    expected = [first + b"/cookies.txt", first + b"/plan.json", first + b"/cookies.txt"]
    expected.append(first + (b"/aria2.input" if direct else b"/transfer-plan.json"))
    if not gui:
        expected.extend([last + b"/cookies.txt", last + b"/plan.json"])
    if metadata != expected:
        raise SystemExit(4)
    for workspace in work:
        if not re.fullmatch(
            rb"\.media-work\.[A-Za-z0-9]{8}", os.path.basename(workspace)
        ):
            raise SystemExit(4)
    for parent in (first, last):
        if not re.fullmatch(
            rb"\.yt-dlp-aria2\.[A-Za-z0-9]{8}", os.path.basename(parent)
        ):
            raise SystemExit(4)
    for entry in dict.fromkeys((*work, *metadata, first, last)):
        require_removed(entry)


def verify(scenario: str, phases: str, termination: str) -> None:
    """Bind the simulated filesystem, plan, replay and signal to each case."""
    protocol, signum = {
        "HUP": (b"http", b"HUP"),
        "INT": (b"m3u8_native", b"INT"),
        "TERM": (b"http_dash_segments", b"TERM"),
        "gui-direct": (b"http", b"TERM"),
        "gui-hls": (b"m3u8_native", b"TERM"),
    }[scenario]
    gui = scenario.startswith("gui-")
    direct = protocol == b"http"
    plan = b"filesystem:0xfe534d42\nplan:" + protocol + b":private\n"
    phase = b"isolated:" if protocol == b"m3u8_native" else b"native:"
    transfer = b"aria2:private\n" if direct else phase + protocol + b":private\n"
    if receipt(phases) != plan + transfer + (b"" if gui else plan):
        raise SystemExit(3)
    if receipt(termination) != signum:
        raise SystemExit(6)
    verify_cleanup(phases, gui, direct)


def verify_transfer(scenario: str, phases: str) -> None:
    """Check cleanup without treating retained recovery media as a leak."""
    if scenario == "plan":
        # The planning mock fails before calling network-check.py.
        for suffix in (".paths", ".workspaces"):
            require_removed(os.fsencode(phases + suffix), status=4)
        return
    direct = scenario in ("direct-video", "direct-audio", "source-swap")
    completed = scenario in ("direct-video", "direct-audio", "native-hls", "native-dash", "youtube-hls")
    if not completed and scenario not in ("aria2", "native", "remux", "source-swap", "remux-swap"):
        raise SystemExit(2)
    names = [b"cookies.txt", b"plan.json"]
    if direct:
        names.extend((b"cookies.txt", b"aria2.input"))
    isolated = scenario in ("native-hls", "youtube-hls", "remux", "remux-swap")
    if isolated:
        names.extend((b"cookies.txt", b"transfer-plan.json"))
    if scenario != "aria2":
        # The aria2 failure is injected before its observer and native replay.
        names.extend((b"cookies.txt", b"transfer-plan.json"))
    records = paths(phases + ".paths", len(names))
    parent = os.path.dirname(records[0])
    if not re.fullmatch(rb"\.yt-dlp-aria2\.[A-Za-z0-9]{8}", os.path.basename(parent)):
        raise SystemExit(4)
    if records != [parent + b"/" + name for name in names]:
        raise SystemExit(4)
    for entry in dict.fromkeys(records):
        require_removed(entry)
    require_removed(parent)
    # Later failures have separate assertions for retained recovery media.
    if completed or scenario in ("aria2", "native"):
        count = 1 if scenario == "aria2" else 3 if direct or isolated else 2
        work = paths(phases + ".workspaces", count)
        if len(set(work)) != 1 or not re.fullmatch(
            rb"\.media-work\.[A-Za-z0-9]{8}", os.path.basename(work[0])
        ):
            raise SystemExit(4)
        require_removed(work[0])


try:
    if len(sys.argv) == 3:
        verify_transfer(sys.argv[1], sys.argv[2])
    elif sys.argv[1] in ("HUP", "INT", "TERM", "gui-direct", "gui-hls"):
        verify(sys.argv[1], sys.argv[2], sys.argv[3])
    else:
        raise SystemExit(2)
except OSError:
    raise SystemExit(2) from None
PY_NETWORK_RECORDS
    case ${observation_status} in
        0) ;;
        3) fail "Network ${scenario} cancellation phase sequence differs." ;;
        4) fail "Network ${scenario} path records differ." ;;
        5) fail "Network ${scenario} retained private metadata or workspace." ;;
        6) fail "Network ${scenario} worker received the wrong signal." ;;
        *) test_error "Network ${scenario} evidence unavailable (status ${observation_status})." ;;
    esac
}

mock_engine_internal_record_cleanup() {
    prepare_argument_log 'internal-record-replacement-after-download'
    assert_mock_record_exchange path 0 'CLI without result-file preserves an exchanged internal path record' \
        -- 'https://example.com/watch?v=internal-record-replacement'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

test_mock_engine_network_cleanup_boundaries() {
    local source_copy="${TEST_ROOT}/cleanup-boundaries-source.sh"
    local harness="${TEST_ROOT}/cleanup-boundaries-harness.sh"
    local case_name workspace_record workspace_path

    mock_engine_internal_record_cleanup

    sed '$d' "${PROJECT_DIR}/src/download-video.sh" >"${source_copy}"
    cat >"${harness}" <<'EOF_NETWORK_CLEANUP_BOUNDARIES'
#!/usr/bin/env bash
set -euo pipefail
# shellcheck disable=SC1090 # The test supplies the current engine without main.
source "${1}"
readonly PRIVATE_ARIA2_HELPER=${2}
case_name=$3
workspace_record=$4
media_root=$(python3 "${PRIVATE_ARIA2_HELPER}" private-root --disk)
MEDIA_WORKSPACE=$(mktemp -d --tmpdir="${media_root}" '.fixture-media.XXXXXXXX')
OUTPUT_DIR=${MEDIA_WORKSPACE}
get_path_identity MEDIA_WORKSPACE_IDENTITY "${MEDIA_WORKSPACE}" directory
exec {MEDIA_WORKSPACE_FD}<"${MEDIA_WORKSPACE}"
printf '%s\n' "${MEDIA_WORKSPACE}" >"${workspace_record}"
case ${case_name} in
    staging-mode | marker-mode)
        PRIVATE_ARIA2_STAGING="${MEDIA_WORKSPACE}/.yt-dlp-aria2.ModeTest"
        mkdir -m 700 -- "${PRIVATE_ARIA2_STAGING}"
        exec {PRIVATE_ARIA2_STAGING_FD}<"${PRIVATE_ARIA2_STAGING}"
        get_path_identity PRIVATE_ARIA2_STAGING_IDENTITY \
            "${PRIVATE_ARIA2_STAGING}" directory
        printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" \
            >"${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER}"
        if [[ ${case_name} == staging-mode ]]; then
            chmod 755 -- "${PRIVATE_ARIA2_STAGING}"
        else
            chmod 755 -- "${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER}"
        fi
        ;;
    staging-file)
        PRIVATE_ARIA2_STAGING="${MEDIA_WORKSPACE}/.yt-dlp-aria2.Changed1"
        mkdir -m 700 -- "${PRIVATE_ARIA2_STAGING}"
        get_path_identity PRIVATE_ARIA2_STAGING_IDENTITY \
            "${PRIVATE_ARIA2_STAGING}" directory
        mv -- "${PRIVATE_ARIA2_STAGING}" "${PRIVATE_ARIA2_STAGING}.before-swap"
        printf '%s\n' 'foreign staging replacement' >"${PRIVATE_ARIA2_STAGING}"
        ;;
    repaired-source)
        HLS_SOURCE_TO_CLEAN="${MEDIA_WORKSPACE}/source.mp4"
        printf '%s\n' 'original repaired source' >"${HLS_SOURCE_TO_CLEAN}"
        get_path_identity HLS_SOURCE_TO_CLEAN_IDENTITY \
            "${HLS_SOURCE_TO_CLEAN}" regular-file
        mv -- "${HLS_SOURCE_TO_CLEAN}" "${HLS_SOURCE_TO_CLEAN}.before-swap"
        printf '%s\n' 'foreign repaired source' >"${HLS_SOURCE_TO_CLEAN}"
        remove_repaired_hls_source
        ;;
    *) exit 64 ;;
esac
trap cleanup EXIT
exit 7
EOF_NETWORK_CLEANUP_BOUNDARIES
    for case_name in staging-mode marker-mode staging-file repaired-source; do
        workspace_record="${TEST_ROOT}/cleanup-boundary-${case_name}.path"
        mkdir -m 0700 -- "${workspace_record}.cache"
        prepare_argument_log "network-cleanup-boundary-${case_name}"
        assert_status 7 "parent workspace preserves refused ${case_name} replacement" \
            env XDG_CACHE_HOME="${workspace_record}.cache" bash "${harness}" "${source_copy}" \
            "${PROJECT_DIR}/src/private-aria2-plan.py" "${case_name}" "${workspace_record}"
        read_retained_mock_workspace workspace_path "${workspace_record}.cache" .fixture-media
        assert_mock_receipt "${workspace_record}" "${workspace_path}" \
            'cleanup harness retained its own workspace'
        if [[ ${case_name} == staging-mode || ${case_name} == marker-mode ]]; then
            assert_file_has_line "${workspace_path}/.yt-dlp-aria2.ModeTest/.yt-dlp-aria2-owner-v1" \
                'yt-dlp-aria2-private-staging-v1' \
                'permissive active staging or marker is preserved'
            assert_text_contains "${ASSERT_OUTPUT}" \
                'preserving ambiguous active private aria2 staging directory' \
                'mode mismatch has an explicit cleanup diagnostic'
        elif [[ ${case_name} == staging-file ]]; then
            assert_file_has_line "${workspace_path}/.yt-dlp-aria2.Changed1" \
                'foreign staging replacement' \
                'regular-file staging replacement survives parent cleanup'
        else
            assert_file_has_line "${workspace_path}/source.mp4" \
                'foreign repaired source' \
                'cleared HLS fields cannot bypass persistent preservation'
            assert_file_has_line "${workspace_path}/source.mp4.before-swap" \
                'original repaired source' 'moved original source is preserved'
        fi
    done
}

test_mock_active_staging_inventory() {
    python3 -I -B - "${PROJECT_DIR}/src" "${TEST_ROOT}" <<'PY_STAGING_INVENTORY'
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile

project, test_root = map(Path, sys.argv[1:])
source = (project / "download-video.sh").read_text().rsplit('\nmain "$@"', 1)[0]

def snapshot(path):
    metadata = path.stat()
    return (metadata.st_dev, metadata.st_ino, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest())

# Check framing before exercising metadata fallback in the same fixture.
for ending, expected in (("terminated", "0 1"), ("unterminated", "1 0")):
    with tempfile.TemporaryDirectory(dir=test_root) as raw:
        root = Path(raw)
        staging = root / ".yt-dlp-aria2.ABCDef12"
        staging.mkdir(mode=0o700)
        harness = source + r'''
OUTPUT_DIR=$1
candidate=$2
ending=$3
marker="${candidate}/${PRIVATE_ARIA2_STAGING_MARKER}"
printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" >"${marker}"
chmod 600 -- "${marker}"
find() {
    [[ $# == 6 && $1 == "${candidate}" && $2 == -mindepth && $3 == 1 &&
        $4 == -maxdepth && $5 == 1 && $6 == -print0 ]] || return 96
    printf called >"${OUTPUT_DIR}/framing-call"
    printf '%s' "${marker}"
    if [[ ${ending} == terminated ]]; then printf '\0'; fi
}
status=0
declare -a entries=()
private_aria2_staging_candidate_is_safe "${candidate}" entries || status=$?
if ((${#entries[@]})); then [[ ${entries[0]} == "${marker}" ]] || exit 97; fi
printf '%s %s\n' "${status}" "${#entries[@]}"
'''
        result = subprocess.run(["bash", "-s", "--", str(root), str(staging), ending],
                                input=harness, text=True, capture_output=True, timeout=10, check=False)
        assert result.returncode == 0, (ending, result.stderr)
        assert (root / "framing-call").read_bytes() == b"called", ending
        assert result.stdout == expected + "\n" and not result.stderr, (ending, result)
        marker, = staging.iterdir()
        assert marker.read_bytes() == b"yt-dlp-aria2-private-staging-v1\n", ending
        # Admit complete values only after a successful stat. A failed
        # inventory returns no entries, but fallback names are independent.
        if ending != "terminated":
            continue
        plan, cookies = staging / "plan.json", staging / "cookies.txt"
        for fault in ("stat", "mode", "marker"):
            plan.write_bytes(b"synthetic plan\n")
            plan.chmod(0o644 if fault == "mode" else 0o600)
            cookies.write_bytes(b"synthetic cookies\n")
            cookies.chmod(0o600)
            if fault == "marker":
                marker.write_bytes(marker.read_bytes() + b"x")
            before = snapshot(plan), snapshot(marker), snapshot(cookies)
            harness = source + r'''
OUTPUT_DIR=$1 OUTPUT_LOCK_ROOT=$1 PRIVATE_ARIA2_METADATA=$2 fault=$3
stat() {
    command stat "$@" || exit 98
    if [[ $fault == stat && ${!#} == "$PRIVATE_ARIA2_METADATA/plan.json" ]]; then
        : >"$OUTPUT_DIR/$phase.injected"
        printf 'synthetic diagnostic\n' >&2
        return 23
    fi
}
entries=(stale)
phase=inventory status=0
private_aria2_staging_candidate_is_safe "$2" entries || status=$?
printf 'inventory %s %s\n' "$status" "${#entries[@]}"
phase=fallback status=0
remove_marked_private_aria2_sensitive_metadata "$2" plan.json cookies.txt || status=$?
printf 'fallback %s\n' "$status"
'''
            checked = subprocess.run(["bash", "-s", "--", str(root), str(staging), fault],
                                     input=harness, text=True, capture_output=True, timeout=10)
            assert checked.returncode == 0 and not checked.stderr, (fault, checked)
            assert checked.stdout == "inventory 1 0\nfallback 1\n", (fault, checked.stdout)
            assert (snapshot(plan), snapshot(marker)) == before[:2], fault
            if fault == "stat":
                assert all((root / f"{step}.injected").is_file() for step in ("inventory", "fallback"))
            if fault == "marker":
                assert snapshot(cookies) == before[2]
            else:
                assert not cookies.exists(follow_symlinks=False), fault

for fault in ("nominal", "unknown", "empty-error", "partial-error", "divergence"):
    with tempfile.TemporaryDirectory(dir=test_root) as raw:
        root = Path(raw)
        output = root / "out"
        output.mkdir(mode=0o700)
        staging = output / ".yt-dlp-aria2.ABCDef12"
        staging.mkdir(mode=0o700)
        # A normal inventory accepts every entry in the injected-error cases.
        # Only the failed read can justify preserving those otherwise eligible files.
        witness = staging / ("item-001.download" if fault in {"empty-error", "partial-error"} else "foreign.txt")
        if fault in {"unknown", "empty-error", "partial-error"}:
            witness.write_bytes(b"MUST SURVIVE\n")
            witness.chmod(0o600)
            original = snapshot(witness)
        else:
            original = None
        harness = source + r'''
OUTPUT_DIR=$1
PRIVATE_ARIA2_STAGING=$2
get_path_identity PRIVATE_ARIA2_STAGING_IDENTITY "$2" directory
inventory_fault=$3
inventory_once=$4
printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" >"$2/${PRIVATE_ARIA2_STAGING_MARKER}"
chmod 600 "$2/${PRIVATE_ARIA2_STAGING_MARKER}"
printf '%s\n' 'owned media exceeds marker length' >"$2/item-000.download"
chmod 600 "$2/item-000.download"
find() {
    if [[ $# != 6 || $1 != "${PRIVATE_ARIA2_STAGING}" || $2 != -mindepth ||
        $3 != 1 || $4 != -maxdepth || $5 != 1 || $6 != -print0 ]]; then
        command find "$@"
        return
    fi
    if [[ ! -e ${inventory_once} ]]; then
        : >"${inventory_once}"
        case ${inventory_fault} in
            empty-error | partial-error)
                if [[ ${inventory_fault} == partial-error ]]; then
                    printf '%s\0' "${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER}"
                fi
                printf '%s\n' "${inventory_fault}" >"${inventory_once}.fault"
                return 1
                ;;
            divergence)
                command find "$@" || return
                printf '%s\n' 'MUST SURVIVE' >"${PRIVATE_ARIA2_STAGING}/foreign.txt"
                chmod 600 "${PRIVATE_ARIA2_STAGING}/foreign.txt"
                return 0
                ;;
        esac
    fi
    command find "$@"
}
trap cleanup EXIT
exit 42
'''
        completed = subprocess.run(
            ["bash", "-s", "--", str(output), str(staging), fault, str(root / "once")],
            input=harness, text=True, capture_output=True, timeout=15,
        )
        assert completed.returncode == 42, (fault, completed.stderr)
        if fault in {"empty-error", "partial-error"}:
            receipt = root / "once.fault"
            assert receipt.is_file() and receipt.read_bytes() == (fault + "\n").encode("ascii"), (fault, "missing find fault injection")
            owner_marker = staging / ".yt-dlp-aria2-owner-v1"
            assert owner_marker.is_file() and owner_marker.read_bytes() == b"yt-dlp-aria2-private-staging-v1\n", (fault, "owner marker changed")
            owned_media = staging / "item-000.download"
            assert owned_media.is_file() and owned_media.read_bytes() == b"owned media exceeds marker length\n", (fault, "owned media changed")
        if fault == "nominal":
            assert not staging.exists(), completed.stderr
        else:
            assert witness.is_file(), (fault, "foreign file was deleted", completed.stderr)
            assert witness.read_bytes() == b"MUST SURVIVE\n", fault
            if original is not None:
                assert snapshot(witness) == original, (fault, "foreign identity or bytes changed")
            if fault != "divergence":
                assert (staging / "item-000.download").is_file(), (fault, "partial cleanup")
        print(f"Active staging inventory: {fault} preserves unvalidated entries.")
PY_STAGING_INVENTORY
}

test_mock_locale_contracts() {
    python3 -B - "${PROJECT_DIR}/src" "${TEST_ROOT}" "${BASH}" <<'PY_LOCALE_PROTOCOLS'
import locale
import os
from pathlib import Path
import subprocess
import sys
import tempfile

project, test_root, shell = map(Path, sys.argv[1:])
locale.setlocale(locale.LC_ALL, "")
if os.environ.get("PYTHONUTF8") == "0":
    if sys.flags.utf8_mode != 0:
        raise AssertionError("expected Python UTF-8 mode to be disabled")
    if os.environ.get("LC_ALL") == "C" and os.environ.get("PYTHONCOERCECLOCALE") == "0":
        if sys.getfilesystemencoding() != "ascii":
            raise AssertionError("expected native ASCII filesystem encoding")


def run(filename, statements, *paths):
    # Run the script's own functions and options without starting an engine.
    source = (project / filename).read_text(encoding="utf-8")
    entry = '\nmain "$@"\n'
    if not source.endswith(entry) or source.count(entry) != 1:
        raise AssertionError(f"unexpected executable entry point in {filename}")
    code = (source.removesuffix(entry) + '\nset -e\n' + statements +
            '\n[[ ${LC_ALL-} == "$expected_locale" ]]\nprintf "locale-ok\\n"\n')
    result = subprocess.run([shell, "-s", "--", *paths], input=code.encode("utf-8"),
                            env=dict(os.environ, expected_locale=os.environ.get("LC_ALL", "")),
                            capture_output=True, timeout=10)
    if result.returncode != 0 or result.stdout != b"locale-ok\n":
        raise AssertionError((filename, result.returncode, result.stderr))


with tempfile.TemporaryDirectory(dir=test_root) as temporary:
    root = Path(temporary)
    # Even with Python's UTF-8 mode disabled, progress records use UTF-8 bytes.
    plan = root / "progress.json"
    identifier = "vidéo_日本語".encode("utf-8")
    command = [sys.executable, "-I", "-X", "utf8=0", "-B", project / "private-aria2-plan.py",
               "progress-plan", "--plan", plan]
    # Also exercise ASCII stdout on runners whose default locale is UTF-8.
    for raw_id, status, environment in (
        (identifier, 0, dict(os.environ, LC_ALL="C")),
        (identifier, 0, None),
        (b"private-marker-\xff", 65, None),
    ):
        plan.write_bytes(b'{"requested_downloads":[{"format_id":"' + raw_id + b'"}]}')
        plan.chmod(0o600)
        result = subprocess.run(command, env=environment, capture_output=True, timeout=10)
        if result.returncode != status:
            raise AssertionError(f"progress-plan returned {result.returncode}, expected {status}")
        if status == 0:
            if result.stdout != b"YTDLP_PLAN_V2|1|" + identifier + b"\n" or result.stderr:
                raise AssertionError("invalid UTF-8 progress record")
        elif result.stdout or b"unable to read valid JSON" not in result.stderr or b"private-marker" in result.stderr:
            raise AssertionError("malformed UTF-8 plan did not get a private refusal")

    run("download-video.sh", r'''
compare_versions '2026.06.09' '2026.06.09'
[[ $VERSION_PARSE_VALID == true && $VERSION_AT_LEAST == true ]]
# The suffix begins after the reported triplet, including all leading zeros.
compare_versions '0002.03.0000-RC.1+build' '2.3.0'
[[ $VERSION_PARSE_VALID == true && $VERSION_AT_LEAST == false ]]
compare_versions '0002.03.0000+build' '2.3.0'
[[ $VERSION_PARSE_VALID == true && $VERSION_AT_LEAST == true ]]
for value in '١.2.3' '１.2.3' '2026.０６.09'; do
    compare_versions "$value" '2.0.0'
    [[ $VERSION_PARSE_VALID == false && $VERSION_AT_LEAST == false ]]
done
for host in 'WWW.YOUTUBE-NOCOOKIE.COM.' 'YOUTUBE.COM.example.invalid' 'YOUTUBE-NOCOOKIE.COM'; do
    (
        URL_FILE=''
        POSITIONAL_ARGUMENTS=("https://$host/vidéo")
        resolve_requested_url
        [[ $URL == "https://$host/vidéo" && ${LC_ALL-} == "$expected_locale" ]]
        case $host in
            WWW.*) [[ $URL_HOST == www.youtube-nocookie.com && $IS_YOUTUBE_URL == true ]] ;;
            *.invalid) [[ $URL_HOST == youtube.com.example.invalid && $IS_YOUTUBE_URL == false ]] ;;
            *) [[ $URL_HOST == youtube-nocooKie.com && $IS_YOUTUBE_URL == false ]] ;;
        esac
    )
done
PROBE_OUTPUT_FILE="$1/durée.txt"
capture_media_probe() { return 0; }
for value in '12.5' '0000.000000' '0007.000001' '12,5' '١.5' '１.5'; do
    printf '%s\n' "$value" >"$PROBE_OUTPUT_FILE"
    probe_duration_microseconds actual 'synthetic media'
    case $value in
        12.5) [[ $actual == 12500000 ]] ;;
        0000.000000) [[ $actual == 0 ]] ;;
        0007.000001) [[ $actual == 7000001 ]] ;;
        *) [[ -z $actual ]] ;;
    esac
done
(
    # Observe the real decimal comparison. Empty output alone also follows a
    # missing capture, so it cannot establish consumption of an oversized value.
    original_compare=$(declare -f compare_decimal_components)
    eval "duration_compare ${original_compare#* }"
    compare_decimal_components() {
        duration_compare "$@"
        # A safe whole-second bound must leave room for all six fractional digits.
        if [[ $2 == 18446744073709551617 && ${!1} == 1 && $3 =~ ^[1-9][0-9]{0,12}$ ]] &&
            ((10#$3 <= (9223372036854775807 - 999999) / 1000000)); then
            oversized_bound_seen=true
        fi
    }
    for value in '18446744073709551617.000000' '0000000000000000000018446744073709551617.000000'; do
        oversized_bound_seen=false
        actual=old
        printf '%s\n' "$value" >"$PROBE_OUTPUT_FILE"
        probe_duration_microseconds actual 'synthetic media'
        [[ -z $actual && $oversized_bound_seen == true ]]
    done
)
OUTPUT_DIR=$1
OUTPUT_LOCK_ROOT=$1
for suffix in a1234567 é1234567; do
    PRIVATE_ARIA2_METADATA="$1/.yt-dlp-aria2.$suffix"
    mkdir -m 700 -- "$PRIVATE_ARIA2_METADATA"
    printf '%s\n' "$PRIVATE_ARIA2_STAGING_MARKER_VALUE" >"$PRIVATE_ARIA2_METADATA/$PRIVATE_ARIA2_STAGING_MARKER"
    printf '%s\n' 'synthetic retained data' >"$PRIVATE_ARIA2_METADATA/plan.json"
    entries=()
    admission=0 removal=0
    private_aria2_staging_candidate_is_safe "$PRIVATE_ARIA2_METADATA" entries || admission=$?
    remove_marked_private_aria2_sensitive_metadata "$PRIVATE_ARIA2_METADATA" plan.json || removal=$?
    if [[ $suffix == a1234567 ]]; then
        [[ $admission == 0 && $removal == 0 && ! -e $PRIVATE_ARIA2_METADATA/plan.json ]]
    else
        [[ $admission == 1 && $removal == 1 && $(<"$PRIVATE_ARIA2_METADATA/plan.json") == 'synthetic retained data' ]]
    fi
done
''', root)
    run("runtime-manager.sh", r'''
is_valid_ytdlp_version '2026.06.09'
validate_bounded_uint timeout '015' 1 300 seconds
[[ $seconds == 15 ]]
for digit in '١' '１'; do
    version_status=0 integer_status=0
    is_valid_ytdlp_version "2026.06.0$digit" || version_status=$?
    validate_bounded_uint timeout "$digit" 1 300 2>/dev/null || integer_status=$?
    [[ $version_status == 1 && $integer_status == 1 ]]
done
''')
    run("progress-monitor.sh", r'''
: >"$1/monitor.log"
initialize_progress_inputs "$1/monitor.log" "$$" "$1/result" video "$1"
initialize_progress_state
# An identifier crossing the Python boundary must travel on stdin.
python3() {
    local argument
    for argument in "$@"; do
        [[ $argument != *'format-privé'* ]] || return 99
    done
    command python3 "$@"
}
for value in 'ascii-1_2.3:4' 'format-privé' 'vidéo+音声' 'carré²' '𐐀'; do
    sanitize_identifier "$value"
    [[ $SANITIZED_IDENTIFIER == "$value" ]]
done
for value in '' 'é/slash' $'e\xcc\x81' $'bad-\xff' $'truncated-\xc3' $'overlong-\xc0\xaf'; do
    sanitize_identifier "$value"
    [[ -z $SANITIZED_IDENTIFIER ]]
done
printf -v value '%*s' 128 ''
value=${value// /𐐀}
sanitize_identifier "$value"
[[ $SANITIZED_IDENTIFIER == "$value" ]]
sanitize_identifier "${value}𐐀"
[[ -z $SANITIZED_IDENTIFIER ]]
''', root)
print("Locale protocols: ASCII versions/numbers, cleanup names and caller environment preserved.")
PY_LOCALE_PROTOCOLS
}

run_mock_engine_core_group() {
    test_mock_cleanup_owner_guard
    test_mock_engine_log_retention
    test_mock_engine_audio_downloads
    test_mock_engine_video_downloads
    test_mock_engine_failure_paths
}

run_mock_engine_hls_group() {
    test_mock_engine_youtube_hls
}

run_mock_engine_staging_group() {
    test_mock_active_staging_inventory
    test_mock_engine_private_staging
    # The isolated scheduler group must also exercise the later shared-output
    # scenario. Aggregates already reach it in their normal network sequence.
    if [[ ${MOCK_GROUP} == engine-staging ]]; then
        mock_engine_internal_record_cleanup
    fi
}

run_mock_engine_group() {
    run_mock_engine_core_group
    run_mock_engine_hls_group
    run_mock_engine_staging_group
    test_mock_locale_contracts
    test_mock_engine_network_destination
    test_mock_engine_network_failures
    test_mock_engine_network_publication_failures
    test_mock_engine_network_signals
    test_mock_engine_network_cleanup_boundaries
}

run_selected_mock_engine_group() {
    case ${MOCK_GROUP} in
        all | engine) run_mock_engine_group ;;
        engine-core) run_mock_engine_core_group ;;
        engine-hls) run_mock_engine_hls_group ;;
        engine-staging) run_mock_engine_staging_group ;;
        locale) test_mock_locale_contracts ;;
        engine-network)
            test_mock_locale_contracts
            test_mock_engine_network_destination
            test_mock_engine_network_failures
            test_mock_engine_network_publication_failures
            test_mock_engine_network_signals
            test_mock_engine_network_cleanup_boundaries
            ;;
        *) ;;
    esac
}
