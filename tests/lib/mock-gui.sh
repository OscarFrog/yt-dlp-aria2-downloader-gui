#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/mock-gui.sh
# Purpose     : Qualify GUI progress, profiles, configuration, and diagnostic state.
# ==============================================================================

# Caller-owned globals: declare names without assigning values or changing
# their existing readonly/export/array attributes, including function sourcing.
declare -g \
    TEST_ROOT PROGRESS_CAPTURE GUI_UNDER_TEST \
    XDG_STATE_HOME OUTPUT_DIR MOCK_ARG_LOG MOCK_PLAN_CALL_LOG MOCK_POST_CALL_LOG \
    MOCK_ARIA2_ARG_LOG PROJECT_DIR LIST_ARGS_LOG \
    YTDLP_PROGRESS_CAPTURE XDG_CONFIG_HOME RUNTIME_DIR \
    ASSERT_OUTPUT MOCK_GROUP

# Sourced by mock-integration.sh in the same Bash process. Helpers and tests
# share its PROJECT_DIR, private TEST_ROOT paths, command doubles and assertions;
# invocation remains under the entry point's options, traps and group dispatch.

test_mock_gui_aria_progress() {
    local aria_unknown_capture gui_url_seen_log
    local trimmed_gui_url post_argument status=0
    local -a gui_arguments gui_aria2_arguments

    # Scenario: aria2 GUI progress with an unknown total size.
    trimmed_gui_url='https://example.com/watch?v=trimmed'
    gui_url_seen_log="${TEST_ROOT}/gui-private-url-seen.txt"
    prepare_argument_log 'gui-aria-percent'
    MOCK_ZENITY_ENTRY_VALUE="  ${trimmed_gui_url}  " \
        MOCK_URL_SEEN_LOG="${gui_url_seen_log}" \
        MOCK_ARIA_ONLY=1 \
        MOCK_PROGRESS_CAPTURE="${PROGRESS_CAPTURE}" \
        "${GUI_UNDER_TEST}" || status=$?
    if ((status != 0)); then
        # Keep only allowlisted failure categories before the private fixture's
        # cleanup removes its logs. Never print raw media requests or headers.
        python3 -I -B - "${XDG_STATE_HOME}" "${OUTPUT_DIR}" "${status}" <<'PY_GUI_FAILURE' || true
import json
import os
from pathlib import Path
import stat
import sys
import time

categories = {
    'legacy-lock': b'another download is already using the destination directory',
    'family-lock': b'media resources are currently reserved by another download',
    'active-checkpoint': b'media resources remain reserved after an unconfirmed shutdown',
    'foreign-input': b'media destination already exists or contains an ambiguous input',
    'legacy-roots': b'unable to authenticate every historical coordination directory',
}
observed = set()
logs_read = 0
root = Path(sys.argv[1]) / 'yt-dlp-aria2-downloader'
for path in sorted(root.glob('download-*.log'))[-4:]:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        continue
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_size > 8 * 1024 * 1024:
            continue
        data = os.read(descriptor, 8 * 1024 * 1024)
        observed.update(label for label, marker in categories.items() if marker in data)
        logs_read += 1
    finally:
        os.close(descriptor)
try:
    info = Path(sys.argv[2]).stat()
    destination = [info.st_dev, info.st_ino]
except OSError as error:
    destination = {'unavailable_errno': error.errno}
print(json.dumps({'event': 'gui-aria-percent-failure-before-fixture-cleanup',
                  'monotonic_ns': time.monotonic_ns(), 'status': int(sys.argv[3]),
                  'destination': destination, 'logs_read': logs_read,
                  'categories': sorted(observed)}, sort_keys=True), flush=True)
PY_GUI_FAILURE
        return "${status}"
    fi
    assert_file_has_line "${PROGRESS_CAPTURE}" '39' 'aria2 progress maps into the global download phase'
    assert_file_contains "${PROGRESS_CAPTURE}" \
        '# Downloading the audio track - 40% (aria2c) - 1.00MiB - 6s remaining' \
        'aria2 progress message'
    assert_file_contains "${PROGRESS_CAPTURE}" '# Extracting the native audio track...' \
        'post-processing message'
    assert_file_not_contains "${PROGRESS_CAPTURE}" '# Completed' \
        'premature completion message is absent'

    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    gui_arguments=()
    read_arguments "${MOCK_ARG_LOG}" gui_arguments
    # shellcheck disable=SC2034 # Read through nameref assertion helpers.
    gui_aria2_arguments=()
    read_arguments "${MOCK_ARIA2_ARG_LOG}" gui_aria2_arguments
    assert_no_http_url_in_argv "${gui_aria2_arguments[@]}"

    assert_array_contains_prefix gui_aria2_arguments '--input-file=' \
        'GUI private aria2 input-file argument'
    assert_array_contains gui_aria2_arguments '--summary-interval=1' \
        'GUI aria2 summary interval'
    assert_array_contains gui_aria2_arguments '--show-console-readout=true' \
        'machine-progress aria2 readout remains visible on stdout'
    assert_array_contains gui_aria2_arguments '--max-concurrent-downloads=1' \
        'GUI direct aria2 keeps one observable transfer item active at a time'
    assert_array_contains gui_aria2_arguments '--stderr=false' \
        'GUI aria2 progress remains on stdout'

    # The mock stores the last POST argv. Its receipt must be exactly one complete record.
    assert_file_text_lf "${MOCK_POST_CALL_LOG}" 'call' \
        'GUI records one yt-dlp POST invocation' 'Cannot inspect the yt-dlp POST call receipt'
    assert_array_contains gui_arguments '--load-info-json' 'GUI records the yt-dlp POST arguments'
    for post_argument in "${gui_arguments[@]}"; do
        if _text_contains_literal "${post_argument}" "${trimmed_gui_url}"; then
            fail 'GUI fixture URL appears in the yt-dlp POST arguments'
        fi
    done
    assert_file_has_line "${gui_url_seen_log}" "${trimmed_gui_url}" \
        'trimmed GUI URL is transferred through the private batch file'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'gui-aria-unknown-size'
    aria_unknown_capture="${TEST_ROOT}/gui-progress-aria-unknown.txt"
    MOCK_ARIA_NO_PERCENT=1 \
        MOCK_PROGRESS_CAPTURE="${aria_unknown_capture}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${aria_unknown_capture}" \
        '# Downloading the audio track - size unknown (aria2c) - 1.00MiB' \
        'aria2 progress without a known total size'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

# Each profile has its own capture of the completion question.
assert_gui_profile_completion() {
    local question_log=$1 warning=${2:-} expected_path=${3:-}
    local media="${OUTPUT_DIR}/Mock media [abc123].webm"
    local resolved option expected='The download is complete.'
    local -a arguments=() texts=()

    [[ -f ${media} && ! -L ${media} ]] || fail 'The GUI lost the completed media.'
    assert_file_text_lf "${media}" 'mock media payload' \
        'The GUI changed the completed media.' 'Cannot compare the completed media'
    resolved=$(realpath -e -- "${media}") || test_error 'Cannot resolve the completed media.'
    if [[ -n ${expected_path} ]]; then
        assert_equals "${expected_path}" "${resolved}" 'Published media path after cancellation'
    fi
    if [[ -n ${warning} ]]; then
        expected+=$'\n\n'"${warning}"
    fi
    expected+=$'\n\nFile: '"${resolved}"

    read_arguments "${question_log}" arguments
    assert_array_contains arguments '--question' 'GUI completion dialog'
    for option in "${arguments[@]}"; do
        if [[ ${option} == --text=* ]]; then
            texts+=("${option#--text=}")
        fi
    done
    assert_equals 1 "${#texts[@]}" 'GUI completion text count'
    assert_equals "${expected}" "${texts[0]}" 'GUI completion text'
}

test_mock_gui_profiles() {
    local audio_question="${TEST_ROOT}/gui-audio-question.bin"
    local short_video_question="${TEST_ROOT}/gui-short-video-question.bin"
    local video_question="${TEST_ROOT}/gui-video-question.bin"
    local profile_bundle="${TEST_ROOT}/profile-engine-bundle"
    local config_file profile_case removed_profile_label requested_url scenario
    local remembered_profile expected_profile youtube_expected
    local -a false_youtube_cases incompatible_default_arguments list_arguments
    local -a video_gui_arguments youtube_cases youtube_hls_default_arguments
    local -a youtube_hls_gui_arguments

    # Preserve the real GUI, private URL file and supervised worker handoff for
    # every host case. Only the engine entrypoint stops after real validation;
    # the adjacent E2E cases retain transport, publication and success coverage.
    mkdir -m 700 -- "${profile_bundle}"
    install -m 0755 -- "${PROJECT_DIR}/src/download-video-gui.sh" \
        "${profile_bundle}/download-video-gui.sh"
    install -m 0644 -- "${PROJECT_DIR}/src/progress-monitor.sh" \
        "${profile_bundle}/progress-monitor.sh"
    install -m 0644 -- "${PROJECT_DIR}/src/private-aria2-plan.py" \
        "${profile_bundle}/private-aria2-plan.py"
    install -m 0644 -- "${PROJECT_DIR}/src/private-process-signals.sh" \
        "${PROJECT_DIR}/src/private-process-supervisor.py" "${profile_bundle}/"
    sed '$d' "${PROJECT_DIR}/src/download-video.sh" >"${profile_bundle}/engine-source.sh"
    cat >"${profile_bundle}/download-video.sh" <<'EOF_PROFILE_ENGINE'
#!/usr/bin/env bash
set -euo pipefail

source "${MOCK_PROFILE_ENGINE_SOURCE:?}"
parse_arguments "$@"
resolve_requested_url
validate_mode_selection
# A probe or writer can emit the expected bytes and still fail, even with 73.
printf '%s\0' "$@" >"${MOCK_PROFILE_ENGINE_ARGUMENTS:?}" || exit 74
profile_file_mode=$(LC_ALL=C stat -c '%a' -- "${URL_FILE}") || exit 74
profile_session_mode=$(LC_ALL=C stat -c '%a' -- "${URL_FILE%/*}") || exit 74
printf '%s\0' "${URL}" "${IS_YOUTUBE_URL}" "${MODE}" "${OUTPUT_DIR}" \
    "${MACHINE_PROGRESS}" "${YOUTUBE_HLS_FIREFOX}" "${URL_FILE}" \
    "${RESULT_FILE}" "${YTDLP_ARIA2_SUPERVISED_SESSION:-}" \
    "${profile_file_mode}" "${profile_session_mode}" \
    >"${MOCK_PROFILE_ENGINE_ACKNOWLEDGEMENT:?}" || exit 74
# A dedicated nonzero status proves the GUI reaped this deliberate pre-PLAN
# stop without inventing a successful media publication or invoking transport.
exit 73
EOF_PROFILE_ENGINE
    chmod 600 -- "${profile_bundle}/engine-source.sh"
    chmod 755 -- "${profile_bundle}/download-video.sh"
    youtube_cases=(
        'gui-profile-youtube-root|https://youtube.com/watch?v=profile-root'
        'gui-profile-youtube-watch|https://www.youtube.com/watch?v=yqS_lW770e8'
        'gui-profile-youtube-subdomain|https://media.youtube.com/watch?v=profile-subdomain'
        'gui-profile-youtu-be|https://youtu.be/yqS_lW770e8?si=Y-P-vV5geLxBUoCc'
        'gui-profile-youtu-be-subdomain|https://media.youtu.be/profile-short-subdomain'
        'gui-profile-nocookie|https://youtube-nocookie.com/embed/profile-nocookie'
        'gui-profile-nocookie-subdomain|https://media.youtube-nocookie.com/embed/profile-nocookie-subdomain'
        'gui-profile-normalized-host|https://WWW.YOUTUBE.COM.:443/watch?v=profile-normalized'
    )
    for profile_case in "${youtube_cases[@]}"; do
        IFS='|' read -r scenario requested_url <<<"${profile_case}"
        assert_gui_profile_menu "${scenario}" "${requested_url}" true \
            "recognized YouTube URL ${requested_url}" "${profile_bundle}"
    done

    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    list_arguments=()
    read_arguments "${LIST_ARGS_LOG}" list_arguments
    for removed_profile_label in 'Audio - MP3' 'Audio - M4A' 'Audio - Opus'; do
        assert_array_not_contains list_arguments "${removed_profile_label}" \
            "removed GUI profile ${removed_profile_label}"
    done

    false_youtube_cases=(
        'gui-profile-generic|https://example.com/video'
        'gui-profile-false-name|https://notyoutube.com/video'
        'gui-profile-false-prefix|https://youtube.example.com/video'
        'gui-profile-false-suffix|https://youtube.com.example.org/watch?v=test'
        'gui-profile-false-short-suffix|https://youtu.be.example.org/video'
        'gui-profile-false-nocookie-suffix|https://youtube-nocookie.com.example.org/video'
        'gui-profile-false-path|https://example.org/youtube.com/video'
    )
    for profile_case in "${false_youtube_cases[@]}"; do
        IFS='|' read -r scenario requested_url <<<"${profile_case}"
        assert_gui_profile_menu "${scenario}" "${requested_url}" false \
            "non-YouTube URL ${requested_url}" "${profile_bundle}"
    done

    for youtube_expected in true false; do
        requested_url='https://www.youtube.com/watch?v=yqS_lW770e8'
        [[ ${youtube_expected} == true ]] || requested_url='https://example.com/video'
        for remembered_profile in video youtube-hls audio invalid missing; do
            expected_profile=video
            [[ ${youtube_expected} == false ]] || expected_profile=youtube-hls
            [[ ${remembered_profile} != audio ]] || expected_profile=audio
            assert_gui_profile_menu \
                "gui-profile-default-${youtube_expected}-${remembered_profile}" \
                "${requested_url}" "${youtube_expected}" \
                "YouTube=${youtube_expected} remembered=${remembered_profile}" \
                "${profile_bundle}" "${remembered_profile}" "${expected_profile}"
        done
    done

    prepare_argument_log 'gui-ytdlp-progress'
    MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_PROGRESS_CAPTURE="${YTDLP_PROGRESS_CAPTURE}" \
        MOCK_QUESTION_ARGS_LOG="${audio_question}" \
        "${GUI_UNDER_TEST}"
    assert_file_has_line "${YTDLP_PROGRESS_CAPTURE}" '15' \
        'yt-dlp progress maps into the global download phase'
    assert_file_contains "${YTDLP_PROGRESS_CAPTURE}" \
        '# Downloading the audio track - 12% - 1.00MiB/s - 00:07 remaining' \
        'yt-dlp progress message'
    assert_gui_profile_completion "${audio_question}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'gui-video'
    assert_status 0 'The GUI keeps a video when only the audio reaches the expected end' \
        env MOCK_PROFILE='Complete video (MKV)' \
        MOCK_FFPROBE_VIDEO_TAIL_PTS='90.000000' \
        MOCK_FFPROBE_VIDEO_TAIL_DURATION='0.000000' \
        MOCK_FFPROBE_AUDIO_TAIL_PTS='119.500000' \
        MOCK_FFPROBE_AUDIO_TAIL_DURATION='0.500000' \
        MOCK_QUESTION_ARGS_LOG="${short_video_question}" \
        "${GUI_UNDER_TEST}"
    assert_gui_profile_completion "${short_video_question}" \
        'Warning: Audio reached the expected end, but the last video frames could not be verified. Check the end of the file.'
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    video_gui_arguments=()
    read_arguments "${MOCK_ARG_LOG}" video_gui_arguments
    assert_ytdlp_option_value video_gui_arguments '--format' 'bv*+ba/b' \
        'GUI video format selection'
    assert_array_not_contains video_gui_arguments 'ba/b' \
        'GUI video run does not use audio-only selector'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'gui-youtube-hls'
    MOCK_PROFILE='YouTube video - Firefox cookies (HLS/MKV)' \
        MOCK_ZENITY_ENTRY_VALUE='https://www.youtube.com/watch?v=gui-youtube-hls' \
        "${GUI_UNDER_TEST}"
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    youtube_hls_gui_arguments=()
    read_arguments "${MOCK_ARG_LOG}" youtube_hls_gui_arguments
    assert_ytdlp_option_value youtube_hls_gui_arguments '--cookies-from-browser' 'firefox' \
        'GUI YouTube HLS Firefox cookies'
    assert_ytdlp_option_value youtube_hls_gui_arguments '--extractor-args' \
        'youtube:player_client=web_safari' 'GUI YouTube HLS player client'
    assert_ytdlp_option_value youtube_hls_gui_arguments '--format' \
        '(bv*+ba/b)[protocol^=m3u8]' 'GUI YouTube HLS format selector'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].mkv"
    config_file="${XDG_CONFIG_HOME}/yt-dlp-aria2-downloader/gui.conf"
    assert_file_has_line "${config_file}" 'profile=youtube-hls' \
        'saved GUI YouTube HLS profile'

    prepare_argument_log 'gui-youtube-hls-default'
    MOCK_USE_DEFAULT_PROFILE=1 \
        MOCK_ZENITY_ENTRY_VALUE='https://youtu.be/gui-youtube-hls-default' \
        "${GUI_UNDER_TEST}"
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    youtube_hls_default_arguments=()
    read_arguments "${MOCK_ARG_LOG}" youtube_hls_default_arguments
    assert_ytdlp_option_value youtube_hls_default_arguments '--cookies-from-browser' 'firefox' \
        'persisted GUI YouTube HLS profile'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].mkv"

    prepare_argument_log 'gui-incompatible-youtube-hls-default'
    : >"${LIST_ARGS_LOG}"
    assert_status 0 'non-YouTube URL replaces an incompatible persisted profile' \
        env MOCK_USE_DEFAULT_PROFILE=1 \
        MOCK_ZENITY_ENTRY_VALUE='https://vimeo.com/123456789' \
        MOCK_QUESTION_ARGS_LOG="${video_question}" \
        "${GUI_UNDER_TEST}"
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    list_arguments=()
    read_arguments "${LIST_ARGS_LOG}" list_arguments
    assert_array_not_contains list_arguments \
        'YouTube video - Firefox cookies (HLS/MKV)' \
        'non-YouTube menu excludes the persisted YouTube HLS profile'
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    incompatible_default_arguments=()
    read_arguments "${MOCK_ARG_LOG}" incompatible_default_arguments
    assert_ytdlp_option_value incompatible_default_arguments '--format' 'bv*+ba/b' \
        'incompatible persisted profile falls back to complete video'
    assert_array_not_contains incompatible_default_arguments \
        '--cookies-from-browser' \
        'incompatible persisted profile does not enable Firefox cookies'
    assert_gui_profile_completion "${video_question}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

test_mock_gui_progress_completion() {
    local completion_error_log_dir completion_error_question_log
    local completion_error_state completion_timeout_log_dir
    local completion_timeout_question_log completion_timeout_state
    local config_file current_log_count late_progress_capture
    local new_download_bundle new_download_config new_download_marker
    local new_download_state new_download_tmp progress_check_status
    local renamed_gui
    local media="${OUTPUT_DIR}/Mock media [abc123].webm"
    local -a completion_error_logs=() completion_timeout_logs=()

    # The mock waits for the extraction label before replaying a download
    # sample. Check the replay itself and the entire visible interval to 100.
    require_test_command tee
    prepare_argument_log 'gui-late-progress'
    late_progress_capture="${TEST_ROOT}/gui-progress-late.txt"
    rm -f -- "${late_progress_capture}" "${late_progress_capture}.late-event"
    MOCK_LATE_PROGRESS=1 \
        MOCK_PROGRESS_CAPTURE="${late_progress_capture}" \
        "${GUI_UNDER_TEST}"
    assert_readable_file "${late_progress_capture}.late-event" 'late event capture'
    assert_file_text_lf "${late_progress_capture}.late-event" \
        'YTDLP_PROGRESS|downloading| 12.0%|512.00KiB/s|00:09' \
        'Unexpected or incomplete late event.' 'Cannot inspect the late event'
    progress_check_status=$(LC_ALL=C awk '
        /^(0|[1-9][0-9]?|100)$/ {
            if (started && $0 + 0 < previous) regressed = 1
            previous = $0 + 0
            if (started && previous == 99) verified = 1
            next
        }
        $0 == "# Extracting the native audio track..." {
            if (previous >= 92 && previous <= 98) started = 1
            else invalid_start = 1
        }
        !/^# / { malformed = 1 }
        END {
            if (malformed) print "malformed"
            else if (!started || invalid_start) print "missing"
            else if (regressed) print "regressed"
            else if (!verified) print "unverified"
            else if (previous != 100) print "incomplete"
            else print "complete"
        }
    ' "${late_progress_capture}") || test_error 'Cannot read the GUI progress capture.'
    case ${progress_check_status} in
        complete) ;;
        malformed) fail 'GUI progress contains a malformed sample.' ;;
        missing) fail 'Missing or misplaced post-processing marker.' ;;
        regressed) fail 'Progress regressed after post-processing started.' ;;
        unverified) fail 'Post-processing progress value 99 was never emitted.' ;;
        incomplete) fail 'GUI progress did not finish at 100.' ;;
        *) test_error 'Unexpected progress-check response.' ;;
    esac

    config_file="${XDG_CONFIG_HOME}/yt-dlp-aria2-downloader/gui.conf"
    assert_file_has_line "${config_file}" "output_dir=${OUTPUT_DIR}" \
        'saved GUI output directory'
    assert_file_has_line "${config_file}" 'profile=audio' 'saved GUI audio profile'
    current_log_count=$(count_logs)
    assert_equals '0' "${current_log_count}" \
        'confirmed successful GUI downloads must not retain logs'
    assert_no_retained_log_staging \
        "${XDG_STATE_HOME}/yt-dlp-aria2-downloader" \
        'confirmed successful GUI download'

    # A timeout after successful publication must keep the live diagnostic
    # until it has been sanitized and offered through the shared View log UI.
    rm -f -- "${media}"
    completion_timeout_state="${TEST_ROOT}/completion-timeout-state"
    completion_timeout_log_dir="${completion_timeout_state}/yt-dlp-aria2-downloader"
    completion_timeout_question_log="${TEST_ROOT}/completion-timeout-question.bin"
    rm -f -- "${completion_timeout_question_log}"
    prepare_argument_log 'gui-completion-timeout'
    assert_status 0 \
        'completion-dialog timeout preserves the successful download' \
        env XDG_STATE_HOME="${completion_timeout_state}" \
        MOCK_COMPLETION_QUESTION_STATUS=5 \
        MOCK_QUESTION_ARGS_LOG="${completion_timeout_question_log}" \
        "${GUI_UNDER_TEST}"
    [[ -f ${media} && ! -L ${media} ]] || fail 'The completion dialog timeout lost the published media.'
    assert_file_text_lf "${media}" 'mock media payload' \
        'The completion dialog timeout changed the published media.' 'Cannot compare the published media'
    assert_diagnostic_question "${completion_timeout_question_log}" \
        'The file was saved, but the completion dialog timed out.' \
        'completion-timeout retained diagnostic'
    shopt -s nullglob
    completion_timeout_logs=("${completion_timeout_log_dir}"/download-*.log)
    shopt -u nullglob
    assert_equals '1' "${#completion_timeout_logs[@]}" \
        'completion timeout retains one sanitized log'
    assert_path_mode "${completion_timeout_logs[0]}" 600 \
        'completion-timeout retained-log mode'
    assert_retained_log_identity_footer "${completion_timeout_logs[0]}" \
        'completion-timeout retained diagnostic'
    assert_no_retained_log_staging "${completion_timeout_log_dir}" \
        'completion-timeout retained diagnostic'

    # A technical failure of the completion dialog exposes its bounded Zenity
    # diagnostic and still retains the completed session log during EXIT cleanup.
    rm -f -- "${media}"
    completion_error_state="${TEST_ROOT}/completion-error-state"
    completion_error_log_dir="${completion_error_state}/yt-dlp-aria2-downloader"
    completion_error_question_log="${TEST_ROOT}/completion-error-question.bin"
    rm -f -- "${completion_error_question_log}"
    prepare_argument_log 'gui-completion-error'
    assert_status 0 \
        'completion-dialog error preserves the successful download' \
        env XDG_STATE_HOME="${completion_error_state}" \
        MOCK_COMPLETION_QUESTION_STATUS=42 \
        MOCK_COMPLETION_QUESTION_ERROR='Simulated completion dialog failure.' \
        MOCK_QUESTION_ARGS_LOG="${completion_error_question_log}" \
        "${GUI_UNDER_TEST}"
    [[ -f ${media} && ! -L ${media} ]] || fail 'The completion dialog error lost the published media.'
    assert_file_text_lf "${media}" 'mock media payload' \
        'The completion dialog error changed the published media.' 'Cannot compare the published media'
    assert_diagnostic_question "${completion_error_question_log}" \
        'The file was saved, but Zenity could not display the completion dialog.' \
        'completion-dialog technical diagnostic'
    assert_file_contains "${completion_error_question_log}" \
        'Select View log to inspect the private interface diagnostic.' \
        'interface failure identifies its private diagnostic action'
    shopt -s nullglob
    completion_error_logs=("${completion_error_log_dir}"/download-*.log)
    shopt -u nullglob
    assert_equals '1' "${#completion_error_logs[@]}" \
        'completion error retains one sanitized session log'
    assert_path_mode "${completion_error_logs[0]}" 600 \
        'completion-error retained-log mode'
    assert_retained_log_identity_footer "${completion_error_logs[0]}" \
        'completion-error retained diagnostic'
    assert_no_retained_log_staging "${completion_error_log_dir}" \
        'completion-error retained diagnostic'

    # New download re-execs the resolved source path. Exercise a deliberately
    # renamed installation and cancel the second lifecycle at its URL dialog.
    rm -f -- "${media}"
    new_download_bundle="${TEST_ROOT}/renamed-gui-bundle"
    new_download_config="${TEST_ROOT}/renamed-gui-config"
    new_download_marker="${TEST_ROOT}/renamed-gui-second-cycle"
    new_download_state="${TEST_ROOT}/renamed-gui-state"
    new_download_tmp="${TEST_ROOT}/renamed-gui-tmp"
    renamed_gui="${new_download_bundle}/renamed-downloader-gui"
    mkdir -p -- \
        "${new_download_bundle}" \
        "${new_download_config}" \
        "${new_download_state}" \
        "${new_download_tmp}"
    install -m 0755 -- \
        "${PROJECT_DIR}/src/download-video-gui.sh" "${renamed_gui}"
    install -m 0755 -- \
        "${PROJECT_DIR}/src/download-video.sh" \
        "${PROJECT_DIR}/src/progress-monitor.sh" \
        "${new_download_bundle}/"
    install -m 0644 -- "${PROJECT_DIR}/src/private-aria2-plan.py" \
        "${new_download_bundle}/private-aria2-plan.py"
    install -m 0644 -- "${PROJECT_DIR}/src/private-process-signals.sh" \
        "${PROJECT_DIR}/src/private-process-supervisor.py" "${new_download_bundle}/"
    prepare_argument_log 'gui-renamed-new-download'
    assert_status 0 'New download re-execs the resolved renamed GUI path' \
        env MOCK_GUI_REAL="${renamed_gui}" \
        XDG_CONFIG_HOME="${new_download_config}" \
        XDG_STATE_HOME="${new_download_state}" \
        TMPDIR="${new_download_tmp}" \
        MOCK_NEW_DOWNLOAD_ONCE_MARKER="${new_download_marker}" \
        MOCK_CANCEL_ENTRY_AFTER_NEW_DOWNLOAD=1 \
        "${GUI_UNDER_TEST}"
    cmp -s -- "${new_download_marker}" \
        <(printf '%s\n' 'requested-new-download' 'cancelled-second-entry') \
        || fail 'The renamed GUI did not request one new download and cancel its second URL dialog.'
    assert_directory_empty "${new_download_tmp}" \
        'renamed New download cleanup left temporary state'
    current_log_count=$(count_retained_log_entries \
        "${new_download_state}/yt-dlp-aria2-downloader" published) || return "$?"
    assert_equals '0' "${current_log_count}" \
        'renamed New download retains no successful-session log'
    assert_no_test_processes 'renamed New download left GUI descendants'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

# The chooser returns OUTPUT_DIR regardless of what the GUI preselected.
# Check the incoming folder separately from the settings written on success.
assert_gui_config_choice() {
    (($# == 4)) || test_error 'Expected scenario, configuration file, initial folder and profile.'
    local scenario=$1 config_file=$2 expected_folder=$3 expected_profile=$4
    local capture="${TEST_ROOT}/${scenario}-chooser.bin"
    local argument
    local -a arguments=() folders=()

    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log "${scenario}"
    : >"${capture}"
    MOCK_FILE_SELECTION_ARGS_LOG="${capture}" MOCK_USE_DEFAULT_PROFILE=1 "${GUI_UNDER_TEST}"
    read_arguments "${capture}" arguments
    for argument in "${arguments[@]}"; do
        if [[ ${argument} == --filename=* ]]; then
            folders+=("${argument#--filename=}")
        fi
    done
    assert_equals 1 "${#folders[@]}" "${scenario} initial folder count"
    assert_equals "${expected_folder%/}/" "${folders[0]}" "${scenario} initial folder"

    # The input may already contain the expected profile even if saving failed.
    [[ -f ${config_file} && ! -L ${config_file} ]] \
        || fail "${scenario}: saved settings are not a regular file."
    assert_file_text_lf "${config_file}" "output_dir=${OUTPUT_DIR}"$'\n'"profile=${expected_profile}" \
        "${scenario}: saved settings do not match the selected folder and profile." \
        "${scenario}: cannot compare saved settings"
}

# Bound the path through load_settings to the first dialog. Reuse the
# cancellation branch by priming its private marker before the first entry.
# The separate complete download retains the normal GUI scenario deadline.
assert_special_config_recovery() {
    (($# == 2)) || test_error 'Expected configuration path and scenario.'
    local config_file=$1 scenario=$2 activity
    local entry="${TEST_ROOT}/${scenario}.entry"
    local media="${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log "${scenario}"
    activity=$(capture_empty_mock_logs "${MOCK_PLAN_CALL_LOG}" "${MOCK_POST_CALL_LOG}") \
        || test_error 'Cannot retain the GUI activity logs.'
    : >"${entry}"
    assert_status 0 "${scenario}: configuration must not block URL entry" \
        env MOCK_GUI_SCENARIO_TIMEOUT_SECONDS=10 MOCK_USE_DEFAULT_PROFILE=1 \
        MOCK_NEW_DOWNLOAD_ONCE_MARKER="${entry}" MOCK_CANCEL_ENTRY_AFTER_NEW_DOWNLOAD=1 \
        "${GUI_UNDER_TEST}"
    assert_mock_receipt "${entry}" cancelled-second-entry "${scenario} URL entry"
    assert_mock_logs_stayed_empty "${activity}" "${scenario}: unexpected PLAN or POST activity during URL cancellation." \
        "${MOCK_PLAN_CALL_LOG}" "${MOCK_POST_CALL_LOG}"
    case ${scenario} in
        config-fifo-fallback)
            [[ -p ${config_file} && ! -L ${config_file} ]] \
                || fail 'Cancelling URL entry changed the configuration FIFO.'
            ;;
        config-device-symlink-fallback)
            assert_link_target "${config_file}" /dev/zero 'configuration link after cancellation'
            ;;
        *) test_error 'Unknown special configuration fixture.' ;;
    esac

    assert_status 0 "${scenario}: complete download after fallback" \
        env MOCK_USE_DEFAULT_PROFILE=1 "${GUI_UNDER_TEST}"
    [[ -f ${config_file} && ! -L ${config_file} ]] \
        || fail "${scenario}: settings were not replaced safely."
    assert_file_text_lf "${config_file}" "output_dir=${OUTPUT_DIR}"$'\n''profile=video' \
        "${scenario}: expected the default video profile." "${scenario}: cannot check settings"
    assert_mock_receipt "${MOCK_POST_CALL_LOG}" call "${scenario} post-processing"
    assert_mock_receipt "${media}" 'mock media payload' "${scenario} publication"
}

test_mock_gui_config_recovery() {
    local config_file config_line_count config_padding_bytes config_prefix_bytes
    local config_profile_suffix=$'\nprofile=audio\n'
    local config_size line_number
    local remembered_dir="${TEST_ROOT}/remembered folder %"

    # Scenario group: legacy and malformed configuration recovery.
    config_file="${XDG_CONFIG_HOME}/yt-dlp-aria2-downloader/gui.conf"
    mkdir -p -- "${config_file%/*}" "${remembered_dir}"
    cat >"${config_file}" <<EOF_OLD_CONFIG
output_dir=${OUTPUT_DIR}
profile=audio-mp3
EOF_OLD_CONFIG
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log 'legacy-profile'
    MOCK_USE_DEFAULT_PROFILE=1 "${GUI_UNDER_TEST}"
    assert_file_has_line "${config_file}" 'profile=audio' 'legacy profile migration'

    cat >"${config_file}" <<'EOF_BAD_CONFIG'
malformed line
unknown=value
profile=invalid
EOF_BAD_CONFIG
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log 'malformed-config'
    MOCK_USE_DEFAULT_PROFILE=1 "${GUI_UNDER_TEST}"
    assert_file_has_line "${config_file}" 'profile=video' \
        'malformed configuration falls back to video'

    printf 'output_dir=%s\nprofile=audio' "${remembered_dir}" >"${config_file}"
    assert_gui_config_choice 'config-without-final-newline' "${config_file}" \
        "${remembered_dir}" audio

    printf 'output_dir=%s\r\nprofile=audio\r\n' \
        "${remembered_dir}" >"${config_file}"
    assert_gui_config_choice 'config-crlf' "${config_file}" \
        "${remembered_dir}" audio

    rm -f -- "${config_file}" "${OUTPUT_DIR}/Mock media [abc123].webm"
    mkfifo -- "${config_file}"
    assert_special_config_recovery "${config_file}" 'config-fifo-fallback'

    rm -f -- "${config_file}" "${OUTPUT_DIR}/Mock media [abc123].webm"
    ln -s -- /dev/zero "${config_file}"
    assert_special_config_recovery "${config_file}" 'config-device-symlink-fallback'

    printf 'output_dir=%s\npadding=' "${remembered_dir}" >"${config_file}"
    config_prefix_bytes=$(stat -c '%s' -- "${config_file}")
    config_padding_bytes=$((65536 - config_prefix_bytes - \
        ${#config_profile_suffix}))
    # shellcheck disable=SC2312 # The mock entry point enables pipefail for the complete fixture write.
    head -c "${config_padding_bytes}" -- /dev/zero | tr '\0' X \
        >>"${config_file}"
    printf '%s' "${config_profile_suffix}" >>"${config_file}"
    config_size=$(stat -c '%s' -- "${config_file}")
    assert_equals '65536' "${config_size}" \
        'configuration byte-limit fixture size'
    assert_gui_config_choice 'config-byte-limit' "${config_file}" \
        "${remembered_dir}" audio

    printf 'output_dir=%s\nprofile=audio\npadding=' \
        "${remembered_dir}" >"${config_file}"
    config_prefix_bytes=$(stat -c '%s' -- "${config_file}")
    config_padding_bytes=$((65537 - config_prefix_bytes))
    # shellcheck disable=SC2312 # The mock entry point enables pipefail for the complete fixture write.
    head -c "${config_padding_bytes}" -- /dev/zero | tr '\0' X \
        >>"${config_file}"
    config_size=$(stat -c '%s' -- "${config_file}")
    assert_equals '65537' "${config_size}" \
        'oversized configuration fixture size'
    assert_gui_config_choice 'config-oversized-fallback' "${config_file}" \
        "${HOME}" video

    {
        printf 'output_dir=%s\n' "${remembered_dir}"
        for ((line_number = 1; line_number <= 126; line_number++)); do
            printf 'future_%03d=value\n' "${line_number}"
        done
        printf 'profile=audio\n'
    } >"${config_file}"
    config_line_count=$(wc -l <"${config_file}")
    assert_equals '128' "${config_line_count}" \
        'configuration line-limit fixture count'
    assert_gui_config_choice 'config-line-limit' "${config_file}" \
        "${remembered_dir}" audio

    {
        printf 'output_dir=%s\nprofile=audio\n' "${remembered_dir}"
        for ((line_number = 1; line_number <= 127; line_number++)); do
            printf 'future_%03d=value\n' "${line_number}"
        done
    } >"${config_file}"
    config_line_count=$(wc -l <"${config_file}")
    assert_equals '129' "${config_line_count}" \
        'overlong configuration fixture count'
    assert_gui_config_choice 'config-overlong-fallback' "${config_file}" \
        "${HOME}" video

    test_mock_gui_relative_xdg_fallback
}

test_mock_gui_relative_xdg_fallback() {
    local relative_xdg_root relative_config_dir relative_state_dir relative_home

    # Relative XDG configuration/state paths are invalid and must fall back to HOME.
    # Keep the probe's working directory and relative paths inside owned fixtures.
    relative_xdg_root=$(mktemp -d "${TEST_ROOT}/relative-xdg.XXXXXXXX")
    # Only a configuration produced by this invocation can attest the fallback.
    relative_home="${relative_xdg_root}/home"
    mkdir -- "${relative_home}"
    relative_config_dir="${relative_xdg_root}/relative-config-home"
    relative_state_dir="${relative_xdg_root}/relative-state-home"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log 'relative-xdg-home-fallback'
    (
        cd -- "${relative_xdg_root}" || exit 1
        env HOME="${relative_home}" XDG_CONFIG_HOME='relative-config-home' \
            XDG_STATE_HOME='relative-state-home' \
            MOCK_USE_DEFAULT_PROFILE=1 \
            "${GUI_UNDER_TEST}"
    )
    [[ ! -e ${relative_config_dir} && ! -L ${relative_config_dir} &&
        ! -e ${relative_state_dir} && ! -L ${relative_state_dir} ]] \
        || fail 'The GUI used a relative XDG configuration or state path.'
    assert_file_has_line \
        "${relative_home}/.config/yt-dlp-aria2-downloader/gui.conf" \
        "output_dir=${OUTPUT_DIR}" \
        'relative XDG homes fall back to HOME'
}

test_mock_gui_file_selection() {
    local argument file_selection_args_log file_selection_calls
    local mock_question_marker="${TEST_ROOT}/mock-question-new-download"
    local filename_attempts oversized_capture oversized_diagnostic
    local missing_home missing_home_args_log missing_home_config
    local oversized_question_log oversized_size oversized_text_info_log
    local -a file_selection_arguments missing_home_arguments
    local -a oversized_text_info_arguments

    # These are complete values of other options, even when they name a dialog
    # mode, a button option, or text reserved for the completion question.
    assert_status 0 'file chooser keeps option-like words inside its filename' \
        zenity --file-selection '--filename=/fixture/a --entry b --ok-label=x'
    assert_equals "${OUTPUT_DIR}" "${ASSERT_OUTPUT}" 'file chooser response'
    assert_status 2 'file chooser rejects a genuine custom button option' \
        zenity --file-selection --cancel-label=Close
    assert_text_contains "${ASSERT_OUTPUT}" 'custom button labels are unsupported' \
        'file chooser rejected the button option'
    assert_status 1 'question keeps its dialog mode and message boundary' \
        env MOCK_NEW_DOWNLOAD_ONCE_MARKER="${mock_question_marker}" \
        zenity --question '--title=The download is complete.' \
        '--text=Use --entry and continue.'
    assert_equals '' "${ASSERT_OUTPUT}" 'ordinary question Close response'
    [[ ! -e ${mock_question_marker} ]] || fail 'Ordinary question triggered New download.'

    # Scenario: file chooser fallback after a GTK/Zenity initial-directory failure.
    file_selection_args_log="${TEST_ROOT}/file-selection-args.bin"
    : >"${file_selection_args_log}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log 'file-selection-fallback'
    MOCK_ZENITY_FILE_STATUS_WITH_FILENAME=255 \
        MOCK_ZENITY_FILE_ERROR='simulated initial-folder failure' \
        MOCK_FILE_SELECTION_ARGS_LOG="${file_selection_args_log}" \
        "${GUI_UNDER_TEST}" >/dev/null
    file_selection_arguments=()
    read_arguments "${file_selection_args_log}" file_selection_arguments
    file_selection_calls=0
    filename_attempts=0
    for argument in "${file_selection_arguments[@]}"; do
        if [[ ${argument} == --file-selection ]]; then
            ((file_selection_calls += 1))
        elif [[ ${argument} == --filename=* ]]; then
            ((filename_attempts += 1))
        fi
        case ${argument} in
            --ok-label=* | --cancel-label=*)
                fail "Unsupported custom button label leaked into file chooser: ${argument}"
                ;;
            *) ;;
        esac
    done
    assert_equals '2' "${file_selection_calls}" 'file chooser fallback call count'
    assert_equals '1' "${filename_attempts}" 'preselected file chooser attempt count'

    # If HOME itself does not exist and no configured download directory is
    # usable, the chooser must receive an existing absolute fallback.
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    missing_home="${TEST_ROOT}/missing-default-output-home"
    missing_home_args_log="${TEST_ROOT}/missing-home-file-selection.bin"
    missing_home_config="${TEST_ROOT}/missing-home-config"
    [[ ! -e ${missing_home} ]] \
        || fail 'The missing-HOME output fallback fixture already exists.'
    : >"${missing_home_args_log}"
    prepare_argument_log 'missing-home-default-output-directory'
    assert_status 0 'nonexistent HOME uses an existing chooser fallback' \
        env HOME="${missing_home}" \
        XDG_CONFIG_HOME="${missing_home_config}" \
        MOCK_FILE_SELECTION_ARGS_LOG="${missing_home_args_log}" \
        "${GUI_UNDER_TEST}"
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    missing_home_arguments=()
    read_arguments "${missing_home_args_log}" missing_home_arguments
    assert_array_contains missing_home_arguments '--filename=/' \
        'nonexistent HOME file-chooser fallback'

    # Two bounded Zenity stderr captures can exceed the single diagnostic
    # limit when the chooser fallback also fails. Redact before retaining only
    # the final 64 KiB so an URL suffix cannot escape sanitization.
    oversized_question_log="${TEST_ROOT}/file-selection-oversized-question.bin"
    oversized_text_info_log="${TEST_ROOT}/file-selection-oversized-text-info.bin"
    oversized_capture="${TEST_ROOT}/file-selection-oversized-diagnostic.txt"
    rm -f -- "${oversized_question_log}" \
        "${oversized_text_info_log}" "${oversized_capture}"
    prepare_argument_log 'file-selection-oversized-diagnostic'
    assert_status 1 'two large file-chooser errors expose a bounded diagnostic' \
        env MOCK_ZENITY_FILE_STATUS_WITH_FILENAME=42 \
        MOCK_ZENITY_FILE_STATUS=42 \
        MOCK_ZENITY_FILE_ERROR_BYTES=40000 \
        MOCK_QUESTION_STATUS=0 \
        MOCK_QUESTION_ARGS_LOG="${oversized_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${oversized_text_info_log}" \
        MOCK_TEXT_INFO_CONTENT_CAPTURE="${oversized_capture}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${oversized_question_log}" \
        'Zenity could not display the folder selection dialog.' \
        'oversized file-chooser diagnostic'
    oversized_text_info_arguments=()
    read_arguments \
        "${oversized_text_info_log}" oversized_text_info_arguments
    oversized_diagnostic=''
    for argument in "${oversized_text_info_arguments[@]}"; do
        case ${argument} in
            --filename=*) oversized_diagnostic=${argument#--filename=} ;;
            *) ;;
        esac
    done
    [[ -n ${oversized_diagnostic} && ! -e ${oversized_diagnostic} && ! -L ${oversized_diagnostic} ]] \
        || fail 'The oversized private Zenity diagnostic was not removed.'
    # The viewer has finished. stat measures a link itself, but grep follows it.
    [[ -f ${oversized_capture} && ! -L ${oversized_capture} && -r ${oversized_capture} ]] \
        || test_error 'Oversized Zenity diagnostic: expected a regular capture.'
    oversized_size=$(stat -c '%s' -- "${oversized_capture}") \
        || fail 'Unable to inspect the bounded Zenity diagnostic.'
    ((oversized_size > 0 && oversized_size <= 65536)) \
        || fail "Zenity diagnostic exceeded its bound: ${oversized_size}"
    assert_file_contains "${oversized_capture}" '[REDACTED_URL]' \
        'oversized file-chooser diagnostic redacts URL-like values'
    assert_file_not_contains "${oversized_capture}" 'secret.example' \
        'oversized file-chooser diagnostic hides the raw URL'
}

test_mock_gui_prune_metadata() {
    local scenario
    for scenario in old recent wide-mode symlink foreign-owner stat-failed invalid-time \
        inode-replaced mode-changed refreshed state-replaced ancestor-writable rm-failed \
        staging-c staging-utf8 padded-clock oversized-clock; do
        assert_status 0 "GUI pruning preserves its metadata contract: ${scenario}" \
            bash -s -- "${PROJECT_DIR}/src/download-video-gui.sh" \
            "${TEST_ROOT}/gui-prune-${scenario}" "${scenario}" <<'EOF_PRUNE_METADATA'
set -euo pipefail
umask 077
source <(sed '/^main "\$@"$/d' "$1")
prune_root=$2
prune_case=$3
STATE_DIR="${prune_root}/state"
mkdir -p -- "${STATE_DIR}"
prune_leaf="${STATE_DIR}/download-fixture.log"
printf 'original log\n' >"${prune_leaf}"
touch -d '16 days ago' -- "${prune_leaf}"
case ${prune_case} in
    recent) touch -- "${prune_leaf}" ;;
    wide-mode) chmod 644 -- "${prune_leaf}" ;;
    symlink)
        mv -- "${prune_leaf}" "${prune_root}/original"
        ln -s -- "${prune_root}/original" "${prune_leaf}"
        ;;
    staging-c | staging-utf8)
        export LC_ALL=C
        if [[ ${prune_case} == staging-utf8 ]]; then
            export LC_ALL=C.UTF-8
            [[ $(locale charmap) == UTF-8 ]] || exit 81
        fi
        prune_locale=${LC_ALL}
        staged="${STATE_DIR}/.download-20241220-114500-AbCd7812.log.part"
        mv -- "${prune_leaf}" "${staged}"
        prune_leaf=${staged}
        unrelated="${STATE_DIR}/.download-20241220-114500-éBCD7812.log.part"
        printf 'unrelated\n' >"${unrelated}"
        touch -r "${prune_leaf}" -- "${unrelated}"
        original_id=$(stat -c '%d:%i' -- "${unrelated}")
        ;;
    padded-clock | oversized-clock)
        touch -d '@1800000000' -- "${prune_leaf}"
        date() {
            [[ $# == 1 && $1 == +%s ]] || exit 82
            : >"${prune_root}/clock-read"
            if [[ ${prune_case} == padded-clock ]]; then
                printf '%s\n' 01900000000
            else
                # Wrapping this value to 64 bits would yield a valid-looking cutoff.
                printf '%s\n' 18446744075609551616
            fi
        }
        ;;
esac
stat() {
    if [[ $# != 4 || $1 != -c || $2 != '%d:%i:%u:%a:%Y' ||
        $3 != -- || $4 != "${prune_leaf}" || -e ${prune_root}/observed ]]; then
        command stat "$@"
        return
    fi
    : >"${prune_root}/observed"
    case ${prune_case} in
        stat-failed) return 1 ;;
        foreign-owner)
            command stat -c "%d:%i:$((EUID + 1)):%a:%Y" -- "${prune_leaf}"
            return
            ;;
        invalid-time)
            command stat -c '%d:%i:%u:%a:99999999999999999999' -- "${prune_leaf}"
            return
            ;;
    esac
    command stat "$@"
    case ${prune_case} in
        inode-replaced)
            mv -- "${prune_leaf}" "${prune_root}/original"
            printf 'replacement log\n' >"${prune_leaf}"
            touch -d '16 days ago' -- "${prune_leaf}"
            ;;
        mode-changed) chmod 644 -- "${prune_leaf}" ;;
        refreshed) touch -- "${prune_leaf}" ;;
        state-replaced)
            mv -- "${STATE_DIR}" "${prune_root}/original-state"
            mkdir -- "${STATE_DIR}"
            printf 'replacement log\n' >"${prune_leaf}"
            ;;
        ancestor-writable) chmod 777 -- "${prune_root}" ;;
    esac
}
rm() {
    if [[ ${prune_case} == rm-failed && $# == 3 && $1 == -f && $2 == -- && $3 == "${prune_leaf}" ]]; then
        : >"${prune_root}/rm-attempted"
        return 1
    fi
    command rm "$@"
}
prune_old_logs
case ${prune_case} in
    staging-c | staging-utf8)
        [[ ${LC_ALL} == "${prune_locale}" && -f ${unrelated} && ! -L ${unrelated} ]]
        [[ $(stat -c '%d:%i' -- "${unrelated}") == "${original_id}" ]]
        cmp -s -- "${unrelated}" - <<<'unrelated'
        ;;
    padded-clock) [[ -f ${prune_root}/clock-read ]] ;;
    oversized-clock)
        [[ -f ${prune_root}/clock-read && ! -e ${prune_root}/observed && ! -L ${prune_root}/observed ]]
        ;;
    foreign-owner | stat-failed | invalid-time | inode-replaced | mode-changed | refreshed | state-replaced | ancestor-writable)
        [[ -f ${prune_root}/observed ]] || {
            printf 'Prune metadata injection was not reached: %s\n' "${prune_case}" >&2
            exit 1
        }
        ;;
    rm-failed)
        [[ -f ${prune_root}/rm-attempted ]] || {
            printf '%s\n' 'Prune removal failure was not injected.' >&2
            exit 1
        }
        ;;
esac
case ${prune_case} in
    old | staging-c | staging-utf8 | padded-clock) [[ ! -e ${prune_leaf} && ! -L ${prune_leaf} ]] ;;
    symlink) [[ -L ${prune_leaf} && $(<"${prune_root}/original") == 'original log' ]] ;;
    inode-replaced | state-replaced) [[ $(<"${prune_leaf}") == 'replacement log' ]] ;;
    *) [[ -f ${prune_leaf} && $(<"${prune_leaf}") == 'original log' ]] ;;
esac
chmod 700 -- "${prune_root}"
printf '%s\n' 'pruning checked'
EOF_PRUNE_METADATA
        assert_equals 'pruning checked' "${ASSERT_OUTPUT##*$'\n'}" \
            "GUI pruning reached its final checks: ${scenario}"
        if [[ ${scenario} == oversized-clock ]]; then
            assert_equals $'Warning: invalid current time returned during log cleanup.\npruning checked' \
                "${ASSERT_OUTPUT}" 'GUI rejects an oversized clock before examining logs'
        fi
    done
}

# The engine may summarize external stderr, but a failed GUI run must retain
# both that controlled diagnostic and its local phase/status context.
assert_gui_ytdlp_failure_log() {
    (($# == 5)) || test_error 'Expected receipt, retained log, question, progress and command output.'
    python3 -I -B - "$@" <<'PY_GUI_DIAGNOSTICS'
from pathlib import Path
import sys

receipt, retained, question, progress, output = map(Path, sys.argv[1:])
if receipt.is_symlink() or not receipt.is_file() or receipt.read_bytes() != b'read\n':
    raise SystemExit('FAIL: missing or invalid GUI private input receipt')
log = retained.read_bytes()
for data in (log, question.read_bytes(), progress.read_bytes(), output.read_bytes()):
    if b'gui_private_' in data.lower():
        raise SystemExit('FAIL: private diagnostic output')
lines = log.split(b'\n')
if (not any(line.startswith(b'[ENGINE_DOWNLOAD] ') for line in lines)
        or b'Download failed with exit code 7.' not in lines):
    raise SystemExit('FAIL: missing GUI failure phase or status')
generic = b'[YTDLP_DIAGNOSTIC] yt-dlp reported an external diagnostic; details withheld for privacy.'
unsupported = b'[YTDLP_UNSUPPORTED_URL] yt-dlp reported an unsupported URL.'
http = b'[YTDLP_HTTP_ERROR] yt-dlp reported an HTTP error (code 403).'
records = [line for line in lines if b'[YTDLP_' in line]
if not records:
    raise SystemExit('FAIL: missing controlled yt-dlp diagnostic')
if records != [generic, unsupported, http, generic]:
    raise SystemExit('FAIL: unexpected diagnostic sequence')
PY_GUI_DIAGNOSTICS
}

# Exercise both error-dialog choices and a filter mutation which drains its
# input without emitting diagnostics. The mutation must fail the same useful
# diagnostic oracle while the real GUI still returns the producer status.
qualify_gui_ytdlp_failure_diagnostics() {
    local action question_status drop_diagnostic state_dir log_dir retained_log
    local question_log viewer_log viewer_capture info_log progress_capture
    local log_owner argument viewer_filename_count comparison_status
    local receipt command_output gui_status
    local -a retained_logs viewer_arguments evidence
    for action in close view silent-filter; do
        question_status=1
        drop_diagnostic=0
        [[ ${action} != view ]] || question_status=0
        [[ ${action} != silent-filter ]] || drop_diagnostic=1
        state_dir="${TEST_ROOT}/ytdlp-diagnostic-${action}"
        log_dir="${state_dir}/yt-dlp-aria2-downloader"
        question_log="${TEST_ROOT}/ytdlp-${action}-question.bin"
        viewer_log="${TEST_ROOT}/ytdlp-${action}-viewer.bin"
        viewer_capture="${TEST_ROOT}/ytdlp-${action}-viewed.txt"
        info_log="${TEST_ROOT}/ytdlp-${action}-info.bin"
        progress_capture="${TEST_ROOT}/ytdlp-${action}-progress.txt"
        prepare_argument_log "failed-download-${action}"
        rm -f -- "${info_log}" "${viewer_log}" "${viewer_capture}"
        receipt="${TEST_ROOT}/ytdlp-${action}-input"
        command_output="${TEST_ROOT}/ytdlp-${action}-output"
        [[ ! -e ${receipt} && ! -L ${receipt} ]] || test_error 'Stale GUI diagnostic receipt.'
        gui_status=0
        env XDG_STATE_HOME="${state_dir}" \
            MOCK_PLAN_PROTOCOL='m3u8_native' MOCK_YTDLP_EXIT_STATUS=7 \
            MOCK_PRIVATE_YTDLP_DIAGNOSTIC=1 MOCK_GUI_INPUT_RECEIPT="${receipt}" \
            MOCK_YTDLP_DIAGNOSTIC_DROP="${drop_diagnostic}" \
            MOCK_QUESTION_ARGS_LOG="${question_log}" \
            MOCK_QUESTION_STATUS="${question_status}" \
            MOCK_TEXT_INFO_ARGS_LOG="${viewer_log}" \
            MOCK_TEXT_INFO_CONTENT_CAPTURE="${viewer_capture}" \
            MOCK_INFO_ARGS_LOG="${info_log}" \
            MOCK_PROGRESS_CAPTURE="${progress_capture}" \
            "${GUI_UNDER_TEST}" >"${command_output}" 2>&1 || gui_status=$?
        assert_equals 7 "${gui_status}" "failed GUI download status survives ${action}"
        assert_file_not_contains "${question_log}" 'The download is complete.' \
            'failed GUI download never offers successful completion'
        assert_mock_result_absent "${info_log}" \
            'Failed download displayed a success info dialog.'
        assert_file_not_contains "${progress_capture}" '# Completed' \
            'failed GUI download never reports completed progress'
        shopt -s nullglob
        retained_logs=("${log_dir}"/download-*.log)
        shopt -u nullglob
        assert_equals 1 "${#retained_logs[@]}" \
            "failed GUI download retains exactly its own ${action} log"
        retained_log=${retained_logs[0]}
        [[ -f ${retained_log} && ! -L ${retained_log} ]] \
            || fail 'Failed GUI download retained an unsafe log type.'
        assert_path_mode "${log_dir}" 700 'private retained-log directory'
        assert_path_mode "${retained_log}" 600 'private retained failure log'
        log_owner=$(stat -c '%u' -- "${retained_log}")
        assert_equals "${EUID}" "${log_owner}" \
            'retained failure log belongs to the current user'
        assert_retained_log_identity_footer "${retained_log}" \
            "retained downloader-failure ${action}"
        assert_file_not_contains "${retained_log}" 'Download completed successfully.' \
            'retained failure log never claims successful completion'
        assert_no_retained_log_staging "${log_dir}" "downloader-failure ${action}"
        evidence=("${receipt}" "${retained_log}" "${question_log}" "${progress_capture}" "${command_output}")
        if [[ ${action} == silent-filter ]]; then
            assert_status 1 'silent filter mutation fails the useful diagnostic oracle' \
                assert_gui_ytdlp_failure_log "${evidence[@]}"
            assert_equals 'FAIL: missing controlled yt-dlp diagnostic' "${ASSERT_OUTPUT}" \
                'silent filter is rejected for the intended missing diagnostic'
        else
            assert_gui_ytdlp_failure_log "${evidence[@]}"
        fi
        assert_diagnostic_question "${question_log}" \
            'The download failed with status 7.' "downloader-failure ${action}"
        if [[ ${action} == view ]]; then
            viewer_arguments=()
            read_arguments "${viewer_log}" viewer_arguments
            assert_array_contains viewer_arguments '--text-info' 'View log opens the viewer'
            viewer_filename_count=0
            for argument in "${viewer_arguments[@]}"; do
                if builtin test "${argument%%=*}" = '--filename'; then
                    ((viewer_filename_count += 1))
                    builtin test "${argument}" = "--filename=${retained_log}" \
                        || fail 'View log selected a filename other than the current retained failure log.'
                fi
            done
            assert_equals 1 "${viewer_filename_count}" 'View log receives exactly one filename'
            assert_array_contains viewer_arguments '--ok-label=Close' 'viewer Close action'
            comparison_status=0
            cmp -s -- "${retained_log}" "${viewer_capture}" || comparison_status=$?
            case ${comparison_status} in
                0) ;;
                1) fail 'Viewed contents differ from the current retained failure log.' ;;
                *) test_error 'Cannot compare the viewed contents with the retained failure log.' ;;
            esac
        else
            assert_mock_result_absent "${viewer_log}" \
                'Close unexpectedly opened the failure log.'
            assert_mock_result_absent "${viewer_capture}" \
                'Close unexpectedly opened the failure log.'
        fi
    done
}

# The same safe fallback can result from a missing worker log or an earlier
# I/O error. Require the exact input and the intended rejection phase.
assert_mock_rejected_payload() {
    (($# == 2)) || test_error 'Expected GUI bundle and diagnostic payload kind.'
    local bundle=$1 kind=$2 proof log_dir dialogs published status=0
    local whitespace=0 bounded=0 expected=0
    local warning='Warning: the sanitized diagnostic payload has no useful content.'
    case ${kind} in
        oversized) ;;
        whitespace)
            whitespace=1
            expected=$'0\nsanitized:1'
            ;;
        bounded)
            bounded=1
            expected=$'0\nsanitized:0\nbounded:1'
            warning='Warning: the bounded diagnostic payload has no useful content.'
            ;;
        *) test_error 'Unknown diagnostic payload kind.' ;;
    esac

    proof=$(mktemp -d --tmpdir="${TEST_ROOT}" 'rejected-payload.XXXXXXXX') \
        || test_error 'Cannot isolate GUI retention state.'
    log_dir="${proof}/yt-dlp-aria2-downloader"
    : >"${proof}/question"
    : >"${proof}/viewer"
    dialogs=$(capture_empty_mock_logs "${proof}/question" "${proof}/viewer") \
        || test_error 'Cannot prepare rejected-payload dialog logs.'
    env PATH="${bundle}/probe:${PATH}" \
        XDG_STATE_HOME="${proof}" MOCK_GUI_REAL="${bundle}/download-video-gui.sh" \
        MOCK_FAKE_ENGINE_READY="${proof}/progress-ready" \
        MOCK_WHITESPACE_DIAGNOSTIC="${whitespace}" \
        MOCK_BOUNDED_WHITESPACE_DIAGNOSTIC="${bounded}" \
        MOCK_SNAPSHOT_KIND="${kind}" MOCK_SNAPSHOT_RECEIPT="${proof}/input" \
        MOCK_ERROR_CAPTURE="${proof}/error" \
        MOCK_QUESTION_ARGS_LOG="${proof}/question" MOCK_TEXT_INFO_ARGS_LOG="${proof}/viewer" \
        "${GUI_UNDER_TEST}" >"${proof}/stdout" 2>"${proof}/stderr" || status=$?
    assert_equals 7 "${status}" "${kind} diagnostic preserves the worker failure"
    if [[ ! -f ${proof}/input || -L ${proof}/input ]] \
        || ! cmp -s -- "${proof}/input" - <<<"${expected}"; then
        test_error "Missing or invalid ${kind} payload receipt or content probe."
    fi
    assert_file_has_line "${proof}/stderr" "${warning}" "${kind} diagnostic rejection phase"
    published=$(count_retained_log_entries "${log_dir}" published) \
        || test_error 'Cannot count rejected-payload logs.'
    assert_equals 0 "${published}" "${kind} diagnostic publishes no footer-only log"
    assert_file_contains "${proof}/error" \
        $'The download failed with status 7.\n\nA safe diagnostic log could not be prepared.' \
        "${kind} diagnostic safe fallback"
    assert_mock_logs_stayed_empty "${dialogs}" "${kind} diagnostic opened an unexpected dialog." \
        "${proof}/question" "${proof}/viewer"
    assert_no_retained_log_staging "${log_dir}" "${kind} diagnostic"
}

# Keep patterns off the command line. Only a completed grep may establish
# absence (1). A failure setting up its input or output is inconclusive (2).
search_mock_diagnostics() {
    (($# >= 3)) && [[ -n $2 ]] || return 2
    local patterns=$2 status=0
    local -a options=(-aF)
    case $1 in
        files) ;;
        tree) options+=(-R) ;;
        *) return 2 ;;
    esac
    shift 2
    { LC_ALL=C grep "${options[@]}" -f - -- "$@" || status=$?; } \
        <<<"${patterns}" >/dev/null 2>/dev/null || return 2
    return "${status}"
}

test_mock_gui_diagnostic_logs() {
    local boundary_question_log boundary_text_info_log viewer_filenames=0
    local comparison_status dialog_reference gui_status
    local snapshot_dir snapshot_output snapshot_receipt snapshot_state
    local final_probe_question_log search_status
    local final_result_bundle final_result_question_log final_result_text_info_log
    local inconsistent_question_log inconsistent_text_info_log
    local inside_case inside_media inside_resolved option
    local -a inside_dialog=() inside_texts=()
    local inconsistent_state log_size logs_after logs_before outside_question_log
    local postprocess_status=0
    local outside_case outside_fd outside_result_path
    local runtime_question_log
    local sanitization_error_capture sanitization_question_log
    local sanitization_text_info_log single_line_bundle
    local viewed_log
    local -a failed_logs inconsistent_logs viewed_log_arguments

    # Scenario group: diagnostic log retention and cleanup.
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    # Isolate this publication so an earlier failure cannot supply its marker.
    inconsistent_state=$(mktemp -d --tmpdir="${TEST_ROOT}" 'inconsistent-result-state.XXXXXXXX') \
        || test_error 'Cannot prepare private state for the missing-final-path diagnostic.'
    prepare_argument_log 'inconsistent-result'
    inconsistent_question_log="${TEST_ROOT}/inconsistent-result-question.bin"
    inconsistent_text_info_log="${TEST_ROOT}/inconsistent-result-text-info.bin"
    rm -f -- "${inconsistent_question_log}" "${inconsistent_text_info_log}"
    assert_status 1 'missing final path is reported as a failed GUI run' \
        env XDG_STATE_HOME="${inconsistent_state}" MOCK_SKIP_RESULT_FILE=1 \
        MOCK_QUESTION_ARGS_LOG="${inconsistent_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${inconsistent_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${inconsistent_question_log}" \
        'The download failed with status 1.' \
        'engine-missing-final-path diagnostic'
    assert_mock_result_absent "${inconsistent_text_info_log}" \
        'Close unexpectedly opened the missing-final-path diagnostic log.'
    logs_after=$(count_retained_log_entries "${inconsistent_state}/yt-dlp-aria2-downloader" published) \
        || return "$?"
    assert_equals '1' "${logs_after}" 'an inconsistent run retains one new log'
    shopt -s nullglob
    inconsistent_logs=("${inconsistent_state}/yt-dlp-aria2-downloader"/download-*.log)
    shopt -u nullglob
    ((${#inconsistent_logs[@]} == 1)) \
        || test_error 'Cannot identify the retained log for the missing-final-path diagnostic.'
    { LC_ALL=C grep -Fq -- 'YTDLP_POSTPROCESS|processing|' "${inconsistent_logs[0]}" || postprocess_status=$?; } 2>/dev/null \
        || test_error 'Cannot start the retained diagnostic reader.'
    case ${postprocess_status} in
        0) ;;
        1) fail 'The retained missing-final-path diagnostic lacks the post-processing record.' ;;
        *) test_error 'Cannot inspect the retained missing-final-path diagnostic.' ;;
    esac
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    outside_result_path="${TEST_ROOT}/outside-result.webm"
    logs_before=$(count_logs)
    prepare_argument_log 'result-outside-output-dir'
    outside_question_log="${TEST_ROOT}/outside-result-question.bin"
    rm -f -- "${outside_question_log}"
    assert_status 1 'GUI rejects a result outside the selected destination folder' \
        env MOCK_RESULT_OUTSIDE_OUTPUT=1 \
        MOCK_OUTSIDE_RESULT_PATH="${outside_result_path}" \
        MOCK_QUESTION_ARGS_LOG="${outside_question_log}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${outside_question_log}" \
        'The download failed with status 1.' \
        'engine-outside-final-path diagnostic'
    logs_after=$(count_logs)
    assert_equals "$((logs_before + 1))" "${logs_after}" \
        'an outside-directory result retains one diagnostic log'
    [[ -f ${outside_result_path} ]] \
        || fail 'The outside-directory mock result was not created.'
    rm -f -- "${outside_result_path}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    qualify_gui_ytdlp_failure_diagnostics

    prepare_argument_log 'retained-log-boundary-redaction'
    snapshot_state=$(mktemp -d --tmpdir="${TEST_ROOT}" 'boundary-state.XXXXXXXX') \
        || test_error 'Cannot isolate the boundary snapshot.'
    snapshot_dir="${snapshot_state}/yt-dlp-aria2-downloader"
    snapshot_receipt="${snapshot_state}/input"
    snapshot_output="${snapshot_state}/output"
    boundary_question_log="${snapshot_state}/question.bin"
    boundary_text_info_log="${snapshot_state}/viewer.bin"
    gui_status=0
    env XDG_STATE_HOME="${snapshot_state}" MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_BOUNDARY_LOG=1 MOCK_SNAPSHOT_RECEIPT="${snapshot_receipt}" \
        MOCK_YTDLP_EXIT_STATUS=7 \
        MOCK_QUESTION_ARGS_LOG="${boundary_question_log}" \
        MOCK_QUESTION_STATUS=0 \
        MOCK_TEXT_INFO_ARGS_LOG="${boundary_text_info_log}" \
        MOCK_TEXT_INFO_CONTENT_CAPTURE="${snapshot_state}/viewed" \
        "${GUI_UNDER_TEST}" >"${snapshot_output}" 2>&1 || gui_status=$?
    assert_equals 7 "${gui_status}" 'boundary-crossing failed GUI download status is propagated'
    # Inspect before an assertion can include the received dialog text in a failure.
    search_status=0
    search_mock_diagnostics files $'BOUNDARY_SECRET\nCOMPLETE_SECRET' \
        "${snapshot_state}/viewed" "${snapshot_output}" \
        "${boundary_question_log}" "${boundary_text_info_log}" || search_status=$?
    case ${search_status} in
        0) fail 'A partial URL or complete URL escaped boundary redaction.' ;;
        1) ;;
        *) test_error 'Cannot inspect boundary redaction outputs.' ;;
    esac
    if [[ ! -f ${snapshot_receipt} || -L ${snapshot_receipt} ]] \
        || ! cmp -s -- "${snapshot_receipt}" - <<<'0'; then
        test_error 'Missing or invalid boundary snapshot receipt.'
    fi
    assert_diagnostic_question "${boundary_question_log}" \
        'The download failed with status 7.' \
        'boundary-redaction diagnostic'
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    viewed_log_arguments=()
    read_arguments "${boundary_text_info_log}" viewed_log_arguments
    assert_array_contains viewed_log_arguments '--text-info' \
        'View log opens the Zenity text viewer'
    assert_array_contains viewed_log_arguments '--ok-label=Close' \
        'diagnostic viewer Close action'
    viewed_log=''
    for option in "${viewed_log_arguments[@]}"; do
        case ${option} in
            --filename=*)
                ((viewer_filenames += 1))
                viewed_log=${option#--filename=}
                ;;
            *) ;;
        esac
    done
    assert_equals 1 "${viewer_filenames}" 'diagnostic viewer receives exactly one filename'
    shopt -s nullglob
    failed_logs=("${snapshot_dir}"/download-*.log)
    shopt -u nullglob
    assert_equals 1 "${#failed_logs[@]}" 'a boundary-crossing failure retains one new log'
    [[ -f ${failed_logs[0]} && ! -L ${failed_logs[0]} ]] \
        && builtin test "${viewed_log}" = "${failed_logs[0]}" \
        || fail 'The diagnostic viewer did not receive the current retained log.'
    assert_path_mode "${viewed_log}" 600 'diagnostic viewer retained-log mode'
    comparison_status=0
    cmp -s -- "${viewed_log}" "${snapshot_state}/viewed" || comparison_status=$?
    case ${comparison_status} in
        0) ;;
        1) fail 'The diagnostic viewer received different log bytes.' ;;
        *) test_error 'Cannot compare the diagnostic viewer capture.' ;;
    esac
    assert_file_contains "${viewed_log}" 'FINAL_MARKER' \
        'diagnostic viewer opens the current failure log'
    assert_file_contains "${viewed_log}" '[REDACTED_URL]' \
        'diagnostic viewer opens a sanitized log'
    assert_retained_log_identity_footer "${viewed_log}" 'truncated retained diagnostic'
    log_size=$(stat -c '%s' -- "${viewed_log}") || test_error 'Cannot measure retained log.'
    [[ ${log_size} =~ ^[0123456789]+$ ]] || test_error 'Invalid retained log size.'
    ((log_size <= 8388608)) || fail 'Retained log exceeds 8 MiB.'
    assert_no_retained_log_staging "${snapshot_dir}" 'boundary-redaction diagnostic'

    single_line_bundle="${TEST_ROOT}/single-line-diagnostic-bundle"
    mkdir -p -- "${single_line_bundle}"
    install -m 0755 -- "${PROJECT_DIR}/src/download-video-gui.sh" \
        "${PROJECT_DIR}/src/progress-monitor.sh" "${single_line_bundle}/"
    install -m 0644 -- "${PROJECT_DIR}/src/private-aria2-plan.py" \
        "${single_line_bundle}/private-aria2-plan.py"
    install -m 0644 -- "${PROJECT_DIR}/src/private-process-signals.sh" \
        "${PROJECT_DIR}/src/private-process-supervisor.py" "${single_line_bundle}/"
    cat >"${single_line_bundle}/download-video.sh" <<'EOF_SINGLE_LINE_ENGINE'
#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : download-video.sh
# Purpose     : Emit one oversized line for GUI log-retention coverage.
# ==============================================================================

set -euo pipefail

if (($# == 1)) && [[ $1 == --version ]]; then
    printf '%s\n' 'yt-dlp-aria2-downloader-gui 9.9.9'
    exit 0
fi
# An exit before the GUI confirms the process group has a startup diagnostic.
# Keep the worker alive until the progress dialog acknowledges this launch.
for _ in {1..500}; do
    [[ -s ${MOCK_FAKE_ENGINE_READY:?} ]] && break
    sleep 0.01
done
[[ -s ${MOCK_FAKE_ENGINE_READY} ]] || exit 70
if [[ ${MOCK_WHITESPACE_DIAGNOSTIC:-0} == 1 ]]; then
    printf '  \n\t\n'
    exit 7
fi
if [[ ${MOCK_BOUNDED_WHITESPACE_DIAGNOSTIC:-0} == 1 ]]; then
    printf 'X'
    head -c "$((8388608 - 1))" -- /dev/zero | tr '\0' ' '
    exit 7
fi
head -c "$((8388608 + 16384))" -- /dev/zero | tr '\0' Z
printf '%s' 'OVERSIZED_SINGLE_LINE_END'
exit 7
EOF_SINGLE_LINE_ENGINE
    chmod 0755 -- "${single_line_bundle}/download-video.sh"
    # A missing read and a real no-match share the GUI's safe fallback.
    # Preserve grep's actual status and record only the phase and code.
    mkdir -- "${single_line_bundle}/probe"
    cat >"${single_line_bundle}/probe/grep" <<'EOF_LOG_GREP'
#!/usr/bin/env bash
set -euo pipefail

if [[ $# == 4 && $1 == -q && $2 == '[^[:space:]]' && $3 == -- && ${LC_ALL:-} == C ]]; then
    case $4 in
        */log-sanitized.*) phase=sanitized ;;
        */log-final-payload.*) phase=bounded ;;
        *) exec /usr/bin/grep "$@" ;;
    esac
    status=0
    /usr/bin/grep "$@" || status=$?
    (printf '%s:%s\n' "${phase}" "${status}" >>"${MOCK_SNAPSHOT_RECEIPT:?}") || :
    exit "${status}"
fi
exec /usr/bin/grep "$@"
EOF_LOG_GREP
    chmod 0755 -- "${single_line_bundle}/probe/grep"
    cat >"${single_line_bundle}/progress-monitor.sh" <<'EOF_SINGLE_LINE_MONITOR'
#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : progress-monitor.sh
# Purpose     : Keep retention coverage independent of progress parsing.
# ==============================================================================

set -euo pipefail

sleep 0.2
exit 0
EOF_SINGLE_LINE_MONITOR
    chmod 0755 -- "${single_line_bundle}/progress-monitor.sh"

    prepare_argument_log 'retained-log-oversized-single-line'
    assert_mock_rejected_payload "${single_line_bundle}" oversized

    prepare_argument_log 'retained-log-whitespace-only'
    assert_mock_rejected_payload "${single_line_bundle}" whitespace

    prepare_argument_log 'retained-log-bounded-whitespace-only'
    assert_mock_rejected_payload "${single_line_bundle}" bounded

    final_result_bundle="${TEST_ROOT}/missing-final-result-bundle"
    mkdir -p -- "${final_result_bundle}"
    install -m 0755 -- "${PROJECT_DIR}/src/download-video-gui.sh" \
        "${PROJECT_DIR}/src/progress-monitor.sh" "${final_result_bundle}/"
    install -m 0644 -- "${PROJECT_DIR}/src/private-aria2-plan.py" \
        "${final_result_bundle}/private-aria2-plan.py"
    install -m 0644 -- "${PROJECT_DIR}/src/private-process-signals.sh" \
        "${PROJECT_DIR}/src/private-process-supervisor.py" "${final_result_bundle}/"
    cat >"${final_result_bundle}/download-video.sh" <<'EOF_MISSING_FINAL_ENGINE'
#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : download-video.sh
# Purpose     : Return success without a result for GUI validation coverage.
# ==============================================================================

set -euo pipefail

if (($# == 1)) && [[ $1 == --version ]]; then
    printf '%s\n' 'yt-dlp-aria2-downloader-gui 9.9.9'
    exit 0
fi
if [[ -n ${MOCK_FAKE_ENGINE_FINAL:-} ]]; then
    while (($#)); do
        if [[ $1 == --result-file ]]; then
            printf '%s\n' "${MOCK_FAKE_ENGINE_FINAL}" >"$2"
            if [[ -n ${MOCK_FAKE_ENGINE_RESULT_RECEIPT:-} ]]; then
                cp -- "$2" "${MOCK_FAKE_ENGINE_RESULT_RECEIPT}"
            fi
            break
        fi
        shift
    done
    printf '%s\n' 'Independent fake engine returned success.'
    for _ in {1..500}; do
        [[ -s ${MOCK_FAKE_ENGINE_READY} ]] && exit 0
        sleep 0.01
    done
    exit 70
fi
printf '%s\n' 'Simulated worker success without a final result.'
sleep 0.2
exit 0
EOF_MISSING_FINAL_ENGINE
    chmod 0755 -- "${final_result_bundle}/download-video.sh"
    final_result_question_log="${TEST_ROOT}/missing-final-result-question.bin"
    final_result_text_info_log="${TEST_ROOT}/missing-final-result-text-info.bin"
    rm -f -- "${final_result_question_log}" "${final_result_text_info_log}"
    prepare_argument_log 'gui-missing-final-result-validation'
    assert_status 1 'GUI rejects successful worker without a confirmed final file' \
        env MOCK_GUI_REAL="${final_result_bundle}/download-video-gui.sh" \
        MOCK_QUESTION_ARGS_LOG="${final_result_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${final_result_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${final_result_question_log}" \
        'final media file could not be confirmed' \
        'GUI final-result validation diagnostic'
    assert_mock_result_absent "${final_result_text_info_log}" \
        'Close unexpectedly opened the final-result diagnostic log.'

    # A missing result and a path outside the destination share a diagnostic.
    # Require the engine's exact record before crediting a containment refusal.
    outside_case=$(mktemp -d --tmpdir="${TEST_ROOT}" 'outside-result.XXXXXXXX') \
        || test_error 'Cannot prepare the independent GUI refusal witnesses.'
    outside_result_path="${outside_case}/independent-outside.webm"
    printf 'foreign independent media\n' >"${outside_result_path}"
    exec {outside_fd}<"${outside_result_path}"
    final_result_question_log="${outside_case}/question.bin"
    prepare_argument_log 'gui-independent-outside-result'
    assert_status 1 'GUI itself rejects a successful engine outside the destination' \
        env MOCK_GUI_REAL="${final_result_bundle}/download-video-gui.sh" \
        MOCK_FAKE_ENGINE_FINAL="${outside_result_path}" \
        MOCK_FAKE_ENGINE_READY="${outside_case}/progress-ready" \
        MOCK_FAKE_ENGINE_RESULT_RECEIPT="${outside_case}/engine-result" \
        MOCK_QUESTION_ARGS_LOG="${final_result_question_log}" \
        "${GUI_UNDER_TEST}" {outside_fd}<&-
    assert_mock_result_path "${outside_case}/engine-result" "${outside_result_path}" \
        'the independent engine published the expected outside result'
    assert_diagnostic_question "${final_result_question_log}" \
        'final media file could not be confirmed' 'independent GUI containment refusal'
    assert_mock_preserved_media "${outside_result_path}" "${outside_fd}" 'foreign independent media' \
        'GUI preserves the outside media'
    exec {outside_fd}<&-
    # Use one fresh media name and private receipt directory per invocation.
    inside_case=$(mktemp -d --tmpdir="${TEST_ROOT}" 'inside-result.XXXXXXXX') \
        || test_error 'Cannot prepare the independent GUI success witnesses.'
    inside_media="${OUTPUT_DIR}/${inside_case##*/}.webm"
    printf 'independent valid media\n' >"${inside_media}"
    inside_resolved=$(realpath -e -- "${inside_media}") \
        || test_error 'Cannot resolve the independent media fixture.'
    prepare_argument_log 'gui-independent-inside-result'
    assert_status 0 'GUI accepts a successful engine inside the destination' \
        env MOCK_GUI_REAL="${final_result_bundle}/download-video-gui.sh" \
        MOCK_FAKE_ENGINE_FINAL="${inside_media}" \
        MOCK_FAKE_ENGINE_READY="${inside_case}/progress-ready" \
        MOCK_FAKE_ENGINE_RESULT_RECEIPT="${inside_case}/engine-result" \
        MOCK_QUESTION_ARGS_LOG="${inside_case}/question.bin" "${GUI_UNDER_TEST}"
    assert_mock_result_path "${inside_case}/engine-result" "${inside_media}" \
        'the independent engine published the expected inside result'
    read_arguments "${inside_case}/question.bin" inside_dialog
    assert_array_contains inside_dialog '--question' 'the GUI displayed its completion question'
    for option in "${inside_dialog[@]}"; do
        if [[ ${option} == --text=* ]]; then
            inside_texts+=("${option#--text=}")
        fi
    done
    ((${#inside_texts[@]} == 1)) \
        && builtin test "${inside_texts[0]}" = $'The download is complete.\n\nFile: '"${inside_resolved}" \
        || fail 'The completion question did not announce the independently confirmed media.'
    rm -- "${inside_media}" "${outside_result_path}"

    prepare_argument_log 'gui-final-probe-diagnostic'
    final_probe_question_log="${TEST_ROOT}/final-probe-question.bin"
    rm -f -- "${final_probe_question_log}"
    assert_status 65 'GUI media-validation failure exposes its diagnostic' \
        env MOCK_FFPROBE_EXIT_STATUS=1 \
        MOCK_QUESTION_ARGS_LOG="${final_probe_question_log}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${final_probe_question_log}" \
        'The download failed with status 65.' \
        'final-media-validation diagnostic'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'gui-runtime-preparation-diagnostic'
    runtime_question_log="${TEST_ROOT}/runtime-preparation-question.bin"
    rm -f -- "${runtime_question_log}"
    assert_status 1 'GUI runtime-preparation failure exposes its diagnostic' \
        env MOCK_YTDLP_VERSION=2026.06.08 \
        MOCK_YTDLP_VERSION_DELAY_SECONDS=0.5 \
        MOCK_QUESTION_ARGS_LOG="${runtime_question_log}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${runtime_question_log}" \
        'The download failed with status 1.' \
        'runtime-preparation diagnostic'

    prepare_argument_log 'gui-sanitization-failure'
    snapshot_state=$(mktemp -d --tmpdir="${TEST_ROOT}" 'sanitization-state.XXXXXXXX') \
        || test_error 'Cannot isolate the failed sanitization.'
    snapshot_dir="${snapshot_state}/yt-dlp-aria2-downloader"
    snapshot_receipt="${snapshot_state}/input"
    snapshot_output="${snapshot_state}/output"
    sanitization_error_capture="${snapshot_state}/error.txt"
    sanitization_question_log="${snapshot_state}/question.bin"
    sanitization_text_info_log="${snapshot_state}/viewer.bin"
    : >"${sanitization_question_log}"
    : >"${sanitization_text_info_log}"
    dialog_reference=$(capture_empty_mock_logs "${sanitization_question_log}" "${sanitization_text_info_log}") \
        || test_error 'Cannot prepare sanitization dialog observations.'
    gui_status=0
    env XDG_STATE_HOME="${snapshot_state}" MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_YTDLP_EXIT_STATUS=7 \
        MOCK_FAILURE_DIAGNOSTIC_URL=1 \
        MOCK_SANITIZATION_FAILURE=1 MOCK_SNAPSHOT_RECEIPT="${snapshot_receipt}" \
        MOCK_ERROR_CAPTURE="${sanitization_error_capture}" \
        MOCK_QUESTION_ARGS_LOG="${sanitization_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${sanitization_text_info_log}" \
        "${GUI_UNDER_TEST}" >"${snapshot_output}" 2>&1 || gui_status=$?
    assert_equals 7 "${gui_status}" 'failed sanitization preserves the worker status'
    if [[ ! -f ${snapshot_receipt} || -L ${snapshot_receipt} ]] \
        || ! cmp -s -- "${snapshot_receipt}" - <<<'0:75'; then
        test_error 'Missing or invalid sanitizer input or failure status.'
    fi
    assert_file_has_line "${snapshot_output}" 'Warning: unable to sanitize the diagnostic log.' \
        'the GUI handles the failed sanitizer'
    logs_after=$(count_retained_log_entries "${snapshot_dir}" published) \
        || test_error 'Cannot inspect retained logs after failed sanitization.'
    assert_equals 0 "${logs_after}" 'failed sanitization publishes no retained diagnostic log'
    assert_no_retained_log_staging "${snapshot_dir}" 'failed sanitization'
    assert_file_contains "${sanitization_error_capture}" \
        $'The download failed with status 7.\n\nA safe diagnostic log could not be prepared.' \
        'failed-sanitization safe fallback'
    assert_file_not_contains "${sanitization_error_capture}" 'Select View log' \
        'failed sanitization never recommends an unavailable diagnostic action'
    assert_mock_logs_stayed_empty "${dialog_reference}" \
        'Failed sanitization offered a question or opened a diagnostic viewer.' \
        "${sanitization_question_log}" "${sanitization_text_info_log}"
    search_status=0
    search_mock_diagnostics tree 'UNSANITIZED_DIAGNOSTIC_SECRET' \
        "${snapshot_dir}" "${snapshot_output}" "${sanitization_error_capture}" || search_status=$?
    case ${search_status} in
        0) fail 'A raw URL escaped failed sanitization.' ;;
        1) ;;
        *) test_error 'Cannot inspect the failed sanitization outputs.' ;;
    esac
}

test_mock_gui_url_redaction_cases() {
    python3 -I -B - "${PROJECT_DIR}/src/download-video-gui.sh" "${TEST_ROOT}" <<'PY_GUI_URL_CASES'
from pathlib import Path
import subprocess
import sys

gui = Path(sys.argv[1])
source = gui.read_text(encoding="utf-8").rsplit('\nmain "$@"', 1)[0]
source += "\n" + gui.with_name("private-process-signals.sh").read_text(encoding="utf-8")
root = Path(sys.argv[2]) / "gui-url-cases"
root.mkdir(mode=0o700)
state = root / "state"
state.mkdir(mode=0o700)
live = root / "live"
live.mkdir(mode=0o700)
schemes = ("http", "https", "HTTP", "HTTPS", "hTtP", "hTtPs")
tokens = [f"PRIVATE_CASE_TOKEN_{index}" for index in range(len(schemes))]
log = live / "engine.log"
log.write_text("".join(f"diagnostic {scheme}://example.test/{token}\n"
                       for scheme, token in zip(schemes, tokens)))
log.chmod(0o600)
diagnostic = root / "zenity-diagnostic.txt"
program = source + r'''
STATE_DIR=$1
TEMP_DIR=$2
RUNTIME_TMPDIR=$2
LOG_FILE=$3
diagnostic_copy=$4
LOG_TIMESTAMP='case-test'
retain_sanitized_log_impl
[[ ${LOG_RETAINED} == true ]] || exit 71
show_diagnostic_dialog() { cp -- "$5" "${diagnostic_copy}"; }
ZENITY_ERROR=$(<"${LOG_FILE}")
show_zenity_error 'Expected diagnostic'
'''
result = subprocess.run(["bash", "-s", "--", str(state), str(live), str(log), str(diagnostic)],
                        input=program, text=True, capture_output=True, timeout=15)
if result.returncode:
    raise AssertionError(f"GUI redaction fixture failed: {result.returncode}: {result.stderr}")
retained = list(state.glob("download-*.log"))
if len(retained) != 1 or not diagnostic.is_file():
    raise AssertionError("GUI did not publish both diagnostic variants")
for path in [retained[0], diagnostic]:
    payload = path.read_text()
    if any(token in payload for token in tokens):
        raise AssertionError("GUI diagnostic retained a URL token with a supported scheme casing")
    if payload.count("[REDACTED_URL]") != len(schemes):
        raise AssertionError("GUI diagnostic did not mask every URL in the casing corpus")
    if path.stat().st_mode & 0o077:
        raise AssertionError("GUI diagnostic is accessible to other users")

# Exercise the capture boundary before the existing diagnostic redactor. A
# truncated first line must not turn a private URL into an unrecognized suffix.
token = b"PRIVATE_CAPTURE_BOUNDARY_TOKEN"
short_url = b"https://example.invalid/" + token + b"\n"
exact_url = b"https://example.invalid/" + b"A" * (65536 - len(short_url)) + token + b"\n"
cases = {
    "short": (short_url, True),
    "exact-limit": (exact_url, True),
    "one-byte-over": (exact_url[:-1] + b"A\n", False),
    "long-single-line": (b"https://example.invalid/" + b"A" * 70000 + token + b"\n", False),
    "long-with-footer": (b"https://example.invalid/" + b"A" * 70000 + token + b"\nUseful complete diagnostic\n", False),
}
for name, (payload, expect_redaction) in cases.items():
    case = root / name
    case.mkdir(mode=0o700)
    raw = case / "input.txt"
    raw.write_bytes(payload)
    captured_diagnostic = case / "diagnostic.txt"
    capture_program = source + r'''
RUNTIME_TMPDIR=$1
raw_diagnostic=$2
diagnostic_copy=$3
exec_zenity() { cat -- "${raw_diagnostic}" >&2; return 42; }
show_diagnostic_dialog() { cp -- "$5" "${diagnostic_copy}"; }
run_zenity_capture captured --entry
[[ ${ZENITY_STATUS} == 70 && -z ${captured} ]] || exit 72
show_zenity_error 'Expected capture failure'
'''
    outcome = subprocess.run(["bash", "-s", "--", str(case), str(raw), str(captured_diagnostic)],
                             input=capture_program, text=True, capture_output=True, timeout=15)
    if outcome.returncode or outcome.stderr or not captured_diagnostic.is_file():
        raise AssertionError(f"Zenity capture boundary fixture failed: {name}")
    captured = captured_diagnostic.read_bytes()
    if token in captured or len(captured) > 65536 or captured_diagnostic.stat().st_mode & 0o077:
        raise AssertionError(f"Zenity capture exposed a URL suffix or unsafe diagnostic: {name}")
    if expect_redaction and b"[REDACTED_URL]" not in captured:
        raise AssertionError(f"Zenity capture lost a bounded diagnostic: {name}")
    if name == "long-with-footer" and b"Useful complete diagnostic" not in captured:
        raise AssertionError("Zenity capture discarded the complete diagnostic after a partial line")
PY_GUI_URL_CASES
}

test_mock_gui_state_initialization() {
    local blocked_state_home home_error_capture home_question_log
    local home_text_info_log hostile_error_capture hostile_old_log
    local hostile_fd hostile_mtime hostile_after hostile_count
    local hostile_question_log hostile_state_home hostile_state_target
    local hostile_text_info_log logs_after logs_before mktemp_probe_bin
    local mktemp_probe_log original_directory real_mktemp relative_tmp_cwd tmpdir_mtime
    local relative_tmp_dir state_error_capture sticky_tmp_dir
    local unsafe_home_error_capture unsafe_home_parent unsafe_home_path
    local unsafe_tmp_dir unsafe_tmp_parent unsafe_xdg_config
    local unsafe_xdg_parent unsafe_xdg_state
    local bundle peer requirement script_name
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    local -a mktemp_probe_arguments=()

    # A searchable, readable directory satisfies both permission checks.
    # An installation error must use the initial title and precede URL entry.
    for script_name in download-video.sh progress-monitor.sh; do
        if [[ ${script_name} == download-video.sh ]]; then
            peer=progress-monitor.sh
            requirement=executable
        else
            peer=download-video.sh
            requirement=readable
        fi
        bundle=$(mktemp -d --tmpdir="${TEST_ROOT}" 'gui-admission.XXXXXXXX') \
            || test_error 'Cannot isolate GUI startup files.'
        install -m 0755 -- "${PROJECT_DIR}/src/download-video-gui.sh" \
            "${PROJECT_DIR}/src/${peer}" "${bundle}/"
        install -m 0644 -- "${PROJECT_DIR}/src/private-aria2-plan.py" \
            "${PROJECT_DIR}/src/private-process-signals.sh" \
            "${PROJECT_DIR}/src/private-process-supervisor.py" "${bundle}/"
        mkdir -m 0700 -- "${bundle}/runtime" "${bundle}/config" \
            "${bundle}/state" "${bundle}/dialogs"
        mkdir -m 0755 -- "${bundle}/${script_name}"
        [[ -d ${bundle}/${script_name} && -r ${bundle}/${script_name} && -x ${bundle}/${script_name} ]] \
            || test_error "Cannot prepare the directory at ${script_name}."

        prepare_argument_log "gui-directory-${script_name}"
        assert_status 1 "GUI refuses a directory at ${script_name}" \
            env MOCK_GUI_REAL="${bundle}/download-video-gui.sh" \
            XDG_RUNTIME_DIR="${bundle}/runtime" XDG_CONFIG_HOME="${bundle}/config" \
            XDG_STATE_HOME="${bundle}/state" MOCK_ERROR_CAPTURE="${bundle}/error" \
            MOCK_ZENITY_BLOCK_MODE='' MOCK_CANCEL_ENTRY_AFTER_NEW_DOWNLOAD=0 \
            MOCK_INVALID_URL_THEN_CANCEL=1 MOCK_ENTRY_ATTEMPT_MARKER="${bundle}/dialogs/entry" \
            MOCK_QUESTION_ARGS_LOG="${bundle}/dialogs/question" \
            MOCK_TEXT_INFO_ARGS_LOG="${bundle}/dialogs/viewer" "${GUI_UNDER_TEST}"
        assert_mock_receipt "${bundle}/error" \
            "--error --title=yt-dlp aria2 downloader --text=${script_name} is missing or not ${requirement}. --no-markup --ok-label=Close --width=520" \
            "startup error for ${script_name}"
        assert_directory_empty "${bundle}/dialogs" "${script_name} failure opened another dialog"
        assert_directory_empty "${bundle}/state" "${script_name} failure created session logs"
    done

    # Initialization failures must be visible when the GUI is launched without a terminal.
    home_error_capture="${TEST_ROOT}/home-init-error.txt"
    home_question_log="${TEST_ROOT}/home-init-question.bin"
    home_text_info_log="${TEST_ROOT}/home-init-text-info.bin"
    rm -f -- "${home_error_capture}" "${home_question_log}" \
        "${home_text_info_log}"
    logs_before=$(count_logs)
    prepare_argument_log 'missing-home-startup'
    assert_status 1 'missing HOME is reported as a simple startup error' \
        env -u HOME \
        MOCK_ERROR_CAPTURE="${home_error_capture}" \
        MOCK_QUESTION_ARGS_LOG="${home_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${home_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${home_error_capture}" \
        'The HOME environment variable is not defined.' \
        'missing-HOME startup diagnostic'
    logs_after=$(count_logs)
    assert_equals "${logs_before}" "${logs_after}" \
        'missing HOME creates no retained diagnostic'
    assert_mock_result_absent "${home_question_log}" \
        'Missing HOME incorrectly exposed a diagnostic-log action.'
    assert_mock_result_absent "${home_text_info_log}" \
        'Missing HOME incorrectly exposed a diagnostic-log action.'

    rm -f -- "${home_error_capture}" "${home_question_log}" \
        "${home_text_info_log}"
    logs_before=$(count_logs)
    prepare_argument_log 'relative-home-startup'
    assert_status 1 'relative HOME is reported as a simple startup error' \
        env HOME='relative-home' \
        MOCK_ERROR_CAPTURE="${home_error_capture}" \
        MOCK_QUESTION_ARGS_LOG="${home_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${home_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${home_error_capture}" \
        'The HOME environment variable must be an absolute path.' \
        'relative-HOME startup diagnostic'
    logs_after=$(count_logs)
    assert_equals "${logs_before}" "${logs_after}" \
        'relative HOME creates no retained diagnostic'
    assert_mock_result_absent "${home_question_log}" \
        'Relative HOME incorrectly exposed a diagnostic-log action.'
    assert_mock_result_absent "${home_text_info_log}" \
        'Relative HOME incorrectly exposed a diagnostic-log action.'

    # TMPDIR is an inherited path input. A relative value must not redirect
    # private Zenity captures into the launcher's current working directory.
    mktemp_probe_bin="${TEST_ROOT}/relative-tmpdir-bin"
    mktemp_probe_log="${TEST_ROOT}/relative-tmpdir-mktemp.bin"
    relative_tmp_cwd="${TEST_ROOT}/relative-tmpdir-cwd"
    relative_tmp_dir="${relative_tmp_cwd}/relative-tmp"
    real_mktemp=$(command -v mktemp) \
        || fail 'Unable to resolve the real mktemp for TMPDIR coverage.'
    mkdir -p -- "${mktemp_probe_bin}" "${relative_tmp_dir}"
    cat >"${mktemp_probe_bin}/mktemp" <<'EOF_RELATIVE_TMPDIR_MKTEMP'
#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : mktemp
# Purpose     : Record GUI temporary-directory routing for integration tests.
# ==============================================================================

set -euo pipefail

: "${MOCK_MKTEMP_ARGUMENT_LOG:?}"
: "${MOCK_REAL_MKTEMP:?}"
printf '%s\0' "$@" >>"${MOCK_MKTEMP_ARGUMENT_LOG}"
exec "${MOCK_REAL_MKTEMP}" "$@"
EOF_RELATIVE_TMPDIR_MKTEMP
    chmod 0755 -- "${mktemp_probe_bin}/mktemp"
    : >"${mktemp_probe_log}"
    original_directory=${PWD}
    # shellcheck disable=SC2164 # The mock entry point runs these scenarios under errexit.
    cd -- "${relative_tmp_cwd}"
    # A creation followed by cleanup still changes the private fixture directory mtime.
    touch -m -d @1 -- "${relative_tmp_dir}" || test_error 'Unable to initialize the TMPDIR fixture timestamp.'
    prepare_argument_log 'relative-tmpdir-fallback'
    assert_status 0 'relative TMPDIR falls back outside the launcher cwd' \
        env PATH="${mktemp_probe_bin}:${PATH}" \
        TMPDIR='relative-tmp' \
        MOCK_REAL_MKTEMP="${real_mktemp}" \
        MOCK_MKTEMP_ARGUMENT_LOG="${mktemp_probe_log}" \
        MOCK_ZENITY_ENTRY_STATUS=1 \
        "${GUI_UNDER_TEST}"
    # shellcheck disable=SC2164 # The mock entry point runs these scenarios under errexit.
    cd -- "${original_directory}"
    read_arguments "${mktemp_probe_log}" mktemp_probe_arguments
    assert_array_contains mktemp_probe_arguments "--tmpdir=${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}" \
        'relative TMPDIR absolute fallback'
    assert_array_not_contains mktemp_probe_arguments '--tmpdir=relative-tmp' \
        'relative TMPDIR is never passed to mktemp'
    tmpdir_mtime=$(LC_ALL=C stat -c '%Y' -- "${relative_tmp_dir}") \
        || test_error 'Unable to inspect the private TMPDIR fixture directory.'
    assert_equals '1' "${tmpdir_mtime}" \
        'relative TMPDIR receives no transient entry'
    assert_directory_empty "${relative_tmp_dir}" \
        'relative TMPDIR launcher directory'

    # An absolute TMPDIR remains unsafe when any physical ancestor grants
    # shared writes without sticky-bit rename protection.
    unsafe_tmp_parent="${TEST_ROOT}/unsafe-tmpdir-parent"
    unsafe_tmp_dir="${unsafe_tmp_parent}/private-tmp"
    mkdir -p -- "${unsafe_tmp_dir}"
    chmod 0777 -- "${unsafe_tmp_parent}"
    chmod 0700 -- "${unsafe_tmp_dir}"
    : >"${mktemp_probe_log}"
    touch -m -d @1 -- "${unsafe_tmp_dir}" || test_error 'Unable to initialize the TMPDIR fixture timestamp.'
    prepare_argument_log 'unsafe-tmpdir-fallback'
    assert_status 0 'non-sticky shared TMPDIR falls back to safe /tmp' \
        env PATH="${mktemp_probe_bin}:${PATH}" \
        TMPDIR="${unsafe_tmp_dir}" \
        MOCK_REAL_MKTEMP="${real_mktemp}" \
        MOCK_MKTEMP_ARGUMENT_LOG="${mktemp_probe_log}" \
        MOCK_ZENITY_ENTRY_STATUS=1 \
        "${GUI_UNDER_TEST}"
    read_arguments "${mktemp_probe_log}" mktemp_probe_arguments
    assert_array_contains mktemp_probe_arguments "--tmpdir=${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}" \
        'unsafe TMPDIR safe fallback'
    assert_array_not_contains mktemp_probe_arguments \
        "--tmpdir=${unsafe_tmp_dir}" \
        'unsafe TMPDIR is never passed to mktemp'
    tmpdir_mtime=$(LC_ALL=C stat -c '%Y' -- "${unsafe_tmp_dir}") \
        || test_error 'Unable to inspect the private TMPDIR fixture directory.'
    assert_equals '1' "${tmpdir_mtime}" \
        'unsafe TMPDIR receives no transient entry'
    assert_directory_empty "${unsafe_tmp_dir}" \
        'unsafe TMPDIR receives no private GUI state'

    sticky_tmp_dir="${TEST_ROOT}/sticky-tmpdir"
    mkdir -p -- "${sticky_tmp_dir}"
    chmod 1777 -- "${sticky_tmp_dir}"
    : >"${mktemp_probe_log}"
    touch -m -d @1 -- "${sticky_tmp_dir}" || test_error 'Unable to initialize the TMPDIR fixture timestamp.'
    prepare_argument_log 'sticky-tmpdir-accepted'
    assert_status 0 'private local root takes precedence over sticky TMPDIR' \
        env PATH="${mktemp_probe_bin}:${PATH}" \
        TMPDIR="${sticky_tmp_dir}" \
        MOCK_REAL_MKTEMP="${real_mktemp}" \
        MOCK_MKTEMP_ARGUMENT_LOG="${mktemp_probe_log}" \
        MOCK_ZENITY_ENTRY_STATUS=1 \
        "${GUI_UNDER_TEST}"
    read_arguments "${mktemp_probe_log}" mktemp_probe_arguments
    assert_array_not_contains mktemp_probe_arguments \
        "--tmpdir=${sticky_tmp_dir}" \
        'TMPDIR is not used as an unqualified private metadata root'
    tmpdir_mtime=$(LC_ALL=C stat -c '%Y' -- "${sticky_tmp_dir}") \
        || test_error 'Unable to inspect the private TMPDIR fixture directory.'
    assert_equals '1' "${tmpdir_mtime}" \
        'sticky TMPDIR receives no transient entry'
    assert_directory_empty "${sticky_tmp_dir}" \
        'sticky TMPDIR private state is cleaned'

    # Unsafe absolute XDG roots fall back to independently validated HOME
    # roots and never receive configuration, logs, or staging paths.
    unsafe_xdg_parent="${TEST_ROOT}/unsafe-xdg-parent"
    unsafe_xdg_config="${unsafe_xdg_parent}/config"
    unsafe_xdg_state="${unsafe_xdg_parent}/state"
    mkdir -p -- "${unsafe_xdg_parent}"
    chmod 0777 -- "${unsafe_xdg_parent}"
    rm -rf -- "${unsafe_xdg_config}" "${unsafe_xdg_state}"
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    prepare_argument_log 'unsafe-xdg-home-fallback'
    assert_status 0 'unsafe XDG roots fall back to safe HOME roots' \
        env XDG_CONFIG_HOME="${unsafe_xdg_config}" \
        XDG_STATE_HOME="${unsafe_xdg_state}" \
        MOCK_USE_DEFAULT_PROFILE=1 \
        "${GUI_UNDER_TEST}"
    [[ ! -e ${unsafe_xdg_config} && ! -e ${unsafe_xdg_state} ]] \
        || fail 'Unsafe XDG roots received private application state.'
    assert_file_has_line \
        "${HOME}/.config/yt-dlp-aria2-downloader/gui.conf" \
        "output_dir=${OUTPUT_DIR}" \
        'unsafe XDG roots use the safe HOME configuration fallback'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    # A fallback under HOME is not an escape hatch: when its existing parent
    # is shared and non-sticky, startup fails before creating private state.
    unsafe_home_parent="${TEST_ROOT}/unsafe-home-parent"
    unsafe_home_path="${unsafe_home_parent}/home"
    unsafe_home_error_capture="${TEST_ROOT}/unsafe-home-error.txt"
    mkdir -p -- "${unsafe_home_parent}"
    chmod 0777 -- "${unsafe_home_parent}"
    rm -rf -- "${unsafe_home_path}"
    rm -f -- "${unsafe_home_error_capture}"
    prepare_argument_log 'unsafe-home-fallback-refused'
    assert_status 1 'unsafe HOME fallback fails closed' \
        env HOME="${unsafe_home_path}" \
        XDG_CONFIG_HOME='relative-config-home' \
        XDG_STATE_HOME='relative-state-home' \
        MOCK_ERROR_CAPTURE="${unsafe_home_error_capture}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${unsafe_home_error_capture}" \
        'No safe application configuration directory is available.' \
        'unsafe HOME fallback diagnostic'
    [[ ! -e ${unsafe_home_path} ]] \
        || fail 'Unsafe HOME fallback created private application state.'

    blocked_state_home="${TEST_ROOT}/blocked-state-home"
    : >"${blocked_state_home}"
    state_error_capture="${TEST_ROOT}/state-init-error.txt"
    prepare_argument_log 'state-directory-error'
    assert_status 1 'state-directory creation failure is reported in the GUI' \
        env XDG_STATE_HOME="${blocked_state_home}" \
        MOCK_USE_DEFAULT_PROFILE=1 \
        MOCK_ERROR_CAPTURE="${state_error_capture}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${state_error_capture}" \
        'Unable to create the application state directory.' \
        'state-directory GUI diagnostic'

    hostile_state_home="${TEST_ROOT}/hostile-state-home"
    hostile_state_target="${TEST_ROOT}/hostile-state-target"
    hostile_old_log="${hostile_state_target}/download-hostile-old.log"
    hostile_error_capture="${TEST_ROOT}/hostile-state-error.txt"
    hostile_question_log="${TEST_ROOT}/hostile-state-question.bin"
    hostile_text_info_log="${TEST_ROOT}/hostile-state-text-info.bin"
    mkdir -p -- "${hostile_state_home}" "${hostile_state_target}"
    chmod 700 -- "${hostile_state_home}" "${hostile_state_target}"
    printf '%s\n' 'preserve hostile-state target' >"${hostile_old_log}"
    chmod 600 -- "${hostile_old_log}"
    LC_ALL=C touch -d '16 days ago' -- "${hostile_old_log}"
    hostile_mtime=$(LC_ALL=C stat -c '%Y' -- "${hostile_old_log}") \
        || test_error 'Cannot record the hostile-state log timestamp.'
    [[ ${hostile_mtime} =~ ^[0-9]+$ ]] || test_error 'Invalid hostile-state log timestamp.'
    exec {hostile_fd}<"${hostile_old_log}" || test_error 'Cannot hold the hostile-state log.'
    ln -s -- "${hostile_state_target}" \
        "${hostile_state_home}/yt-dlp-aria2-downloader"
    rm -f -- "${hostile_error_capture}" "${hostile_question_log}" \
        "${hostile_text_info_log}"
    prepare_argument_log 'hostile-state-directory'
    assert_status 1 'symbolic-link state directory is rejected before pruning' \
        env XDG_STATE_HOME="${hostile_state_home}" \
        MOCK_ERROR_CAPTURE="${hostile_error_capture}" \
        MOCK_QUESTION_ARGS_LOG="${hostile_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${hostile_text_info_log}" \
        "${GUI_UNDER_TEST}" {hostile_fd}<&-
    assert_file_contains "${hostile_error_capture}" \
        'The application state path must not be a symbolic link.' \
        'hostile state-directory diagnostic'
    assert_link_target "${hostile_state_home}/yt-dlp-aria2-downloader" "${hostile_state_target}" \
        'hostile state-directory link'
    assert_mock_preserved_media "${hostile_old_log}" "${hostile_fd}" 'preserve hostile-state target' \
        'hostile state-directory log'
    exec {hostile_fd}<&- || test_error 'Cannot close the hostile-state log.'
    assert_path_mode "${hostile_old_log}" 600 'hostile state-directory log permissions'
    hostile_after=$(LC_ALL=C stat -c '%Y' -- "${hostile_old_log}") \
        || test_error 'Cannot inspect the hostile-state log timestamp.'
    assert_equals "${hostile_mtime}" "${hostile_after}" 'hostile state-directory log timestamp'
    hostile_count=$(count_retained_log_entries "${hostile_state_target}" published) \
        || test_error 'Cannot inspect the hostile-state log directory.'
    assert_equals 1 "${hostile_count}" 'hostile state-directory published log count'
    assert_mock_result_absent "${hostile_question_log}" \
        'Hostile state-directory rejection exposed a diagnostic-log action.'
    assert_mock_result_absent "${hostile_text_info_log}" \
        'Hostile state-directory rejection exposed a diagnostic-log action.'
    assert_no_retained_log_staging "${hostile_state_target}" \
        'hostile state-directory rejection'
}

test_mock_gui_input_validation() {
    local entry_attempt_marker error_capture logs_after logs_before
    local question_log text_info_log

    # Trivial input validation has no session diagnostic and must not invent one.
    entry_attempt_marker="${TEST_ROOT}/invalid-url-entry-attempted"
    error_capture="${TEST_ROOT}/invalid-url-error.txt"
    question_log="${TEST_ROOT}/invalid-url-question.bin"
    text_info_log="${TEST_ROOT}/invalid-url-text-info.bin"
    rm -f -- "${entry_attempt_marker}" "${error_capture}" \
        "${question_log}" "${text_info_log}"
    logs_before=$(count_logs)
    prepare_argument_log 'invalid-url-without-diagnostic'
    assert_status 0 'invalid URL remains a simple input error before cancellation' \
        env MOCK_INVALID_URL_THEN_CANCEL=1 \
        MOCK_ENTRY_ATTEMPT_MARKER="${entry_attempt_marker}" \
        MOCK_ERROR_CAPTURE="${error_capture}" \
        MOCK_QUESTION_ARGS_LOG="${question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${error_capture}" \
        'The URL must start with http:// or https://.' \
        'invalid URL input diagnostic'
    logs_after=$(count_logs)
    assert_equals "${logs_before}" "${logs_after}" \
        'trivial URL validation creates no retained log'
    assert_mock_result_absent "${question_log}" \
        'Trivial URL validation incorrectly offered View log.'
    assert_mock_result_absent "${text_info_log}" \
        'Trivial URL validation incorrectly opened a log viewer.'
}

test_mock_gui_arte_selection() {
    python3 -I -B - "${PROJECT_DIR}/src" "${TEST_ROOT}" <<'PY_ARTE_SELECTION'
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import TypedDict

project = Path(sys.argv[1])
source = (project / 'download-video-gui.sh').read_text(encoding='utf-8')
entrypoint = 'main "$@"\n'
if not source.endswith(entrypoint):
    raise AssertionError('GUI entrypoint changed')


class FixtureCatalogue(TypedDict):
    """Public test data, including the deliberately invalid integer subtitle ID."""

    version: int
    id: str
    policy: str
    audio: list[dict[str, str | bool]]
    subtitles: list[dict[str, str | bool | int]]


catalogue: FixtureCatalogue = {
    'version': 1, 'id': 'a' * 64, 'policy': 'ordinary-tracks-v2',
    'audio': [
        {'id': 'ja', 'label': 'Japanese — original', 'language': 'ja', 'role': 'main', 'original': True},
        {'id': 'fr', 'label': 'French', 'language': 'fr', 'role': 'main', 'original': False},
        {'id': 'de', 'label': 'German', 'language': 'de', 'role': 'main', 'original': False},
    ],
    'subtitles': [
        {'id': language + suffix, 'label': language + ' — ' + role,
         'language': language, 'role': role, 'forced': role == 'forced'}
        for language in ('fr', 'de') for suffix, role in (('', 'full'), ('-forced', 'forced'))
    ],
}
zenity_source = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

root = Path(os.environ['ARTE_GUI_CASE'])
config = json.loads((root / 'case.json').read_text(encoding='utf-8'))
args = sys.argv[1:]
with (root / 'dialogs.jsonl').open('a', encoding='utf-8') as output:
    output.write(json.dumps(args) + '\n')
text = next((x[7:] for x in args if x.startswith('--text=')), '')
if '--progress' in args:
    with (root / 'analysis-progress').open('xb') as receipt:
        if config.get('cancel') == 'analysis':
            receipt.write(b'cancel\n')
            sys.exit(1)
        for line in sys.stdin.buffer:
            receipt.write(line)
            receipt.flush()
            if line == b'100\n':
                break
    sys.exit(0)
elif '--checklist' in args and text.startswith('Audio tracks:'):
    stage = 'audio'
elif '--checklist' in args and text.startswith('Subtitles:'):
    stage = 'subtitles'
else:
    raise AssertionError('unexpected extra track dialog')
if '--radiolist' in args or '--question' in args or any(x.startswith('--extra-button') for x in args):
    raise AssertionError('track selection added modes, summary or extra buttons')
width = 800 if stage == 'audio' else 820
options = [
    '--list', '--checklist', '--title=Track selection', '--text=' + text,
    '--column=Select', '--column=ID', '--column=' + stage.title(), '--hide-column=2',
    '--print-column=2', '--separator=|', '--ok-label=Continue', '--cancel-label=Cancel',
    f'--width={width}', '--height=520',
]
cells = args[len(options):]
if args[:len(options)] != options or not cells or len(cells) % 3:
    raise AssertionError(f'{stage} checklist arguments changed')
target = Path(os.environ.get('ARTE_GUI_ACTIVE_SELECTION', str(root / 'session' / 'selection.json')))
try:
    target.lstat()
except FileNotFoundError:
    pass
else:
    raise AssertionError('engine released before the second checklist was accepted')
state = root / 'session' / 'arte-selection-confirmation.json'
selection = json.loads(state.read_bytes())
counts_path = root / 'counts.json'
counts = json.loads(counts_path.read_bytes()) if counts_path.exists() else {}
occurrence = counts.get(stage, 0)
counts[stage] = occurrence + 1
counts_path.write_text(json.dumps(counts), encoding='utf-8')
# GTK's highlighted row does not belong to the checkbox result. Only TRUE
# rows are checked; a highlight-only control must preserve this exact output.
selected = [args[index + 1] for index, value in enumerate(args[:-2]) if value == 'TRUE']
answer = config.get(stage, '|'.join(selected))
if isinstance(answer, list):
    answer = answer[min(occurrence, len(answer) - 1)]
cancel = config.get('cancel')
if cancel == stage or cancel == {'stage': stage, 'occurrence': occurrence + 1}:
    answer, status = None, 1
else:
    print(answer, flush=True)
    status = config.get('statuses', {}).get(stage, 0)
    if isinstance(status, list):
        status = status[min(occurrence, len(status) - 1)]
# An unhandled exception also exits with 1. Only a completed action can
# establish cancellation, including a retry after a conflicting choice.
with (root / 'states.jsonl').open('a', encoding='utf-8') as output:
    output.write(json.dumps({'stage': stage, 'selection': selection, 'occurrence': occurrence + 1,
                             'answer': answer, 'status': status}) + '\n')
sys.exit(status)
'''
fixture = r'''
# shellcheck source=download-video-gui.sh
source "$1"
APP_DIALOG_TITLE='Track selection'
TEMP_DIR="$2/session"
RUNTIME_TMPDIR="$2"
SCRIPT_DIR="$3"
ARTE_CATALOG_FILE="${TEMP_DIR}/catalogue.json"
ARTE_SELECTION_FILE="${TEMP_DIR}/selection.json"
LOG_FILE="${TEMP_DIR}/live.log"
export ARTE_GUI_ACTIVE_SELECTION="${ARTE_SELECTION_FILE}"
wait_for_arte_catalogue() { :; }
# A mock traceback after recording the action must not look like Cancel.
trap 'if [[ -n ${ZENITY_ERROR:-} ]]; then echo "Unexpected Zenity diagnostic" >&2; fi' EXIT
show_error() { printf '%s\n' "$1" >&2; }
show_error_with_log() { printf '%s\n' "$1" "$2" >&2; }
select_arte_tracks
if [[ -f "$2/second-catalogue.json" ]]; then
    ARTE_CATALOG_FILE="$2/second-catalogue.json"
    ARTE_SELECTION_FILE="${TEMP_DIR}/second-selection.json"
    export ARTE_GUI_ACTIVE_SELECTION="${ARTE_SELECTION_FILE}"
    select_arte_tracks
fi
'''
with tempfile.TemporaryDirectory(prefix='arte-gui-', dir=sys.argv[2]) as temporary:
    root = Path(temporary)
    functions = root / 'functions.sh'
    # The validator reports the same error on failed input and on invalid IDs.
    # Observe the bytes only after its own read succeeds in this private copy.
    READ_CHOICE = '        answer = read_private(sys.argv[5])\n'
    if source.count(READ_CHOICE) != 1:
        raise AssertionError('track choice read changed')
    source = source.replace(READ_CHOICE, READ_CHOICE + '''
        if kind == os.environ.get('ARTE_GUI_PROBE'):
            import hashlib
            print('Choice read:', hashlib.sha256(answer.encode('utf-8')).hexdigest(), file=sys.stderr)
''')
    signals = (project / 'private-process-signals.sh').read_text(encoding='utf-8')
    functions.write_text(source[:-len(entrypoint)] + signals, encoding='utf-8')
    binary = root / 'bin'
    binary.mkdir()
    zenity = binary / 'zenity'
    zenity.write_text(zenity_source, encoding='utf-8')
    zenity.chmod(0o700)

    none_id = '__no_subtitles__'

    def checklist(args):
        return {args[index + 1]: (value == 'TRUE', args[index + 2])
                for index, value in enumerate(args[:-2]) if value in ('TRUE', 'FALSE')}

    def verify_actions(case_id, settings, requests, receipts, exit_code):
        """Check completed actions independently of dialog creation and Bash status."""
        count = len(requests)
        stages = {0: (), 1: ('audio',), 2: ('audio', 'subtitles'),
                  3: ('audio', 'subtitles', 'subtitles'), 4: ('audio', 'subtitles') * 2}[count]
        if len(receipts) != count:
            raise AssertionError(case_id + ': missing action or unexpected receipt')
        for index, (stage, args, action) in enumerate(zip(stages, requests, receipts, strict=True)):
            occurrence = stages[:index + 1].count(stage)
            status = {130: 1, 1: 5}.get(exit_code, 0) if index + 1 == count else 0
            if (action['stage'], action['occurrence'], action['status']) != (
                    stage, occurrence, status):
                raise AssertionError(case_id + ': wrong dialog verdict')
            response = settings.get(stage)
            if isinstance(response, list):
                response = response[occurrence - 1]
            if status == 1 and 'cancel' in settings:
                response = None
            elif response is None:
                rows = checklist(args)
                response = '|'.join(key for key, (checked, _) in rows.items() if checked)
            if action['answer'] != response:
                raise AssertionError(case_id + ': wrong dialog response')

    def verify_refusal(case_id, exit_code, stderr, directory, choice):
        """Distinguish a deliberate refusal from another failure with the same exit code."""
        lines = []
        if exit_code == 1:
            lines = ['The track selection dialog failed.']
        elif exit_code == 73:
            draft = directory / 'arte-selection-draft.json'
            failed, diagnostic = {
                'log-open': ('live.log', 'Unable to open the private track selection log.'),
                'draft-move': ('arte-selection-confirmation.json', 'Unable to save the private track selection.'),
            }[case_id]
            # The shell and mv may localize their diagnostics. Identify the
            # operation by the actual path and verify the selector's output.
            detail, _, stderr = stderr.partition('\n')
            path = directory / failed
            if not path.is_dir() or not re.search(re.escape(str(path)) + r'(?![\w./-])', detail):
                raise AssertionError(case_id + ': missing filesystem refusal')
            if case_id == 'draft-move':
                proposal = json.loads(draft.read_bytes())
                if proposal != {
                    'version': 2, 'catalogue_id': catalogue['id'], 'messages': [],
                    'audio_mode': 'auto', 'audio': ['ja'], 'default_audio': 'ja',
                    'subtitle_mode': 'auto', 'subtitles': ['fr'], 'default_subtitle': 'fr',
                }:
                    raise AssertionError(case_id + ': missing valid recommendation')
            else:
                verify_handoff(case_id, draft, exit_code)
            lines = [diagnostic]
        elif exit_code == 65:
            if case_id == 'rows-full':
                lines = ['Error: invalid track catalogue or selection; analyze the programme again.',
                         'The track catalogue is invalid. Analyze the programme again.']
            elif case_id == 'empty-audio':
                lines = ['Select at least one audio track.']
            elif case_id.startswith(('invalid-public-', 'excluded-audio-')) or case_id == 'obsolete-policy':
                if case_id == 'obsolete-policy':
                    reason = 'Catalogue is obsolete or invalid; analyse the URL again'
                elif case_id.startswith(('invalid-public-role-', 'excluded-audio-')):
                    reason = 'An accessibility track is forbidden by engine policy; analyse and select again'
                else:
                    reason = 'Catalogue has invalid track identifiers'
                diagnostic = f'[TRACK_SELECTION] {reason}\n'.encode('utf-8')
                if (directory / 'live.log').read_bytes() != diagnostic:
                    raise AssertionError(case_id + ': wrong private catalogue refusal')
                lines = ['Track selection failed',
                         'Unable to prepare the track selection. Check available tracks '
                         'and private storage, then analyze the programme again.']
            else:
                kind = 'audio' if case_id.startswith('invalid-audio-') else 'subtitle'
                digest = hashlib.sha256(choice.encode('utf-8')).hexdigest()
                if not stderr.startswith(f'Choice read: {digest}\n'):
                    raise AssertionError(case_id + ': missing or invalid validation evidence')
                stderr = stderr.split('\n', 1)[1]
                lines = ['Error: invalid track catalogue or selection; analyze the programme again.',
                         f'Choose available {kind} tracks without duplicate entries.']
        if stderr.splitlines() != lines:
            raise AssertionError(case_id + ': unexpected refusal diagnostic')

    def verify_handoff(case_id, path, exit_code):
        """Only success may leave a regular handoff in this private, quiescent directory."""
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if exit_code == 0:
                raise AssertionError(case_id + ': missing selection path') from None
        else:
            if exit_code != 0 or not stat.S_ISREG(mode):
                raise AssertionError(case_id + ': unexpected selection path')

    def run(name, config, expected, data=None, second_data=None, count=2):
        """Drive one private catalogue case and return its verified selection and dialogs."""
        case = root / name
        case.mkdir(mode=0o700)
        session = case / 'session'
        session.mkdir(mode=0o700)
        if name == 'rows-full':
            (session / 'arte-rows').symlink_to('/dev/full')
        elif name == 'draft-move':
            (session / 'arte-selection-confirmation.json').mkdir(mode=0o700)
        elif name == 'log-open':
            (session / 'live.log').mkdir(mode=0o700)
        payload = session / 'catalogue.json'
        payload.write_text(json.dumps(data if data is not None else catalogue), encoding='utf-8')
        payload.chmod(0o600)
        if second_data is not None:
            second = case / 'second-catalogue.json'
            second.write_text(json.dumps(second_data), encoding='utf-8')
            second.chmod(0o600)
        (case / 'case.json').write_text(json.dumps(config), encoding='utf-8')
        dialogs_path = case / 'dialogs.jsonl'
        states_path = case / 'states.jsonl'
        for path in (dialogs_path, states_path):
            path.touch(mode=0o600, exist_ok=False)
        environment = os.environ.copy()
        probe = 'audio' if name.startswith('invalid-audio-') else (
            'subtitles' if name.startswith('invalid-subtitles-') else '')
        environment['ARTE_GUI_PROBE'] = probe
        environment.update(PATH=str(binary) + os.pathsep + environment['PATH'],
                           ARTE_GUI_CASE=str(case))
        result = subprocess.run(
            ['bash', '-c', fixture, 'bash', str(functions), str(case), str(project)],
            env=environment, encoding='utf-8', stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=20, check=False)
        if result.returncode != expected:
            raise AssertionError(f'{name}: expected {expected}, got {result.returncode}')
        if (expected == 73 or name == 'rows-full') and result.stdout:
            raise AssertionError(name + ': unexpected output on storage failure')
        confirmed = session / ('second-selection.json' if second_data is not None else 'selection.json')
        verify_handoff(name, confirmed, expected)
        dialogs = [json.loads(x) for x in dialogs_path.read_bytes().splitlines()]
        states = [json.loads(x) for x in states_path.read_bytes().splitlines()]
        if len(dialogs) != count:
            raise AssertionError((name, 'unexpected track dialog count', len(dialogs), count))
        verify_actions(name, config, dialogs, states, expected)
        if expected != 0:
            verify_refusal(name, expected, result.stderr, session, config.get(probe))
        for args in dialogs:
            assert '--checklist' in args and '--radiolist' not in args and '--question' not in args, name
            assert not any(x.startswith('--extra-button') for x in args), name
            if any('hearing_impaired' in x or 'de-acc' in x or 'confort' in x for x in args):
                raise AssertionError(name + ': excluded track appeared in a dialog')
            if any(any(token in x for token in ('ARTE', 'metadata', 'verification pending', 'possible duplicate')) for x in args):
                raise AssertionError(name + ': track choices expose technical diagnostics')
        subtitle_dialogs = [args for args in dialogs if '--column=Subtitles' in args]
        for args in subtitle_dialogs:
            keys = list(checklist(args))
            assert keys[0] == none_id and checklist(args)[none_id][1] == 'No subtitles', name
        selected = json.loads(confirmed.read_bytes()) if expected == 0 else None
        if selected is not None:
            assert none_id not in selected['subtitles'], name
            assert selected['audio_mode'] == 'custom' and selected['subtitle_mode'] in ('none', 'custom'), name
        return selected, dialogs, states

    run('rows-full', {}, 65, count=0)
    run('draft-move', {}, 73, count=0)
    run('log-open', {}, 73, count=0)
    selected, dialogs, states = run('initial-vo-french', {}, 0)
    assert states[0]['selection']['audio_mode'] == 'auto'
    assert states[0]['selection']['audio'] == ['ja'] and states[0]['selection']['subtitles'] == ['fr']
    assert selected['audio'] == ['ja'] and selected['subtitles'] == ['fr']
    assert selected['default_audio'] == 'ja' and selected['default_subtitle'] == 'fr'
    assert checklist(dialogs[1])['fr'] == (True, 'fr — full (default)')
    assert checklist(dialogs[1])[none_id][0] is False

    # Each transition reaches the subtitle screen with a fresh recommendation
    # for the accepted audio, not the initial programme-wide recommendation.
    french_original = copy.deepcopy(catalogue)
    for track in french_original['audio']:
        track['original'] = track['language'] == 'fr'
    unknown = copy.deepcopy(catalogue)
    for track in unknown['audio']:
        track['original'] = False
        track['label'] = track['language']
    forced_only = copy.deepcopy(catalogue)
    forced_only['subtitles'] = [x for x in forced_only['subtitles'] if x['role'] == 'forced']
    language_cases = {}
    for lang in ('und', 'mul'):
        value = copy.deepcopy(catalogue)
        value['audio'] = [{'id': lang, 'label': 'Unidentified audio', 'language': lang,
                           'role': 'main', 'original': True, 'language_reliable': False}]
        language_cases[lang] = value
    contradictory = copy.deepcopy(catalogue)
    contradictory['audio'][0]['language_reliable'] = False
    transitions = [
        ('ja-to-fr', catalogue, 'fr', 'fr', []),
        ('ja-to-de', catalogue, 'de', 'de', ['fr']),
        ('multi-with-vo', catalogue, 'fr|ja', 'ja', ['fr']),
        ('multi-without-vo', catalogue, 'de|fr', 'fr', []),
        ('french-vo-to-foreign', french_original, 'ja', 'ja', ['fr']),
        ('french-vo-to-french', french_original, 'fr', 'fr', []),
        ('unknown-original-french', unknown, 'fr', 'fr', []),
        ('unknown-language', language_cases['und'], 'und', 'und', []),
        ('multiple-languages', language_cases['mul'], 'mul', 'mul', []),
        ('contradictory-language', contradictory, 'ja', 'ja', []),
        ('full-translation-absent', forced_only, 'ja', 'ja', []),
    ]
    for name, data, audio, default, subtitles in transitions:
        selected, dialogs, states = run(name, {'audio': audio}, 0, data)
        seed = states[1]['selection']
        assert seed['default_audio'] == default and seed['subtitles'] == subtitles, (name, seed)
        assert selected['audio'] == audio.split('|'), (name, selected)
        assert selected['default_audio'] == default and selected['subtitles'] == subtitles, (name, selected)
        checks = checklist(dialogs[1])
        assert checks[none_id][0] == (not subtitles), name
        if not subtitles:
            assert all('(default)' not in label for checked, label in checks.values()), name
        else:
            assert checks['fr'][0] and '(default)' in checks['fr'][1], name

    # Two originals and two full French translations require separate notices.
    ambiguous = copy.deepcopy(catalogue)
    ambiguous['audio'] = [dict(track, original=True) for track in catalogue['audio'] if track['id'] != 'fr']
    ambiguous['subtitles'] = [dict(catalogue['subtitles'][0], id=key) for key in ('fr', 'fr-two')]
    selected, dialogs, states = run('ambiguous-recommendations', {}, 0, ambiguous)
    assert states[0]['selection']['messages'] == ['original_audio_ambiguous', 'french_full_ambiguous']
    assert states[1]['selection']['messages'] == ['french_full_ambiguous']
    assert checklist(dialogs[1])[none_id][0] and selected['subtitles'] == []
    assert selected['subtitle_mode'] == 'none' and selected['default_subtitle'] is None

    prior_default = copy.deepcopy(unknown)
    prior_default['audio'] = [x for x in prior_default['audio'] if x['language'] != 'fr']
    prior_default['audio'][1]['default'] = True
    selected, _, states = run('preserve-previous-audio-default', {'audio': 'ja|de'}, 0, prior_default)
    assert states[0]['selection']['default_audio'] == 'de' and selected['default_audio'] == 'de'
    selected, _, _ = run('all-tracks-checkboxes', {'audio': 'ja|fr|de', 'subtitles': 'fr|fr-forced|de|de-forced'}, 0)
    assert len(selected['audio']) == 3 and len(selected['subtitles']) == 4 and selected['default_audio'] == 'ja'
    selected, _, _ = run('explicit-no-subtitles', {'subtitles': none_id}, 0)
    assert selected['subtitle_mode'] == 'none' and selected['subtitles'] == [] and selected['default_subtitle'] is None
    selected, _, _ = run('empty-subtitles', {'subtitles': ''}, 0)
    assert selected['subtitle_mode'] == 'none' and selected['subtitles'] == []
    selected, _, _ = run('explicit-subtitles-after-none-default', {'audio': 'fr', 'subtitles': 'de'}, 0)
    assert selected['audio'] == ['fr'] and selected['subtitles'] == ['de'], 'explicit subtitles were replaced by automatic None'
    no_subtitles = copy.deepcopy(catalogue)
    no_subtitles['subtitles'] = []
    selected, dialogs, _ = run('no-subtitles-available', {}, 0, no_subtitles)
    assert list(checklist(dialogs[1])) == [none_id] and selected['subtitles'] == []
    selected, dialogs, _ = run('highlight-no-subtitles-only', {'highlight': none_id}, 0)
    assert selected['subtitles'] == ['fr'] and checklist(dialogs[1])[none_id][0] is False

    for name, audio, conflicting, resolved, expected_subtitles in (
        ('conflict-initial-full', 'ja', none_id + '|fr', none_id, []),
        ('conflict-initial-none', 'fr', none_id + '|de', 'de', ['de']),
        ('conflict-change-translation', 'ja', none_id + '|de', 'de', ['de']),
    ):
        selected, dialogs, _ = run(name, {'audio': audio, 'subtitles': [conflicting, resolved]}, 0, count=3)
        retried = checklist(dialogs[2])
        assert {key for key, (checked, label) in retried.items() if checked} == set(conflicting.split('|'))
        assert all('(default)' not in label for checked, label in retried.values()), name
        assert any('not both' in x for x in dialogs[2]), name
        assert selected['subtitles'] == expected_subtitles, name
    # The first full track differs from the original recommendation.
    # Clearing a conflict must agree with the same direct checklist.
    german_first = copy.deepcopy(catalogue)
    german_first['subtitles'] = [catalogue['subtitles'][2], catalogue['subtitles'][0]]
    direct, _, _ = run('direct-both', {'audio': 'de', 'subtitles': 'de|fr'}, 0, german_first)
    retried_selection, _, _ = run('retry-both', {
        'audio': 'de', 'subtitles': [none_id + '|de|fr', 'de|fr']}, 0, german_first, count=3)
    assert direct['default_subtitle'] == 'fr' and set(direct['subtitles']) == {'de', 'fr'}
    assert retried_selection == direct, 'resolving a conflict changed the default subtitle'
    run('conflict-then-cancel', {'subtitles': none_id + '|fr',
        'cancel': {'stage': 'subtitles', 'occurrence': 2}}, 130, count=3)
    run('cancel-audio', {'cancel': 'audio'}, 130, count=1)
    run('cancel-subtitles', {'cancel': 'subtitles'}, 130)
    run('empty-audio', {'audio': ''}, 65, count=1)
    for answer in ('ja|ja', 'ja|', 'ja||fr', 'ko', none_id, 'ja;echo bad', 'x' * 4097):
        run('invalid-audio-' + str(len(list(root.iterdir()))), {'audio': answer}, 65, count=1)
    for answer in ('de-acc', none_id + '|de-acc', 'fr|fr', none_id + '|' + none_id,
                   'fr|', 'fr||' + none_id, 'fr;echo bad', 'x' * 4097):
        run('invalid-subtitles-' + str(len(list(root.iterdir()))), {'subtitles': answer}, 65)
    run('cancel-status-one-label', {'audio': 'Use automatic choice', 'statuses': {'audio': 1}}, 130, count=1)
    run('audio-error-status', {'statuses': {'audio': 5}}, 1, count=1)
    run('subtitles-error-status', {'statuses': {'subtitles': 5}}, 1)
    second = copy.deepcopy(catalogue)
    second['id'] = 'b' * 64
    selected, _, states = run('new-url-reset', {'audio': ['fr', 'ja'],
        'subtitles': [none_id, 'fr']}, 0, second_data=second, count=4)
    restarted = [item['selection'] for item in states if item['stage'] == 'audio'][1]
    assert restarted['audio_mode'] == 'auto' and restarted['subtitle_mode'] == 'auto'
    assert restarted['audio'] == ['ja'] and restarted['subtitles'] == ['fr']
    assert selected['catalogue_id'] == 'b' * 64 and selected['subtitles'] == ['fr']
    for field, value in (('id', none_id), ('id', 42), ('role', 'hearing_impaired')):
        injected = copy.deepcopy(catalogue)
        injected['subtitles'][0][field] = value
        run('invalid-public-' + field + '-' + str(value), {}, 65, injected, count=0)

    for field, value in (('role', 'description'), ('role', 'audio_comfort'), ('label', 'Deutsch (Hörfilm)')):
        injected = copy.deepcopy(catalogue)
        injected['audio'][0][field] = value
        run('excluded-audio-' + field + '-' + str(value), {}, 65, injected, count=0)
    obsolete = copy.deepcopy(catalogue)
    obsolete['policy'] = 'arte-no-hearing-impaired-v1'
    run('obsolete-policy', {}, 65, obsolete, count=0)

    hosts = r'''
source "$1"
url_is_arte 'https://www.arte.tv/fr/videos/example/'
url_is_arte 'https://ARTE.TV.:443/fr/videos/example/'
for rejected_url in \
    'https://arte.tv.example.org/fr/videos/example/' \
    'https://notarte.tv/fr/videos/example/' \
    'https://user@arte.tv/fr/videos/example/'; do
    status=0
    url_is_arte "${rejected_url}" || status=$?
    if ((status != 1)); then
        printf 'Expected ARTE host rejection status 1, got %d.\n' "${status}" >&2
        exit 1
    fi
done
'''
    subprocess.run(['bash', '-c', hosts, 'bash', str(functions)], check=True, timeout=5)

    engine = root / 'catalogue-engine.py'
    engine.write_text(r'''import os
import pathlib
import sys
import time

# Publish or refuse only after the registered dialog has read the initial event.
if sys.argv[2] != 'cancel':
    receipt = pathlib.Path(os.environ['ARTE_GUI_CASE']) / 'analysis-progress'
    deadline = time.monotonic() + 5
    while not receipt.exists() or receipt.read_bytes() != b'0\n':
        if time.monotonic() >= deadline:
            sys.exit(70)
        time.sleep(0.02)
if sys.argv[2] == 'ready':
    target = pathlib.Path(sys.argv[1])
    temporary = target.with_suffix('.tmp')
    temporary.write_text('{}')
    temporary.chmod(0o600)
    os.replace(temporary, target)
elif sys.argv[2] in ('missing', 'empty'):
    pathlib.Path(sys.argv[1]).with_suffix('.refused').touch(exist_ok=False)
    sys.exit(65 if sys.argv[2] == 'missing' else 0)
while True:
    time.sleep(0.2)
''')
    # Model uncertain shutdown with a real, waitable child. A new message
    # would take over the slot needed by EXIT to retain the first dialog.
    gate = root / 'analysis-release'
    os.mkfifo(gate, 0o600)
    refusal = r'''
source "$1"
exec {release_fd}<>"$4"
exec_zenity() {
    local message=''
    IFS= read -r -t 4 -u "$release_fd" message && [[ $message == release ]] || exit 91
}
PROGRESS_PIPE="$2"
PROGRESS_DIALOG_ERROR_FILE=/dev/null
ARTE_CATALOG_FILE="$1"
# A positive liveness probe does not always grant signal authority.
identity="$3"
if [[ $identity == pause-open ]]; then ARTE_CATALOG_FILE="$4.pending"; fi
writer_path=''
gui_child_is_confirmed_running() {
    [[ $1 == "$!" && $PROGRESS_CHANNEL_FD =~ ^[0-9]+$ ]] || exit 86
    writer_path=/proc/$BASHPID/fd/$PROGRESS_CHANNEL_FD
    [[ $writer_path -ef $PROGRESS_PIPE ]] || exit 87
    [[ $identity != unknown && $identity != denied ]]
}
require_writer_closed() {
    [[ -n $writer_path && -z $PROGRESS_CHANNEL_FD && ! -e $writer_path && ! -L $writer_path ]] || exit 85
}
worker_pid_is_current() { [[ $# == 1 && $1 == false && $identity == pause-open ]] || exit 82; }
probes=0
kill() {
    [[ $# == 3 && $1 == -0 && $2 == -- && $3 == "$!" && $ZENITY_PID == "$!" &&
        -z $PROGRESS_MONITOR_PID && -z $PROGRESS_CHANNEL_FD ]] || exit 94
    # The registered child is still alive even when its probe is refused.
    builtin kill -0 -- "$3" || exit 95
    ((probes += 1))
    [[ $identity != denied ]]
}
wait() { exit 92; }
pauses=0
sleep() {
    [[ $# == 1 ]] || exit 93
    ((pauses += 1))
    if [[ $identity == pause-open || $identity == pause-closed ]]; then
        [[ $identity == pause-open && $1 == 0.2 && -n $PROGRESS_CHANNEL_FD ||
           $identity == pause-closed && $1 == 0.1 && -z $PROGRESS_CHANNEL_FD ]] || exit 83
        if [[ $identity == pause-closed ]]; then require_writer_closed; fi
        builtin kill -0 -- "$ZENITY_PID" || exit 84
        printf 'pause %s failed\n' "$1"
        return 37
    fi
    [[ $1 == 0.1 ]] || exit 93
}
stop_gui_children() {
    [[ ${ZENITY_PID} == "$!" ]] || exit 81
    require_writer_closed
    printf 'refused %s %s\n' "$pauses" "$probes"
    return 1
}
show_error() {
    [[ -z $ZENITY_PID && -z $PROGRESS_CHANNEL_FD && $SIGNAL_REGISTRATION_ACTIVE == false ]] || exit 97
    printf 'message %s\n' "$1"
}
release_dialog() {
    local status=0
    if [[ -z $ZENITY_PID ]]; then
        [[ -z ${!-} ]] || exit 98
        printf 'no child\n'
        return
    fi
    printf 'release\n' >&"$release_fd" || exit 96
    builtin wait "$!" || status=$?
    [[ $ZENITY_PID == "$!" ]] && printf 'retained %s\n' "$status"
}
trap release_dialog EXIT
wait_for_arte_catalogue
'''
    for channel, identity, child_status, reason in (
        ('/dev/null', 'known', 0, 'The track analysis dialog did not close.'),
        ('/dev/null', 'unknown', 0, 'The track analysis dialog did not close.'),
        ('/dev/null', 'denied', 0, 'The track analysis dialog did not close.'),
        ('/dev/null', 'pause-open', 0, 'Unable to wait for the track analysis dialog.'),
        ('/dev/null', 'pause-closed', 0, 'Unable to wait for the track analysis dialog.'),
        (str(root / 'absent' / 'fifo'), 'known', None, 'Unable to open the track analysis progress channel.'),
    ):
        result = subprocess.run(['bash', '-c', refusal, 'bash', str(functions), channel, identity, str(gate)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5, check=False)
        if child_status is None:
            expected = f'message {reason}\nno child\n'.encode('ascii')
            if result.returncode != 1 or result.stdout != expected or result.stderr:
                raise AssertionError(f'analysis dialog launched without a channel: {result.returncode} {result.stdout!r}')
            posix = subprocess.run(result.args, env={**os.environ, 'POSIXLY_CORRECT': '1'},
                                   capture_output=True, timeout=5, check=False)
            if posix.returncode != 1 or posix.stdout != expected or posix.stderr:
                raise AssertionError(f'analysis channel error lost in POSIX mode: {posix.returncode} {posix.stdout!r}')
            reader, writer = os.pipe()
            os.close(reader)
            try:
                broken = subprocess.run(result.args, stdout=subprocess.PIPE, stderr=writer, timeout=5, check=False)
            finally:
                os.close(writer)
            if broken.returncode != 1 or broken.stdout != expected:
                raise AssertionError(f'analysis channel error lost: {broken.returncode} {broken.stdout!r}')
            continue
        trace = {'pause-open': 'pause 0.2 failed\nrefused 1 0',
                 'pause-closed': 'pause 0.1 failed\nrefused 1 1'}.get(identity, 'refused 20 21')
        expected = f'{trace}\nretained {child_status}\n'.encode('ascii')
        if (result.returncode != 1 or result.stdout != expected
                or len(result.stderr.splitlines()) != 1
                or result.stderr.splitlines().count(f'Error: {reason}'.encode('ascii')) != 1):
            raise AssertionError(f'analysis shutdown lost ownership: {identity} {reason} {result.returncode} {result.stdout!r}')
    # Delay only the child's stdin redirection until the parent has sent
    # both records and closed its end. Check for the initial event and EOF.
    opening = '<"${PROGRESS_PIPE}"'
    start_dialog = source.index('wait_for_arte_catalogue() {')
    finish_dialog = source.index('\n}', start_dialog)
    dialog = source[start_dialog:finish_dialog + 2]
    if dialog.count(opening) != 1:
        raise AssertionError('unexpected analysis reader')
    delayed = dialog.replace(opening, '<"$(reader_path)"')
    early = r'''
source "$1"
exec {gate}<>"$2"
exec 3>&2
PROGRESS_PIPE="$3"
PROGRESS_DIALOG_ERROR_FILE="$4"
ARTE_CATALOG_FILE="$1"
reader_path() {
    local event=''
    if ! IFS= read -r -t 3 -u "$gate" event || [[ $event != closed ]]; then
        printf /dev/null
        return
    fi
    printf 'delayed\n' >&3
    printf '%s' "$PROGRESS_PIPE"
}
exec_zenity() {
    local line='' status=0
    for _ in 1 2; do
        IFS= read -r -t 3 line || exit 91
        printf '%s\n' "$line"
    done
    IFS= read -r -t 3 line || status=$?
    [[ $status == 1 && -z $line ]] || exit 92
    printf 'eof\n'
}
reader_state=blocked
gui_children_are_running() {
    if [[ $reader_state == blocked ]]; then
        [[ -z $PROGRESS_CHANNEL_FD ]] || exit 93
        reader_state=released
        printf 'closed\n' >&"$gate" || exit 94
    fi
    # Once the reader has finished, collect its status without another probe.
    [[ $reader_state == released ]] || exit 96
    original_presence && return 0
    reader_state=finished
    return 1
}
wait() {
    [[ $reader_state == finished && $# == 1 && $1 == "$ZENITY_PID" && $1 == "$!" ]] || exit 97
    reader_state=collected
    builtin wait "$@"
}
show_error() { printf '%s\n' "$1" >&2; }
''' + delayed + r'''
wait_for_arte_catalogue
[[ $reader_state == collected && -z $ZENITY_PID && -z $PROGRESS_CHANNEL_FD ]] || exit 95
'''
    presence = source.index('gui_children_are_running() {')
    early = source[presence:source.index('\n}', presence) + 2].replace(
        'gui_children_are_running()', 'original_presence()', 1) + '\n' + early
    channel = root / 'fast-catalogue'
    os.mkfifo(channel, 0o600)
    result = subprocess.run(['bash', '-c', early, 'bash', str(functions), str(gate),
                             str(channel), str(root / 'early.err')], capture_output=True, timeout=12, check=False)
    if (result.returncode != 0 or result.stdout != b'0\n100\neof\n' or result.stderr != b'delayed\n'
            or (root / 'early.err').read_bytes() != b''):
        raise AssertionError(f'analysis late open: {result.returncode} {result.stdout!r} {result.stderr!r}')
    analysis_fixture = r'''
source "$1"
TEMP_DIR="$2/session"
RUNTIME_TMPDIR="$2"
SCRIPT_DIR="$3"
ARTE_CATALOG_FILE="${TEMP_DIR}/catalogue.json"
PROGRESS_PIPE="${TEMP_DIR}/progress.pipe"
PROGRESS_DIALOG_ERROR_FILE="${TEMP_DIR}/progress.stderr"
LOG_FILE="${TEMP_DIR}/live.log"
PGID_FILE="${TEMP_DIR}/pgid"
WORKER_IDENTITY_TOKEN="${TEMP_DIR}/identity"
mkfifo -m 600 -- "${PROGRESS_PIPE}"
show_error() { printf '%s\0' error "$@"; }
show_error_with_log() { printf '%s\0' with-log "$@"; }
finish_analysis() {
    local primary=$1 worker=0 dialogs=0
    stop_worker || worker=$?
    stop_gui_children || dialogs=$?
    printf '%s %s %s %s\n' "${primary}" "${worker}" "${dialogs}" "${WAITED_WORKER_STATUS}" \
        >"${TEMP_DIR}/analysis-cleanup" || return "${primary}"
    return "${primary}"
}
trap 'finish_analysis "$?"' EXIT
COMMAND=(python3 -I -B "$4" "${ARTE_CATALOG_FILE}" "$5")
start_download_worker
wait_for_arte_catalogue
'''
    exited = (b'with-log\0Track analysis failed\0The download process exited during track analysis '
              b'with status 65.\0')
    unconfirmed = (b'with-log\0Track analysis failed\0The track catalogue could not be confirmed. '
                   b'Check the diagnostic log and try again.\0')
    # Keep the real worker and dialog. Veto only the first one or two
    # group observations during analysis, leaving EXIT unmodified.
    group = 'worker_group_may_be_alive() {\n'
    baseline = functions.read_text(encoding='utf-8')
    if baseline.count(group) != 1:
        raise AssertionError('worker group observation changed')
    probe = r"""
    if [[ ${FUNCNAME[2]-} == wait_for_arte_catalogue && ${FUNCNAME[1]-} == wait_for_worker_exit ]]; then
        printf 'probe\n' >> "$TEMP_DIR/analysis-probes"
        if ((remaining_vetoes > 0)); then
            remaining_vetoes=$((remaining_vetoes - 1))
            return 0
        fi
    fi
"""
    observed = root / 'observed-functions.sh'
    observed.write_text(baseline.replace(group, group + probe), encoding='utf-8')
    for name, config, expected, progress in (
        ('ready', {}, 0, b'0\n100\n'), ('cancel', {'cancel': 'analysis'}, 130, b'cancel\n'),
        ('missing', {}, 1, b'0\n'), ('empty', {}, 1, b'0\n'),
        ('missing-retry', {}, 1, b'0\n'), ('missing-uncertain', {}, 1, b'0\n'),
    ):
        case = root / ('analysis-' + name)
        case.mkdir(mode=0o700)
        (case / 'session').mkdir(mode=0o700)
        (case / 'case.json').write_text(json.dumps(config))
        environment = os.environ.copy()
        environment.update(PATH=str(binary) + os.pathsep + environment['PATH'], ARTE_GUI_CASE=str(case))
        vetoes = {'missing-retry': 1, 'missing-uncertain': 2}.get(name, 0)
        engine_mode = 'missing' if vetoes else name
        fixture = f'remaining_vetoes={vetoes}\n' + analysis_fixture if vetoes else analysis_fixture
        result = subprocess.run(['bash', '-c', fixture, 'bash', str(observed if vetoes else functions),
                                 str(case), str(project), str(engine), engine_mode],
                                env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=15, check=False)
        if result.returncode != expected:
            raise AssertionError(f'analysis-{name}: expected {expected}, got {result.returncode}')
        session = case / 'session'
        if vetoes and (session / 'analysis-probes').read_bytes() != b'probe\nprobe\n':
            raise AssertionError(f'analysis-{name}: expected two bounded observations')
        diagnostic = {'missing': exited, 'missing-retry': exited, 'empty': unconfirmed,
                      'missing-uncertain': unconfirmed}.get(name, b'')
        if result.stdout != diagnostic:
            kind = 'unconfirmed catalogue' if result.stdout == unconfirmed else 'engine exit' if result.stdout == exited else 'other'
            raise AssertionError(f'analysis-{name}: unexpected diagnostic path ({kind})')
        if (case / 'analysis-progress').read_bytes() != progress:
            raise AssertionError(f'analysis-{name}: unexpected dialog events')
        # Both absent-catalogue engines return naturally. Reap looping workers after TERM.
        worker_status = {'missing': 65, 'empty': 0}.get(engine_mode, 143)
        cleanup = f'{expected} 0 0 {worker_status}\n'.encode('ascii')
        actual = (session / 'analysis-cleanup').read_bytes()
        if actual != cleanup:
            refused = (session / 'catalogue.refused').is_file()
            raise AssertionError(f'analysis-{name}: expected cleanup {cleanup!r}, got {actual!r}, refused={refused}')
        if engine_mode in ('missing', 'empty') and (not (session / 'catalogue.refused').is_file()
                                                    or os.path.lexists(session / 'catalogue.json')):
            raise AssertionError('analysis-missing: engine refusal was not observed')
        if name == 'ready' and (session / 'catalogue.json').read_bytes() != b'{}':
            raise AssertionError('analysis-ready: engine did not publish the catalogue')
print('GUI two-checklist track choices, audio transitions, strict None conflicts, URL reset and cancellation checks passed.')
PY_ARTE_SELECTION
}

run_mock_gui_progress_group() {
    test_mock_gui_aria_progress
    test_mock_gui_profiles
    test_mock_gui_progress_completion
    test_mock_gui_arte_selection
}

test_mock_gui_settings_signal_cleanup() {
    python3 -I -B - "${PROJECT_DIR}/src/download-video-gui.sh" <<'PY_SETTINGS_SIGNAL'
import os
import pathlib
import subprocess
import sys
import tempfile

source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
entrypoint = 'main "$@"\n'
if not source.endswith(entrypoint):
    raise AssertionError("GUI entrypoint changed")
fixture = r'''
source "$1"
CONFIG_DIR="$2/config"
CONFIG_FILE="${CONFIG_DIR}/gui.conf"
SETTINGS_CASE=$2
LAST_OUTPUT_DIR="$2/initial folder"
LAST_PROFILE=audio
SIGNAL_UNDER_TEST=$3
record_signal() {
    handle_gui_signal "$1"
    # A deferred signal returns here before the settings rename completes.
    printf 'deferred %s\n' "$1" || exit 70
}
trap cleanup EXIT
trap 'record_signal 129' HUP
trap 'record_signal 130' INT
trap 'record_signal 143' TERM
select_url() {
    [[ $# == 1 && $1 == URL ]] || exit 70
    printf -v "$1" '%s' 'https://example.invalid/video' || exit 70
    printf 'url\n' || exit 70
}
select_profile() {
    [[ $# == 2 && $1 == PROFILE && $2 == false && ${URL} == https://example.invalid/video ]] || exit 70
    printf -v "$1" '%s' video || exit 70
    printf 'profile\n' || exit 70
}
select_output_dir() {
    [[ $# == 2 && $1 == OUTPUT_DIR && $2 == "${SETTINGS_CASE}/initial folder" && ${PROFILE} == video ]] || exit 70
    printf -v "$1" '%s' "${SETTINGS_CASE}" || exit 70
    printf 'directory\n' || exit 70
}
chmod() {
    command chmod "$@" || return
    if [[ $# == 3 && $1 == -- && $2 == 600 && $3 == "${CONFIG_DIR}"/gui.conf.* ]]; then
        printf 'inject %s\n' "${SIGNAL_UNDER_TEST}" || exit 70
        kill -"${SIGNAL_UNDER_TEST}" "${BASHPID}" || exit 70
    fi
}
collect_download_request
'''
with tempfile.TemporaryDirectory(prefix="gui-settings-signal-") as directory:
    root = pathlib.Path(directory)
    functions = root / "functions.sh"
    functions.write_text(source[:-len(entrypoint)], encoding="utf-8")
    for signal_name, expected_status in (("HUP", 129), ("INT", 130), ("TERM", 143)):
        case = root / signal_name
        case.mkdir()
        (case / "initial folder").mkdir()
        result = subprocess.run(
            ["bash", "-c", fixture, "bash", str(functions), str(case), signal_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        if result.returncode != expected_status:
            raise AssertionError(f"settings signal {signal_name} returned {result.returncode}")
        events = f"url\nprofile\ndirectory\ninject {signal_name}\ndeferred {expected_status}\n"
        if result.stdout != events.encode("ascii"):
            raise AssertionError(f"settings event sequence mismatch for {signal_name}")
        config_directory = case / "config"
        if list(config_directory.glob("gui.conf.*")):
            raise AssertionError(f"settings temporary leaked after {signal_name}")
        expected = b"output_dir=" + os.fsencode(case) + b"\nprofile=video\n"
        config = config_directory / "gui.conf"
        if config.is_symlink() or not config.is_file() or config.read_bytes() != expected:
            raise AssertionError(f"settings commit was incomplete after {signal_name}")
PY_SETTINGS_SIGNAL
}

test_mock_gui_live_log_retention_unconfirmed_shutdown() {
    python3 -I -B - "${PROJECT_DIR}/src/download-video-gui.sh" "${TEST_ROOT}" <<'PY_LIVE_LOG_RETENTION'
import os
import pathlib
import select
import stat
import subprocess
import sys
import tempfile
import time

source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
entrypoint = 'main "$@"\n'
if not source.endswith(entrypoint):
    raise AssertionError("GUI entrypoint changed")
fixture = r'''
source "$1"
STATE_DIR="$2/state"
TEMP_DIR="$2/session"
LOG_FILE="${TEMP_DIR}/live-download-log.fixture"
LOG_TIMESTAMP=20260920-120000
trap cleanup EXIT
if [[ $3 == unconfirmed ]]; then
    readonly LIVE_PRODUCER_PID=$4
    WORKER_PID=$4
    # A live producer models a bounded shutdown whose completion is unknown.
    # Only that outcome is injected: retention and cleanup are production code.
    stop_worker() {
        [[ $# == 0 && ${WORKER_PID} == "${LIVE_PRODUCER_PID}" ]] || exit 70
        printf 'worker\n' || exit 70
        return 1
    }
    show_diagnostic_dialog() {
        local validated=''
        [[ $# == 5 && $1 == 'Download failed' && $2 == 'Worker shutdown remains unconfirmed.' &&
            $3 == retained && -z $4 ]] || exit 70
        validated_retained_log_path validated || exit 70
        [[ $5 == "${validated}" ]] || exit 70
        printf '%s\0' "${validated}" || exit 70
    }
    show_error_with_log 'Download failed' 'Worker shutdown remains unconfirmed.'
    printf 'LATE_GUI_CAPTURE\n' >"${TEMP_DIR}/late-monitor.stderr"
    append_session_diagnostic "${TEMP_DIR}/late-monitor.stderr" 'Late monitor diagnostic'
    exit 7
fi
# A retained point-in-time snapshot already exists. Once the real producer has
# been reaped, normal session cleanup is allowed without another retention.
LOG_RETENTION_ATTEMPTED=true
exit 0
'''
producer_source = r'''
import sys

with open(sys.argv[1], "a", encoding="utf-8") as live_log:
    live_log.write("INITIAL_DIAGNOSTIC https://secret.example/video?token=LIVE_SECRET\n")
    live_log.flush()
    print("ready", flush=True)
    for command in sys.stdin:
        if command.startswith("stop "):
            print("stopped " + command[5:], end="", flush=True)
            break
        if command != "append\n":
            raise SystemExit(64)
        live_log.write("LATE_PRODUCER_DIAGNOSTIC\n")
        live_log.flush()
        print("appended", flush=True)
'''


def expect_producer_ack(child, expected):
    """Read one bounded acknowledgement without consuming the next one."""
    # This producer publishes one ASCII token and LF per command. Leave any
    # following line for the next acknowledgement and bound the whole record.
    remaining = (expected + "\n").encode("ascii")
    if child.stdout is None:
        raise AssertionError("Live diagnostic producer has no acknowledgement channel")
    descriptor = child.stdout.fileno()
    deadline = time.monotonic() + 5
    reason = "deadline expired"
    while remaining:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            break
        ready, _, _ = select.select([descriptor], [], [], timeout)
        if not ready or time.monotonic() >= deadline:
            break
        data = os.read(descriptor, len(remaining))
        if not data:
            reason = "end of stream"
            break
        if not remaining.startswith(data):
            reason = "unexpected acknowledgement bytes"
            break
        remaining = remaining[len(data):]
    if remaining:
        raise AssertionError(f"Live diagnostic producer did not acknowledge {expected!r}: {reason}")


def finish_live_session(child, script, case_root, private_session):
    # A queued acknowledgement cannot answer a fresh stop command.
    """Require the producer to acknowledge stop and collect it before confirmed cleanup."""
    problems = []
    try:
        try:
            token = os.urandom(16).hex().encode("ascii")
            output, errors = child.communicate(input=b"stop " + token + b"\n", timeout=5)
            if child.returncode != 0 or output != b"stopped " + token + b"\n" or errors:
                problems.append(f"unexpected producer shutdown (status {child.returncode})")
        except (OSError, subprocess.TimeoutExpired) as failure:
            problems.append(f"forced producer shutdown after {type(failure).__name__}")
            child.kill()
            child.communicate(timeout=5)
        cleanup_result = subprocess.run(
            ["bash", "-c", fixture, "bash", str(script), str(case_root), "confirmed"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        if cleanup_result.returncode != 0 or os.path.lexists(private_session):
            problems.append("confirmed GUI shutdown did not clean its private session")
    except (OSError, subprocess.SubprocessError) as failure:
        problems.append(f"cleanup incomplete ({type(failure).__name__})")
    if problems:
        raise AssertionError(", ".join(problems))


with tempfile.TemporaryDirectory(prefix="gui-live-log-", dir=sys.argv[2]) as directory:
    root = pathlib.Path(directory)
    functions = root / "functions.sh"
    functions.write_text(source[:-len(entrypoint)], encoding="utf-8")
    session = root / "session"
    session.mkdir(mode=0o700)
    state = root / "state"
    state.mkdir(mode=0o700)
    live_log = session / "live-download-log.fixture"
    live_log.touch(mode=0o600)
    live_identity = (live_log.stat().st_dev, live_log.stat().st_ino)
    producer = subprocess.Popen(
        [sys.executable, "-u", "-c", producer_source, str(live_log)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        expect_producer_ack(producer, "ready")
        result = subprocess.run(
            ["bash", "-c", fixture, "bash", str(functions), str(root),
             "unconfirmed", str(producer.pid)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        if result.returncode != 7:
            raise AssertionError(f"Unconfirmed GUI cleanup returned {result.returncode}")
        if b"preserving active private GUI temporary files" not in result.stderr:
            raise AssertionError("GUI cleanup did not report unconfirmed shutdown")
        path_bytes, separator, events = result.stdout.partition(b"\0")
        if not separator or events != b"worker\n":
            raise AssertionError("GUI diagnostic path or shutdown receipt was missing or malformed")
        retained = pathlib.Path(os.fsdecode(path_bytes))
        if retained.parent != state or retained == live_log or os.fsencode(retained) != path_bytes:
            raise AssertionError("GUI diagnostic did not use a retained snapshot")
        metadata = retained.lstat()
        if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
            raise AssertionError("Retained diagnostic snapshot is not a private regular file")
        if metadata.st_uid != os.geteuid():
            raise AssertionError("Retained diagnostic snapshot has an unexpected owner")
        payload = retained.read_bytes()
        if b"secret.example" in payload or b"LIVE_SECRET" in payload:
            raise AssertionError("Retained snapshot exposed a live diagnostic secret")
        rule = b"=" * 60
        expected_snapshot = b"\n".join((
            b"INITIAL_DIAGNOSTIC [REDACTED_URL]", b"", rule, b"Diagnostic log information", rule,
            b"Log file name: " + os.fsencode(retained.name),
            b"Log full path: " + path_bytes, rule, b"",
        ))
        if payload != expected_snapshot:
            raise AssertionError("Snapshot did not isolate the initial sanitized diagnostic")
        if not session.is_dir() or producer.poll() is not None:
            raise AssertionError("Unconfirmed cleanup did not preserve the active session")
        if producer.stdin is None:
            raise AssertionError("Live diagnostic producer has no command channel")
        producer.stdin.write(b"append\n")
        producer.stdin.flush()
        expect_producer_ack(producer, "appended")
        if live_log.is_symlink() or not live_log.is_file():
            raise AssertionError(
                "Retention unlinked the live GUI log while its producer was still alive; "
                "the later diagnostic is no longer recoverable by its session path"
            )
        if (live_log.stat().st_dev, live_log.stat().st_ino) != live_identity:
            raise AssertionError("Retention replaced the active diagnostic inode")
        expected_live = (
            b"INITIAL_DIAGNOSTIC https://secret.example/video?token=LIVE_SECRET\n"
            b"\nLate monitor diagnostic\nLATE_GUI_CAPTURE\n\nLATE_PRODUCER_DIAGNOSTIC\n"
        )
        if live_log.read_bytes() != expected_live:
            raise AssertionError("The live log lost or reordered a diagnostic")
        if retained.read_bytes() != payload:
            raise AssertionError("The live producer changed the retained point-in-time snapshot")
    finally:
        primary = sys.exception()
        try:
            finish_live_session(producer, functions, root, session)
        except (OSError, subprocess.SubprocessError, AssertionError) as failure:
            if primary is None:
                raise
            # Keep the first verdict and avoid disclosing captured output or the command.
            detail = str(failure) if isinstance(failure, AssertionError) else type(failure).__name__
            primary.add_note(f"Secondary live-log cleanup failure: {detail}")
    if retained.is_symlink() or not retained.is_file() or retained.read_bytes() != payload:
        raise AssertionError("Normal GUI cleanup removed or changed the retained snapshot")
PY_LIVE_LOG_RETENTION
}

test_mock_gui_cleanup_unconfirmed_shutdown() {
    local source_copy="${TEST_ROOT}/gui-cleanup-source.sh"
    local fixture="${TEST_ROOT}/gui-cleanup-fixture.sh"
    local case_name session events events_fd sentinel_fd reason

    sed '$ { /^main "\$@"$/d; q 70; }' "${PROJECT_DIR}/src/download-video-gui.sh" >"${source_copy}" \
        || test_error 'Cannot isolate the GUI cleanup functions.'
    cat >"${fixture}" <<'EOF_GUI_CLEANUP_QUIESCENCE'
#!/usr/bin/env bash
set -euo pipefail
# Load the real cleanup function without entering the GUI main loop.
# shellcheck disable=SC1090
source "${MOCK_GUI_CLEANUP_SOURCE:?}"
# Keep the call record outside the session whose survival is under test.
signal_gui_children() {
    [[ $# == 1 && $1 == TERM ]] || exit 70
    printf 'TERM\n' >>"${MOCK_GUI_CLEANUP_EVENTS:?}" || exit 70
}
stop_worker() {
    (($# == 0)) || exit 70
    printf 'worker\n' >>"${MOCK_GUI_CLEANUP_EVENTS:?}" || exit 70
    return 1
}
stop_gui_children() {
    (($# == 0)) || exit 70
    printf 'gui\n' >>"${MOCK_GUI_CLEANUP_EVENTS:?}" || exit 70
    return 1
}
retain_sanitized_log() {
    printf 'retention\n' >>"${MOCK_GUI_CLEANUP_EVENTS:?}" || exit 70
    printf 'unsafe retention\n' >"${TEMP_DIR}/retention"
}
TEMP_DIR=${MOCK_GUI_CLEANUP_SESSION:?}
case ${MOCK_GUI_CLEANUP_CASE:?} in
    worker) WORKER_PID=999999 ;;
    gui) ZENITY_PID=999999 ;;
    *) exit 70 ;;
esac
trap cleanup EXIT
exit 7
EOF_GUI_CLEANUP_QUIESCENCE
    for case_name in worker gui; do
        session="${TEST_ROOT}/gui-cleanup-unconfirmed-${case_name}"
        mkdir -- "${session}"
        events="${session}.events"
        : >"${events}"
        printf '%s\n' 'active private state' >"${session}/sentinel"
        exec {sentinel_fd}<"${session}/sentinel" || test_error 'Cannot hold the GUI cleanup sentinel.'
        exec {events_fd}<"${events}" || test_error 'Cannot hold the GUI cleanup call record.'
        assert_status 7 "GUI preserves active private files after unconfirmed ${case_name} shutdown" \
            env MOCK_GUI_CLEANUP_SOURCE="${source_copy}" \
            MOCK_GUI_CLEANUP_SESSION="${session}" \
            MOCK_GUI_CLEANUP_EVENTS="${events}" \
            MOCK_GUI_CLEANUP_CASE="${case_name}" bash "${fixture}" {sentinel_fd}<&- {events_fd}<&-
        [[ -d ${session} && ! -L ${session} ]] || fail 'GUI cleanup session disappeared or became a link.'
        assert_mock_preserved_media "${events}" "${events_fd}" $'TERM\n'"${case_name}" "${case_name} cleanup calls"
        assert_mock_preserved_media "${session}/sentinel" "${sentinel_fd}" 'active private state' \
            "unconfirmed ${case_name} state"
        exec {events_fd}<&- || test_error 'Cannot close the GUI cleanup call record.'
        exec {sentinel_fd}<&- || test_error 'Cannot close the GUI cleanup sentinel.'
        [[ ! -e ${session}/retention && ! -L ${session}/retention ]] \
            || fail 'GUI read a live producer log after unconfirmed shutdown.'
        case ${case_name} in
            worker) reason='worker shutdown could not be confirmed.' ;;
            gui) reason='GUI child shutdown could not be confirmed.' ;;
            *) test_error 'Unknown mock GUI cleanup case.' ;;
        esac
        assert_text_contains "${ASSERT_OUTPUT}" "${reason}" "unconfirmed ${case_name} shutdown reason"
        assert_text_contains "${ASSERT_OUTPUT}" \
            'preserving active private GUI temporary files' \
            'unconfirmed shutdown preservation diagnostic'
    done
}

run_mock_gui_state_group() {
    python3 -I -B "${PROJECT_DIR}/tests/fixture-safety-integration.py"
    test_mock_gui_url_redaction_cases
    test_mock_gui_live_log_retention_unconfirmed_shutdown
    test_mock_gui_cleanup_unconfirmed_shutdown
    test_mock_gui_config_recovery
    test_mock_gui_settings_signal_cleanup
    test_mock_gui_file_selection
    test_mock_gui_prune_metadata
    test_mock_gui_diagnostic_logs
    test_mock_gui_state_initialization
    test_mock_gui_input_validation
}

run_mock_gui_group() {
    run_mock_gui_progress_group
    run_mock_gui_state_group
}

run_selected_mock_gui_group() {
    case ${MOCK_GROUP} in
        all | gui) run_mock_gui_group ;;
        gui-progress) run_mock_gui_progress_group ;;
        gui-state) run_mock_gui_state_group ;;
        *) ;;
    esac
}
