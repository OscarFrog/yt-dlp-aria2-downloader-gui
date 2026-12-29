#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/real-tools-integration.sh
# Purpose     : Exercise real yt-dlp, aria2c, FFmpeg and FFprobe on local media.
# ==============================================================================

set -Eeuo pipefail
umask 077

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
readonly PROJECT_DIR

# Isolate refusal diagnostics so a failed write cannot replace the selected status.
for command_name in aria2c bash cmp cp ffmpeg ffprobe grep mktemp python3 realpath sed sleep yt-dlp; do
    command -v "${command_name}" >/dev/null 2>&1 || {
        (printf 'Error: required command is absent: %s\n' "${command_name}" >&2) || :
        (printf '%s\n' 'CIFS qualification: NOT EXECUTED (required tools unavailable).' >&2) || :
        exit 77
    }
done

TEST_ROOT=$(mktemp -d)
readonly TEST_ROOT
SERVER_PID=''
REAL_ARIA2=$(command -v aria2c)
readonly REAL_ARIA2
PORT=''
ARIA2_INVOCATION_LOG=''
RUN_FINAL_FILE=''
REAL_DIRECT_FINAL=''
REAL_SOURCE_OPUS_CODEC=''
NETWORK_DESTINATION=''
NETWORK_DESTINATION_FD=''
NETWORK_MEDIA_FD=''
SIMULATE_NETWORK=false
MEDIA_ROOT="${TEST_ROOT}/output"

cleanup() {
    trap - EXIT HUP INT TERM
    if [[ -n ${SERVER_PID} ]]; then
        kill -TERM -- "${SERVER_PID}" 2>/dev/null || true
        wait "${SERVER_PID}" 2>/dev/null || true
    fi
    if [[ -e ${TEST_ROOT}/preserve-active-engine ]]; then
        (printf 'Warning: preserving real-tool fixtures after unconfirmed engine shutdown: %s\n' \
            "${TEST_ROOT}" >&2) || :
        return
    fi
    rm -rf -- "${TEST_ROOT}" || true
}

assert_media_streams() {
    local media_path=$1
    local video_index=''
    local audio_index=''

    video_index=$(
        ffprobe -v error -select_streams V:0 \
            -show_entries stream=index -of csv=p=0 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect content video stream: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
    [[ ${video_index} =~ ^[0-9]+$ ]] || {
        (printf 'FAIL: media has no content video stream: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }

    audio_index=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=index -of csv=p=0 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect audio stream: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
    [[ ${audio_index} =~ ^[0-9]+$ ]] || {
        (printf 'FAIL: media has no audio stream: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }

    ffmpeg -hide_banner -loglevel error -xerror -nostdin \
        -i "${media_path}" \
        -map 0:V:0 -map 0:a:0 -t 0.5 -f null - \
        >/dev/null 2>&1 || {
        (printf 'FAIL: media streams are present but not decodable: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
}

assert_audio_only_codec() {
    local media_path=$1
    local expected_codec=$2
    local actual_codec
    local video_index=''

    actual_codec=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=codec_name -of csv=p=0 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect audio codec: %s\n' "${media_path}" >&2) || :
        return 65
    }
    [[ -n ${expected_codec} && ${actual_codec} == "${expected_codec}" ]] || {
        (printf 'FAIL: audio codec changed from %s to %s.\n' \
            "${expected_codec}" "${actual_codec}" >&2) || :
        return 65
    }
    video_index=$(
        ffprobe -v error -select_streams v:0 \
            -show_entries stream=index -of csv=p=0 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect audio-result video streams: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
    [[ -z ${video_index} ]] || {
        (printf 'FAIL: audio result unexpectedly retained a video stream.\n' >&2) || :
        return 65
    }
}

assert_audio_cover_codec() {
    local media_path=$1
    local expected_codec=$2
    local actual_codec
    local cover_index=''
    local content_video_index=''
    local attached_pic=''

    actual_codec=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=codec_name -of csv=p=0 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect cover-art audio codec: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
    [[ -n ${expected_codec} && ${actual_codec} == "${expected_codec}" ]] || {
        (printf 'FAIL: cover-art audio codec changed from %s to %s.\n' \
            "${expected_codec}" "${actual_codec}" >&2) || :
        return 65
    }

    cover_index=$(
        ffprobe -v error -select_streams v:0 \
            -show_entries stream=index -of csv=p=0 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect cover-art video attachment: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
    [[ ${cover_index} =~ ^[0-9]+$ ]] || {
        (printf 'FAIL: cover-art audio result has no video attachment.\n' >&2) || :
        return 65
    }

    content_video_index=$(
        ffprobe -v error -select_streams V:0 \
            -show_entries stream=index -of csv=p=0 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect cover-art content video: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
    [[ -z ${content_video_index} ]] || {
        (printf 'FAIL: cover-art audio result unexpectedly contains content video.\n' >&2) || :
        return 65
    }

    attached_pic=$(
        ffprobe -v error -select_streams v:0 \
            -show_entries stream_disposition=attached_pic \
            -of default=noprint_wrappers=1:nokey=1 "${media_path}"
    ) || {
        (printf 'FAIL: unable to inspect cover-art disposition: %s\n' \
            "${media_path}" >&2) || :
        return 65
    }
    [[ ${attached_pic} == 1 ]] || {
        (printf 'FAIL: video attachment is not marked attached_pic.\n' >&2) || :
        return 65
    }
}

run_engine() {
    local mode=$1
    local scenario=$2
    local url=$3
    local engine=${4:-"${PROJECT_DIR}/src/download-video.sh"}
    local scenario_dir="${MEDIA_ROOT}/${scenario}"
    local canonical_scenario_dir=''
    local media_mode=''
    local result_file="${TEST_ROOT}/${scenario}.result"
    local output_file="${TEST_ROOT}/${scenario}.stdout"
    local engine_status=0
    local temporary_path='' output_line=''
    local workspace_seen=false

    RUN_FINAL_FILE=''
    mkdir -p -- "${scenario_dir}"
    if [[ ${SIMULATE_NETWORK} == true ]]; then
        chmod 0777 -- "${scenario_dir}"
    fi
    rm -f -- "${result_file}" "${output_file}"
    set +e
    bash "${engine}" \
        --mode "${mode}" \
        --output-dir "${scenario_dir}" \
        --result-file "${result_file}" \
        "${url}" >"${output_file}" 2>&1
    engine_status=$?
    set -e
    if ((engine_status != 0)); then
        (printf 'FAIL: %s engine returned status %d.\n' \
            "${scenario}" "${engine_status}" >&2) || :
        sed -n '1,160p' -- "${output_file}" >&2 || true
        return 65
    fi
    [[ -f ${result_file} && ! -L ${result_file} && -s ${result_file} ]] || {
        (printf 'FAIL: %s did not publish a result file.\n' "${scenario}" >&2) || :
        return 65
    }
    if ! IFS= read -r RUN_FINAL_FILE <"${result_file}"; then
        (printf 'FAIL: %s published an unreadable result file.\n' "${scenario}" >&2) || :
        return 65
    fi
    if [[ -z ${RUN_FINAL_FILE} ]] || ! printf '%s\n' "${RUN_FINAL_FILE}" | cmp -s -- - "${result_file}"; then
        (printf 'FAIL: %s did not publish exactly one nonempty result path.\n' "${scenario}" >&2) || :
        return 65
    fi
    canonical_scenario_dir=$(realpath -e -- "${scenario_dir}") || {
        (printf 'FAIL: %s destination disappeared before final-path validation.\n' \
            "${scenario}" >&2) || :
        return 65
    }
    [[ ${RUN_FINAL_FILE%/*} == "${canonical_scenario_dir}" &&
        -f ${RUN_FINAL_FILE} && -s ${RUN_FINAL_FILE} && ! -L ${RUN_FINAL_FILE} ]] || {
        (printf 'FAIL: %s did not publish media inside its selected destination.\n' \
            "${scenario}" >&2) || :
        return 65
    }
    media_mode=$(LC_ALL=C stat -c '%a' -- "${RUN_FINAL_FILE}") || return 65
    if [[ ! ${media_mode} =~ ^[0-7]{3,4}$ ]] || (((8#${media_mode} & 0444) != 0444)); then
        (printf 'FAIL: %s final media does not report read access for all users.\n' "${scenario}" >&2) || :
        return 65
    fi
    for temporary_path in \
        "${scenario_dir}"/.yt-dlp-aria2.* \
        "${scenario_dir}"/.media-work.* \
        "${scenario_dir}"/.yt-dlp-path.* \
        "${scenario_dir}"/.yt-dlp-publish.*.partial; do
        [[ ! -e ${temporary_path} && ! -L ${temporary_path} ]] || {
            (printf 'FAIL: successful %s retained a destination temporary: %s\n' \
                "${scenario}" "${temporary_path}" >&2) || :
            return 65
        }
    done
    while IFS= read -r output_line; do
        case ${output_line} in
            'Local media workspace: '*)
                temporary_path=${output_line#*: }
                [[ ${temporary_path} == /* && ${workspace_seen} == false ]] || {
                    (printf 'FAIL: %s reported an invalid or repeated workspace.\n' "${scenario}" >&2) || :
                    return 65
                }
                workspace_seen=true
                [[ ! -e ${temporary_path} && ! -L ${temporary_path} ]] || {
                    (printf 'FAIL: successful %s retained its local workspace: %s\n' \
                        "${scenario}" "${temporary_path}" >&2) || :
                    return 65
                }
                ;;
            *) ;;
        esac
    done <"${output_file}"
    if [[ ${SIMULATE_NETWORK} == true ]]; then
        if [[ ${workspace_seen} != true ]] || ! grep -F -- 'requires local disk staging' "${output_file}" >/dev/null; then
            (printf 'FAIL: %s did not exercise the local-media fallback.\n' \
                "${scenario}" >&2) || :
            return 65
        fi
    fi
}

assert_native_fragment_routing() {
    local engine=$1
    LC_ALL=C grep -E -- "^[[:space:]]*--downloader 'dash,m3u8:native'[[:space:]]*$" "${engine}" >/dev/null
}

# A different validation failure or an earlier EX_DATAERR must not pass a mutation.
assert_real_media_refusal() {
    local status=$1 result=$2 log=$3 reason=$4

    if [[ ${status} != 65 || -e ${result} || -L ${result} ||
        ! -f ${log} || -L ${log} ]]; then
        (printf 'FAIL: expected %s with status 65 and no result, got status %s (log %s).\n' \
            "${reason}" "${status}" "${log##*/}" >&2) || :
        return 65
    fi
    python3 -I -B - "${log}" "${reason}" <<'PY_MEDIA_REFUSAL' || return 65
from pathlib import Path
import sys

log = Path(sys.argv[1])
expected = sys.argv[2].encode("ascii")
prefix = b"Error: the final media file failed validation: "
matches = 0
previous = b""
with log.open("rb") as stream:
    for line in stream:
        if line.startswith(b"Media validation reason:"):
            # A progress update may end with CR instead of LF.
            if (not previous.rsplit(b"\r", 1)[-1].startswith(prefix + b"/")
                    or line != b"Media validation reason: " + expected + b"\n"):
                raise SystemExit(f"FAIL: {log.name} contains an unrelated validation refusal.")
            matches += 1
        previous = line
if matches != 1:
    raise SystemExit(f"FAIL: {log.name} did not confirm exactly one {sys.argv[2]} refusal.")
PY_MEDIA_REFUSAL
}

prepare_real_tool_fixtures() {
    mkdir -p -- \
        "${TEST_ROOT}/web/hls" \
        "${TEST_ROOT}/web/dash" \
        "${TEST_ROOT}/output" \
        "${TEST_ROOT}/runtime" \
        "${TEST_ROOT}/shim"
    chmod 700 -- "${TEST_ROOT}/runtime"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'testsrc2=size=160x90:rate=10' \
        -f lavfi -i 'sine=frequency=1000:sample_rate=44100' \
        -t 3 -shortest -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
        -g 10 -keyint_min 10 -sc_threshold 0 \
        -c:a aac -movflags +faststart \
        "${TEST_ROOT}/web/av.mp4"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'testsrc2=size=160x90:rate=10' \
        -t 1 -c:v libx264 -preset ultrafast -pix_fmt yuv420p -an \
        "${TEST_ROOT}/web/video-only.mp4"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'sine=frequency=880:sample_rate=44100' \
        -t 2 -c:a aac -b:a 128k \
        "${TEST_ROOT}/web/audio.m4a"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'sine=frequency=660:sample_rate=48000' \
        -t 2 -c:a libopus -b:a 96k \
        "${TEST_ROOT}/web/audio-opus.webm"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'color=c=blue:s=32x32' \
        -frames:v 1 -c:v mjpeg -update 1 \
        "${TEST_ROOT}/web/cover.jpg"

    # Use MP3/ID3 APIC deliberately for this validator regression fixture.
    # yt-dlp's metadata postprocessor treats M4A as audio-only and invokes FFmpeg
    # with -vn, which removes an attached picture before final validation. MP3 is a
    # common audio format, so --audio-format best does not reconvert it, while the
    # metadata postprocessor maps/copies all streams and preserves the cover.
    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'sine=frequency=550:sample_rate=44100' \
        -t 2 -c:a libmp3lame -b:a 96k \
        "${TEST_ROOT}/web/audio-cover-base.mp3"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -i "${TEST_ROOT}/web/audio-cover-base.mp3" \
        -i "${TEST_ROOT}/web/cover.jpg" \
        -map 0:a:0 -map 1:v:0 -c copy \
        -id3v2_version 3 \
        -metadata:s:v title='Album cover' \
        -metadata:s:v comment='Cover (front)' \
        -disposition:v:0 attached_pic \
        "${TEST_ROOT}/web/audio-cover.mp3"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -i "${TEST_ROOT}/web/av.mp4" \
        -i "${TEST_ROOT}/web/cover.jpg" \
        -map 0:v:0 -map 0:a:0 -map 1:v:0 -c copy \
        -disposition:v:0 0 -disposition:v:1 attached_pic -movflags +faststart \
        "${TEST_ROOT}/web/av-cover.mp4"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -i "${TEST_ROOT}/web/av.mp4" \
        -map 0:v:0 -map 0:a:0 \
        -c:v copy -c:a copy \
        -f hls -hls_time 1 -hls_list_size 0 \
        -hls_segment_filename "${TEST_ROOT}/web/hls/segment-%03d.ts" \
        "${TEST_ROOT}/web/hls/stream.m3u8"

    ffmpeg -hide_banner -loglevel error -nostdin \
        -i "${TEST_ROOT}/web/av.mp4" \
        -map 0:v:0 -map 0:a:0 \
        -c:v copy -c:a copy \
        -seg_duration 1 -use_template 1 -use_timeline 1 \
        -adaptation_sets 'id=0,streams=v id=1,streams=a' \
        -f dash "${TEST_ROOT}/web/dash/stream.mpd"

    cat >"${TEST_ROOT}/server.py" <<'PY_SERVER'
import http.server
import json
import pathlib
import socket
import socketserver
import sys
import time

root = pathlib.Path(sys.argv[1])
port_file = pathlib.Path(sys.argv[2])
request_log = pathlib.Path(sys.argv[3])
cancel_attempts = 0

class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        global cancel_attempts
        with request_log.open("a", encoding="utf-8") as log:
            log.write(self.path + "\n")
        fail_once = root.parent / "hls-fail-once"
        if fail_once.exists() and self.path == fail_once.read_text(encoding="ascii"):
            fail_once.unlink()
            self.send_error(503)
            return
        cancellation = root.parent / "hls-cancel.json"
        if cancellation.exists():
            settings = json.loads(cancellation.read_text(encoding="ascii"))
            if self.path == settings["fragment"]:
                cancel_attempts += 1
                if cancel_attempts == 2:
                    # The first missing fragment received its ordinary 404.
                    # Hold its retry until the controller has observed and
                    # cancelled the real consumer; no timing sleep is involved.
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as barrier:
                        barrier.connect(settings["socket"])
                        barrier.sendall(f"RETRY {time.monotonic_ns()}\n".encode("ascii"))
                        barrier.recv(1)
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, _format, *args):
        return

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

class Server(socketserver.TCPServer):
    allow_reuse_address = True

with Server(
    ("127.0.0.1", 0),
    lambda *args, **kwargs: Handler(*args, directory=str(root), **kwargs),
) as server:
    port_file.write_text(str(server.server_address[1]), encoding="ascii")
    server.serve_forever()
PY_SERVER

    python3 "${TEST_ROOT}/server.py" \
        "${TEST_ROOT}/web" "${TEST_ROOT}/port" "${TEST_ROOT}/http-requests.log" &
    SERVER_PID=$!
    for _ in {1..100}; do
        [[ -s ${TEST_ROOT}/port ]] && break
        sleep 0.05
    done
    [[ -s ${TEST_ROOT}/port ]] || {
        (printf 'FAIL: local HTTP server did not publish its port.\n' >&2) || :
        exit 65
    }
    PORT=$(<"${TEST_ROOT}/port")
    readonly PORT

    ARIA2_INVOCATION_LOG="${TEST_ROOT}/aria2-invocations.bin"
    export ARIA2_INVOCATION_LOG REAL_ARIA2
    : >"${ARIA2_INVOCATION_LOG}"

    cat >"${TEST_ROOT}/shim/aria2c" <<'EOF_ARIA2_SHIM'
#!/usr/bin/env bash
set -Eeuo pipefail
case ${1:-} in
--version | --help=#all)
    exec "${REAL_ARIA2:?}" "$@"
    ;;
esac
(($# > 0)) || exit 64
printf '%s\0' "$@" >>"${ARIA2_INVOCATION_LOG:?}"
exec "${REAL_ARIA2:?}" "$@"
EOF_ARIA2_SHIM
    chmod 700 -- "${TEST_ROOT}/shim/aria2c"
    export PATH="${TEST_ROOT}/shim:${PATH}"

    export XDG_RUNTIME_DIR="${TEST_ROOT}/runtime"
    export YTDLP_ARIA2_SKIP_RUNTIME_UPDATE=1
    YTDLP_ARIA2_YTDLP_BIN=$(command -v yt-dlp)
    export YTDLP_ARIA2_YTDLP_BIN
    export YTDLP_DISABLE_REMOTE_EJS=1

    # shellcheck disable=SC2310 # Predicate failure is the assertion result.
    assert_native_fragment_routing "${PROJECT_DIR}/src/download-video.sh" || {
        (printf 'FAIL: native DASH/HLS routing invariant is absent.\n' >&2) || :
        exit 65
    }
}

test_real_direct_audio_scenarios() {
    local audio_final combined_final combined_source_codec cover_final
    local opus_final source_audio_codec source_cover_codec

    # Scenario: direct HTTP must cross the real aria2c boundary.
    : >"${ARIA2_INVOCATION_LOG}"
    run_engine video direct "http://127.0.0.1:${PORT}/av.mp4"
    REAL_DIRECT_FINAL=${RUN_FINAL_FILE}
    [[ -f ${REAL_DIRECT_FINAL} ]] || {
        (printf 'FAIL: direct HTTP result is absent.\n' >&2) || :
        exit 65
    }
    assert_media_streams "${REAL_DIRECT_FINAL}"
    [[ -s ${ARIA2_INVOCATION_LOG} ]] || {
        (printf 'FAIL: direct HTTP transfer did not invoke real aria2c.\n' >&2) || :
        exit 65
    }

    # Scenario: audio mode remains valid and preserves AAC when no conversion is needed.
    : >"${ARIA2_INVOCATION_LOG}"
    source_audio_codec=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=codec_name -of csv=p=0 \
            "${TEST_ROOT}/web/audio.m4a"
    )
    run_engine audio audio "http://127.0.0.1:${PORT}/audio.m4a"
    audio_final=${RUN_FINAL_FILE}
    [[ -f ${audio_final} ]] || {
        (printf 'FAIL: audio result is absent.\n' >&2) || :
        exit 65
    }
    assert_audio_only_codec "${audio_final}" "${source_audio_codec}"
    [[ -s ${ARIA2_INVOCATION_LOG} ]] || {
        (printf 'FAIL: direct audio transfer did not invoke real aria2c.\n' >&2) || :
        exit 65
    }

    # Scenario: Opus/WebM audio-only preserves the source codec without forced conversion.
    : >"${ARIA2_INVOCATION_LOG}"
    REAL_SOURCE_OPUS_CODEC=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=codec_name -of csv=p=0 \
            "${TEST_ROOT}/web/audio-opus.webm"
    )
    [[ ${REAL_SOURCE_OPUS_CODEC} == opus ]] || {
        (printf 'FAIL: generated Opus fixture has unexpected codec: %s.\n' \
            "${REAL_SOURCE_OPUS_CODEC}" >&2) || :
        exit 65
    }
    run_engine audio audio-opus "http://127.0.0.1:${PORT}/audio-opus.webm"
    opus_final=${RUN_FINAL_FILE}
    [[ -f ${opus_final} ]] || {
        (printf 'FAIL: Opus audio result is absent.\n' >&2) || :
        exit 65
    }
    assert_audio_only_codec "${opus_final}" "${REAL_SOURCE_OPUS_CODEC}"
    [[ -s ${ARIA2_INVOCATION_LOG} ]] || {
        (printf 'FAIL: direct Opus transfer did not invoke real aria2c.\n' >&2) || :
        exit 65
    }

    # Scenario: the ba/b fallback extracts audio from combined A/V, removes video,
    # and preserves AAC when yt-dlp can do so without transcoding.
    : >"${ARIA2_INVOCATION_LOG}"
    combined_source_codec=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=codec_name -of csv=p=0 \
            "${TEST_ROOT}/web/av.mp4"
    )
    run_engine audio audio-combined "http://127.0.0.1:${PORT}/av.mp4"
    combined_final=${RUN_FINAL_FILE}
    [[ -f ${combined_final} ]] || {
        (printf 'FAIL: combined-source audio result is absent.\n' >&2) || :
        exit 65
    }
    assert_audio_only_codec "${combined_final}" "${combined_source_codec}"
    [[ -s ${ARIA2_INVOCATION_LOG} ]] || {
        (printf 'FAIL: combined direct transfer did not invoke real aria2c.\n' >&2) || :
        exit 65
    }

    # Scenario: attached-cover audio is valid; v:0 sees the cover while V:0 sees no
    # content-video stream, and the final result retains that distinction.
    source_cover_codec=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=codec_name -of csv=p=0 \
            "${TEST_ROOT}/web/audio-cover.mp3"
    )
    assert_audio_cover_codec "${TEST_ROOT}/web/audio-cover.mp3" "${source_cover_codec}"
    : >"${ARIA2_INVOCATION_LOG}"
    run_engine audio audio-cover "http://127.0.0.1:${PORT}/audio-cover.mp3"
    cover_final=${RUN_FINAL_FILE}
    [[ -f ${cover_final} ]] || {
        (printf 'FAIL: attached-cover audio result is absent.\n' >&2) || :
        exit 65
    }
    assert_audio_cover_codec "${cover_final}" "${source_cover_codec}"
    [[ -s ${ARIA2_INVOCATION_LOG} ]] || {
        (printf 'FAIL: attached-cover direct audio did not invoke real aria2c.\n' >&2) || :
        exit 65
    }
}

test_real_existing_assembled_output() {
    # Only extraction is seeded: real yt-dlp selects formats and the real
    # direct/native downloaders and FFmpeg produce the first completed media.
    python3 -I -B - "${PROJECT_DIR}" "${TEST_ROOT}" "${MEDIA_ROOT}" "${PORT}" \
        "${SIMULATE_NETWORK}" "${SERVER_PID}" <<'PY_EXISTING_ASSEMBLED'
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

project, root, media_root = map(Path, sys.argv[1:4])
base = f"http://127.0.0.1:{sys.argv[4]}"
seed = root / "assembled-seed.json"
shim = root / "assembled-ytdlp"
shim.write_text(
    "#!/usr/bin/python3\nimport os, sys\n"
    "args = sys.argv[1:]\n"
    "if '--batch-file' in args:\n"
    "    index = args.index('--batch-file')\n"
    "    if '$' in args[index + 1]: raise SystemExit('expandable batch path')\n"
    "    del args[index:index + 2]\n"
    "    seed_key = 'ASSEMBLED_SEED' if '--dump-single-json' in args else 'ASSEMBLED_NATIVE_SEED'\n"
    "    args += ['--load-info-json', os.environ.get(seed_key, os.environ['ASSEMBLED_SEED'])]\n"
    "os.execv(os.environ['ASSEMBLED_REAL_YTDLP'], [os.environ['ASSEMBLED_REAL_YTDLP'], *args])\n",
    encoding="utf-8",
)
shim.chmod(0o700)
environment = dict(os.environ, ASSEMBLED_SEED=str(seed),
                   ASSEMBLED_REAL_YTDLP=os.environ["YTDLP_ARIA2_YTDLP_BIN"],
                   YTDLP_ARIA2_YTDLP_BIN=str(shim),
                   F1_TEMPLATE_SENTINEL="EXPANDED_TEMPLATE_VALUE_MUST_NOT_APPEAR")
requests = root / "http-requests.log"
aria2_invocations = Path(os.environ["ARIA2_INVOCATION_LOG"])

def capture_engine(arguments, environment, *, timeout=60, grace=20, cancellation=None,
                   cancel_observed=None):
    # The standalone engine owns separate worker sessions. Killing only its
    # wrapper would bypass their authenticated shutdown and strand downloads.
    process = None
    requested_signal = None
    managed = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
    previous = {}
    preservation = root / "preserve-active-engine"

    def interrupted(number, _frame):
        nonlocal requested_signal
        requested_signal = requested_signal or number

    try:
        for number in managed:
            previous[number] = signal.signal(number, interrupted)
        # Establish preservation before launching anything: a full or unwritable
        # filesystem must fail before there is a worker session to shut down.
        preservation.touch()
        if cancellation is not None:
            environment = cancellation.environment(environment)
        process = subprocess.Popen(arguments, env=environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if cancellation is not None:
            cancellation.register(process)
        deadline = time.monotonic() + timeout
        cancellation_sent = False
        while True:
            if cancellation is not None:
                cancellation.sample(capture_after_term=cancellation_sent)
                if not cancellation_sent and cancellation.ready():
                    identities = cancellation.before_signal(process)
                    if cancel_observed is not None:
                        cancel_observed.extend(identities)
                    process.send_signal(signal.SIGTERM)
                    cancellation_sent = True
            if requested_signal:
                raise SystemExit(128 + requested_signal)
            # Handlers only record intent, including during Popen and exception
            # unwinding. Bounded waits observe it without a reentrant exception
            # being able to jump over child cleanup.
            try:
                stdout, stderr = process.communicate(
                    timeout=max(0, min(0.1, deadline - time.monotonic())),
                )
            except subprocess.TimeoutExpired as error:
                if requested_signal:
                    raise SystemExit(128 + requested_signal)
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(
                        arguments, timeout, output=error.output, stderr=error.stderr,
                    ) from None
                continue
            if requested_signal:
                raise SystemExit(128 + requested_signal)
            if cancellation is not None:
                cancellation.verify_completed(process, stdout, stderr)
            preservation.unlink()
            return subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)
    except BaseException as first:
        def shutdown_warning(message):
            # Keep diagnostics on the original failure if stderr disappears.
            if sys.stderr is not None:
                try:
                    print(message, file=sys.stderr)
                    return
                except (OSError, ValueError):
                    pass
            first.add_note(message)

        # Keep the first failure authoritative while the engine performs its
        # bounded cleanup. A repeated signal asks it to escalate its own groups.
        for number in managed:
            signal.signal(number, signal.SIG_IGN)
        if process is not None:
            try:
                for _ in range(2):
                    if process.poll() is None:
                        process.send_signal(requested_signal or signal.SIGTERM)
                    try:
                        process.communicate(timeout=grace)
                        if cancellation is None or cancellation.quiescent():
                            preservation.unlink()
                        break
                    except subprocess.TimeoutExpired:
                        pass
            except Exception:
                shutdown_warning("Error: engine shutdown observation failed.")
            if preservation.exists():
                shutdown_warning("Error: engine shutdown remains unconfirmed; retaining its fixtures.")
        raise
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)

def media_requests():
    return requests.read_text(encoding="utf-8").splitlines() if requests.exists() else []

def run(scenario, label, output, mode="video"):
    result = root / f"assembled-{scenario}-{label}.result"
    completed = capture_engine(
        ["bash", str(project / "src/download-video.sh"), "--mode", mode,
         "--output-dir", str(output), "--result-file", str(result), base + "/controlled-page"],
        environment,
    )
    (root / f"assembled-{scenario}-{label}.log").write_bytes(completed.stdout + completed.stderr)
    return result, completed

def final_snapshot(final):
    info = final.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns,
            hashlib.sha256(final.read_bytes()).hexdigest())

def check_hls_witness(path, reference):
    assert not path.is_symlink(), "HLS witness replaced by a link"
    current = final_snapshot(path)
    fields = ("device", "inode", "size", "mtime", "ctime", "digest")
    changed = [key for key, old, new in zip(fields, reference, current, strict=True) if old != new]
    assert not changed, ("HLS witness changed", changed)

def create_hls_witness(path, payload):
    with path.open("xb") as stream:
        written = stream.write(payload)
        assert written == len(payload)
        stream.flush()
        os.fsync(stream.fileno())
        created = os.fstat(stream.fileno())
    # A CIFS client can refresh the write timestamps on the first read.
    # Reopen before freezing the baseline, never after starting the engine.
    assert not path.is_symlink()
    observed = path.read_bytes()
    assert observed == payload
    reference = final_snapshot(path)
    assert reference[:3] == (created.st_dev, created.st_ino, len(payload))
    assert reference[-1] == hashlib.sha256(payload).hexdigest()
    check_hls_witness(path, reference)
    return reference

def two_http_streams():
    return [
        {"format_id": "VOF-audio_0-français", "url": base + "/audio.m4a", "ext": "m4a",
         "protocol": "http", "vcodec": "none", "acodec": "aac", "abr": 128},
        {"format_id": "v1", "url": base + "/video-only.mp4", "ext": "mp4",
         "protocol": "http", "vcodec": "h264", "acodec": "none", "height": 90},
    ]

def dash_stream(index, *, audio):
    directory = root / "web" / "dash"
    fragments = [directory / f"init-stream{index}.m4s"]
    fragments.extend(sorted(directory.glob(f"chunk-stream{index}-*.m4s")))
    assert len(fragments) > 1 and all(path.is_file() for path in fragments)
    return {
        "format_id": f"dash{index}", "url": base + "/dash/stream.mpd",
        "ext": "m4a" if audio else "mp4", "protocol": "http_dash_segments",
        "vcodec": "none" if audio else "h264",
        "acodec": "aac" if audio else "none",
        "fragments": [{"url": base + "/dash/" + path.name} for path in fragments],
    }

scenarios = [
    ("direct-two-streams", two_http_streams(), False),
    ("native-http", [{"format_id": "av", "url": base + "/av.mp4",
                      "ext": "mp4", "protocol": "http",
                      "vcodec": "h264", "acodec": "aac"}], True),
    ("native-two-streams", two_http_streams(), True),
    ("native-hls", [{"format_id": "hls", "url": base + "/hls/stream.m3u8",
                     "ext": "mp4", "protocol": "m3u8_native",
                     "vcodec": "h264", "acodec": "aac"}], True),
    ("native-dash", [dash_stream(1, audio=True), dash_stream(0, audio=False)], True),
]
native_http_baseline = None
for scenario, formats, native in scenarios:
    if scenario in {"native-http", "native-two-streams"}:
        # A header outside the replay-safe allowlist selects actual native HTTP.
        for selected_format in formats:
            selected_format["http_headers"] = {"X-Fixture-Native": "1"}
    output = media_root / f"existing-{scenario} 100% 'kept'"
    output.mkdir(mode=0o700)
    if sys.argv[5] == "true":
        output.chmod(0o777)
    metadata = {
        "id": scenario, "title": f"100% 'Existing media' $F1_TEMPLATE_SENTINEL {scenario}",
        "extractor": "generic", "extractor_key": "Generic",
        "webpage_url": base + "/controlled-page", "duration": 3.0,
        "formats": formats,
    }
    seed.write_text(json.dumps(metadata), encoding="utf-8")
    seed.chmod(0o600)
    aria2_invocations.write_bytes(b"")
    before = len(media_requests())
    first_result, first = run(scenario, "first", output)
    assert first.returncode == 0, (scenario, first.stdout, first.stderr)
    downloaded_requests = media_requests()[before:]
    if scenario in {"direct-two-streams", "native-two-streams"}:
        assert sorted(downloaded_requests) == ["/audio.m4a", "/video-only.mp4"]
    elif scenario == "native-http":
        assert downloaded_requests == ["/av.mp4"]
    elif scenario == "native-hls":
        assert "/hls/stream.m3u8" in downloaded_requests
        assert any(path.startswith("/hls/segment-") for path in downloaded_requests)
    else:
        assert sorted(downloaded_requests) == sorted(
            fragment["url"][len(base):]
            for selected_format in formats for fragment in selected_format["fragments"]
        )
    assert bool(aria2_invocations.read_bytes()) != native, (scenario, "wrong downloader")
    final = Path(first_result.read_text().strip())
    assert final.parent == output.resolve() and final.suffix == ".mkv"
    assert not final.is_symlink()
    assert final.stat().st_mode & 0o444 == 0o444, (scenario, "final MKV read permissions")
    assert "$F1_TEMPLATE_SENTINEL" in final.name, "literal title dollar expanded"
    assert environment["F1_TEMPLATE_SENTINEL"] not in final.name, "title expanded environment data"
    original = final_snapshot(final)
    directory_entries = sorted(path.name for path in output.iterdir())
    invocation_snapshot = aria2_invocations.read_bytes()
    for label in ("repeat", "changed-metadata"):
        if label == "changed-metadata":
            metadata["description"] = "Different metadata must not rewrite an existing final."
            seed.write_text(json.dumps(metadata), encoding="utf-8")
        before = len(media_requests())
        result, completed = run(scenario, label, output)
        assert completed.returncode == 1, (scenario, label, completed.returncode,
                                           completed.stdout, completed.stderr)
        assert b"final media destination already exists" in completed.stderr
        assert not result.exists(), "an existing final was reported as a new success"
        assert len(media_requests()) == before, (scenario, "existing final caused media GET requests")
        assert aria2_invocations.read_bytes() == invocation_snapshot, "collision started aria2c"
        assert final_snapshot(final) == original, (scenario, "existing final identity or bytes changed")
        assert sorted(path.name for path in output.iterdir()) == directory_entries, "unused components remain"
    if scenario == "native-http":
        native_http_baseline = (output, dict(metadata), final, original, directory_entries)
    print(f"Real {scenario} repetition and metadata change preserve the existing final without media GETs.")

# Native extraction may refresh its title and ID after PLAN. The preflighted
# basename must remain authoritative even when the refreshed name already exists.
assert native_http_baseline is not None
output, refreshed_metadata, existing_final, existing_snapshot, previous_entries = native_http_baseline
planned_metadata = dict(
    refreshed_metadata,
    id="native-planned-title",
    title="100% 'Planned media' $F1_TEMPLATE_SENTINEL",
)
planned_final = output / f"{planned_metadata['title']} [{planned_metadata['id']}].mkv"
assert not planned_final.exists()
seed.write_text(json.dumps(planned_metadata), encoding="utf-8")
native_seed = root / "assembled-refreshed-seed.json"
native_seed.write_text(json.dumps(refreshed_metadata), encoding="utf-8")
native_seed.chmod(0o600)
environment["ASSEMBLED_NATIVE_SEED"] = str(native_seed)
aria2_invocations.write_bytes(b"")
before = len(media_requests())
result, completed = run("native-title-change", "first", output)
assert completed.returncode == 0, (completed.stdout, completed.stderr)
assert b"[info] native-planned-title: Downloading" in completed.stdout, "native download did not replay its frozen plan"
assert media_requests()[before:] == ["/av.mp4"], "refreshed extraction did not download the planned result"
assert not aria2_invocations.read_bytes(), "refreshed native extraction invoked aria2c"
assert Path(result.read_text().strip()) == planned_final.resolve(), "native title change escaped the checked basename"
assert planned_final.is_file() and not planned_final.is_symlink()
assert final_snapshot(existing_final) == existing_snapshot, "native title change rewrote the other existing final"
assert sorted(path.name for path in output.iterdir()) == sorted([*previous_entries, planned_final.name])
print("Real native title/ID refresh remains bound to PLAN and preserves the other existing final.")
environment.pop("ASSEMBLED_NATIVE_SEED")

# Native audio can be a final file already at the input extension. yt-dlp's
# no-overwrites alone still permits its metadata postprocessor to rewrite it.
for extension, codec, resource in (("m4a", "aac", "audio.m4a"),
                                   ("mp3", "mp3", "audio-cover.mp3")):
    scenario = f"native-audio-{extension}"
    output = media_root / scenario
    output.mkdir(mode=0o700)
    if sys.argv[5] == "true":
        output.chmod(0o777)
    metadata = {
        "id": scenario, "title": f"Existing {extension}",
        "extractor": "generic", "extractor_key": "Generic",
        "webpage_url": base + "/controlled-page", "duration": 2.0,
        "formats": [{"format_id": "audio", "url": base + "/" + resource,
                     "ext": extension, "protocol": "http", "vcodec": "none",
                     "acodec": codec, "http_headers": {"X-Fixture-Native": "1"}}],
    }
    seed.write_text(json.dumps(metadata), encoding="utf-8")
    aria2_invocations.write_bytes(b"")
    first_result, first = run(scenario, "first", output, "audio")
    assert first.returncode == 0, (scenario, first.stdout, first.stderr)
    final = Path(first_result.read_text().strip())
    assert final.parent == output.resolve() and final.suffix == "." + extension
    original = final_snapshot(final)
    entries = sorted(path.name for path in output.iterdir())
    for label in ("repeat", "changed-metadata"):
        if label == "changed-metadata":
            metadata["description"] = "Changed audio metadata must not touch existing media."
            seed.write_text(json.dumps(metadata), encoding="utf-8")
        before = len(media_requests())
        result, completed = run(scenario, label, output, "audio")
        assert completed.returncode == 1, (scenario, label, completed.stdout, completed.stderr)
        assert b"final media destination already exists" in completed.stderr
        assert not result.exists(), "existing audio falsely announced as a new success"
        assert final_snapshot(final) == original, "existing audio bytes or identity changed"
        assert len(media_requests()) == before, "existing audio caused a media GET"
        assert not aria2_invocations.read_bytes(), "native audio invoked aria2"
        assert sorted(path.name for path in output.iterdir()) == entries
    print(f"Real native {extension} repetition/metadata change preserves bytes, identity and timestamps.")
    if extension == "mp3":
        # A refreshed native extraction must not choose another extension and
        # reuse an existing audio file that PLAN did not preflight.
        planned = dict(metadata, formats=[dict(metadata["formats"][0],
                       ext="m4a", acodec="aac", url=base + "/audio.m4a")])
        seed.write_text(json.dumps(planned), encoding="utf-8")
        native_seed.write_text(json.dumps(metadata), encoding="utf-8")
        environment["ASSEMBLED_NATIVE_SEED"] = str(native_seed)
        before = len(media_requests())
        result, completed = run(scenario, "changed-extension", output, "audio")
        assert completed.returncode != 0, "native format refresh bypassed preflight"
        assert not result.exists(), "unplanned audio reported as a new result"
        assert final_snapshot(final) == original, "native format refresh rewrote existing audio"
        assert len(media_requests()) == before, "incompatible refreshed format caused media GET"
        assert sorted(path.name for path in output.iterdir()) == entries
        environment.pop("ASSEMBLED_NATIVE_SEED")
        print("Real native audio extension refresh cannot reuse a different existing final.")

# The destination is literal data, not an environment-variable/template input.
environment["A2_DEFINED"] = "EXPANDED_DESTINATION_MUST_NOT_EXIST"
environment.pop("A2_UNDEFINED", None)
literal_runtime = root / "runtime-${A2_DEFINED}"
literal_runtime.mkdir(mode=0o700)
previous_environment = environment
environment = dict(previous_environment, XDG_RUNTIME_DIR=str(literal_runtime))
for index, literal in enumerate(("$HOME", "${A2_DEFINED}", "$A2_DEFINED",
                                 "${A2_UNDEFINED}", "$A2_UNDEFINED", "100%",
                                 "%(title)s-${A2_DEFINED}-$A2_UNDEFINED-100%")):
    for native in (False, True):
        scenario = f"literal-destination-{index}-{native}"
        output = media_root / scenario / literal
        output.mkdir(mode=0o700, parents=True)
        if sys.argv[5] == "true":
            output.chmod(0o777)
        selected = {"format_id": "audio", "url": base + "/audio.m4a",
                    "ext": "m4a", "protocol": "http", "vcodec": "none", "acodec": "aac"}
        if native:
            selected["http_headers"] = {"X-Fixture-Native": "CaseSensitive"}
        seed.write_text(json.dumps({
            "id": scenario, "title": "Literal destination", "extractor": "generic",
            "extractor_key": "Generic", "webpage_url": base + "/controlled-page",
            "duration": 2.0, "formats": [selected],
        }), encoding="utf-8")
        result, completed = run(scenario, "first", output, "audio")
        assert completed.returncode == 0, (literal, native, completed.stdout, completed.stderr)
        final = Path(result.read_text().strip())
        assert final.is_file() and final.parent == output.resolve(), (literal, final)
        assert sorted(output.parent.iterdir()) == [output], "download created an expanded destination"
environment = previous_environment
assert not os.path.lexists(literal_runtime / f"yt-dlp-aria2-downloader-{os.geteuid()}"), "metadata under expandable root"
assert not (root / f"runtime-{environment['A2_DEFINED']}").exists(), "unexpected metadata expansion"
print("Real native/direct downloads preserve literal dollar/percent destinations.")
# Native-video negative controls contain a different valid medium, with the
# MKV absent. Neither a completed input nor a lone .part conveys ownership.
for extension, codecs in (("mp4", ["-c:v", "libx264", "-c:a", "aac"]),
                          ("webm", ["-c:v", "libvpx-vp9", "-c:a", "libopus"])):
    scenario = "foreign-native-" + extension
    output = media_root / scenario
    output.mkdir(mode=0o700)
    foreign = output / f"Foreign witness [{scenario}].{extension}"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    "color=c=red:s=160x90:r=10", "-f", "lavfi", "-i", "sine=frequency=300",
                    "-t", "1", *codecs, str(foreign)], check=True)
    before_identity = final_snapshot(foreign)
    metadata = {"id": scenario, "title": "Foreign witness", "extractor": "generic",
                "extractor_key": "Generic", "webpage_url": base + "/controlled-page", "duration": 3,
                "formats": [{"format_id": "av", "url": base + "/av.mp4", "ext": extension,
                             "protocol": "http", "vcodec": "h264", "acodec": "aac",
                             "http_headers": {"X-Fixture-Native": "1"}}]}
    seed.write_text(json.dumps(metadata))
    seed.chmod(0o600)
    before = len(media_requests())
    result, completed = run(scenario, "foreign-input", output)
    assert completed.returncode == 1, (completed.returncode, completed.stdout, completed.stderr)
    assert final_snapshot(foreign) == before_identity, "native input bytes/identity/timestamps changed"
    assert not result.exists() and not foreign.with_suffix(".mkv").exists(), "foreign media became a false success"
    assert len(media_requests()) == before, "native input collision caused a transfer"
    print(f"Native {extension} foreign-media witness preserved before transfer/postprocessing.")


# A native preference is not an argv confidentiality boundary: yt-dlp can
# select FFmpeg for live HLS before applying that preference. Observe the real
# child with synthetic values; the witness refuses network inputs before I/O
# and delegates only local postprocessing/version probes to the real FFmpeg.
privacy_root = root / "hls-argv"
privacy_root.mkdir(mode=0o700)
spy_dir = privacy_root / "bin"
spy_dir.mkdir(mode=0o700)
spy_log = privacy_root / "ffmpeg-argv.jsonl"
spy = spy_dir / "ffmpeg"
spy.write_text(
    "#!/usr/bin/python3\n"
    "import json, os, sys\n"
    "with open(os.environ['HLS_FFMPEG_LOG'], 'a', encoding='utf-8') as log:\n"
    "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
    "if any(arg.startswith(('http://', 'https://')) for arg in sys.argv[1:]):\n"
    "    raise SystemExit(93)\n"
    "os.execv(os.environ['HLS_REAL_FFMPEG'], [os.environ['HLS_REAL_FFMPEG'], *sys.argv[1:]])\n",
    encoding="utf-8",
)
spy.chmod(0o700)
privacy_environment = dict(environment, HLS_FFMPEG_LOG=str(spy_log),
                           HLS_REAL_FFMPEG=shutil.which("ffmpeg"),
                           PATH=str(spy_dir) + os.pathsep + environment["PATH"])
url_token = "SYNTHETIC_HLS_URL_7ca1"
auth_token = "SYNTHETIC_HLS_AUTH_9d03"
cookie_token = "SYNTHETIC_HLS_COOKIE_4a52"
private_url = base + "/hls/stream.m3u8?sentinel=" + url_token
private_headers = {"Authorization": "Bearer " + auth_token,
                   "Cookie": "qualification=" + cookie_token}


def ffmpeg_arguments():
    return [json.loads(line) for line in spy_log.read_text().splitlines()] if spy_log.exists() else []


def hls_metadata(label, url, headers, *, live):
    result = {"id": label, "title": "Confidential HLS", "extractor": "generic",
              "extractor_key": "Generic", "is_live": live,
              "live_status": "is_live" if live else "not_live",
              "formats": [{"format_id": "hls", "url": url, "ext": "mp4",
                           "protocol": "m3u8_native", "vcodec": "h264", "acodec": "aac",
                           "http_headers": headers}]}
    if not live:
        result["duration"] = 3.0
    return result


# Negative control: the real yt-dlp CLI must actually reach the refusing
# FFmpeg witness with the private arguments. No application guard is involved
# in this control; it qualifies the dependency behavior being defended against.
seed.write_text(json.dumps(hls_metadata("selection-control", private_url,
                                        private_headers, live=True)), encoding="utf-8")
spy_log.write_text("")
oracle = capture_engine(
    [environment["ASSEMBLED_REAL_YTDLP"], "--ignore-config", "--no-plugin-dirs",
     "--no-update", "--no-playlist", "--downloader", "dash,m3u8:native",
     "--ffmpeg-location", str(spy_dir), "--load-info-json", str(seed),
     "--output", str(privacy_root / "selection-control.%(ext)s")],
    privacy_environment,
)
remote_invocations = [args for args in ffmpeg_arguments() if private_url in args]
assert oracle.returncode != 0 and remote_invocations, "real live HLS selection did not reach the FFmpeg witness"
assert any(auth_token in arg for args in remote_invocations for arg in args), "live selection control lost its authorization witness"
assert any(cookie_token in arg for args in remote_invocations for arg in args), "live selection control lost its cookie witness"
assert not list(privacy_root.glob("selection-control.*")), "refusing FFmpeg witness created media"

# Positive control: the same private values on VOD remain entirely within the
# native transfer. FFmpeg may postprocess local files but receives no secret.
output = media_root / "hls-private-vod"
output.mkdir(mode=0o700)
if sys.argv[5] == "true":
    output.chmod(0o777)
seed.write_text(json.dumps(hls_metadata("private-vod", private_url,
                                        private_headers, live=False)), encoding="utf-8")
spy_log.write_text("")
result = privacy_root / "vod.result"
before = len(media_requests())
completed = capture_engine(
    ["bash", str(project / "src/download-video.sh"), "--mode", "video",
     "--output-dir", str(output), "--result-file", str(result), base + "/controlled-page"],
    privacy_environment,
)
assert completed.returncode == 0 and result.exists(), "private VOD HLS no longer succeeds"
assert any(path.startswith("/hls/segment-") for path in media_requests()[before:]), "VOD HLS did not use its real native fragment transfer"
assert any("-i" in args for args in ffmpeg_arguments()), "VOD control did not exercise FFmpeg postprocessing"
assert not any(secret in arg for args in ffmpeg_arguments() for arg in args
               for secret in (url_token, auth_token, cookie_token)), "private VOD data reached FFmpeg argv"
assert not any(arg.startswith(("http://", "https://")) for args in ffmpeg_arguments()
               for arg in args), "VOD HLS used FFmpeg as a network downloader"

# yt-dlp delegates this encryption method after it reads the media playlist, so
# the metadata alone cannot reveal it. The transfer must fail without FFmpeg.
hls_root = root / "web" / "hls"
delegated_playlist = hls_root / "sample-aes.m3u8"
delegated_playlist.write_text((hls_root / "stream.m3u8").read_text(encoding="utf-8").replace(
    "#EXTINF:", '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="sample.key"\n#EXTINF:', 1), encoding="utf-8")
delegated_url = base + "/hls/sample-aes.m3u8?sentinel=" + url_token
seed.write_text(json.dumps(hls_metadata("delegated-control", delegated_url,
                                        private_headers, live=False)), encoding="utf-8")
spy_log.write_text("")
oracle = capture_engine(
    [environment["ASSEMBLED_REAL_YTDLP"], "--ignore-config", "--no-plugin-dirs",
     "--no-update", "--no-playlist", "--downloader", "dash,m3u8:native",
     "--ffmpeg-location", str(spy_dir), "--load-info-json", str(seed),
     "--output", str(privacy_root / "delegated-control.%(ext)s")],
    privacy_environment,
)
assert oracle.returncode != 0 and any(delegated_url in args for args in ffmpeg_arguments()), \
    "the encrypted playlist did not reach the FFmpeg witness"
output = media_root / "hls-delegated-refused"
output.mkdir(mode=0o700)
if sys.argv[5] == "true":
    output.chmod(0o777)
seed.write_text(json.dumps(hls_metadata("delegated-vod", delegated_url,
                                        private_headers, live=False)), encoding="utf-8")
spy_log.write_text("")
result = privacy_root / "delegated.result"
completed = capture_engine(
    ["bash", str(project / "src/download-video.sh"), "--mode", "video",
     "--output-dir", str(output), "--result-file", str(result), base + "/controlled-page"],
    privacy_environment,
)
assert completed.returncode != 0 and b"YTDLP_FFMPEG_REFUSED" in completed.stderr, \
    "the delegated HLS stream was not refused"
assert not any("-i" in args for args in ffmpeg_arguments()), "delegated HLS reached an FFmpeg media invocation"
assert not result.exists() and not list(output.iterdir()), "refused delegated HLS left media or a success record"
assert not any(secret.encode() in completed.stdout + completed.stderr
               for secret in (url_token, auth_token, cookie_token)), "delegated refusal disclosed a private value"

for label, url, headers, status_only in (
        ("url", private_url, {}, False),
        ("authorization", base + "/hls/stream.m3u8", {"Authorization": "Bearer " + auth_token}, False),
        ("both", private_url, private_headers, False),
        ("public", base + "/hls/stream.m3u8", {}, False),
        ("status-only", private_url, private_headers, True)):
    output = media_root / ("hls-live-refused-" + label)
    output.mkdir(mode=0o700)
    if sys.argv[5] == "true":
        output.chmod(0o777)
    witness = output / "unrelated-user-file.txt"
    initial = create_hls_witness(witness, b"Pre-existing user bytes must remain unchanged.\n")
    metadata = hls_metadata("live-" + label, url, headers, live=True)
    if status_only:
        metadata.pop("is_live")
    seed.write_text(json.dumps(metadata), encoding="utf-8")
    spy_log.write_text("")
    result = privacy_root / (label + ".result")
    before = len(media_requests())
    completed = capture_engine(
        ["bash", str(project / "src/download-video.sh"), "--mode", "video",
         "--output-dir", str(output), "--result-file", str(result), base + "/controlled-page"],
        privacy_environment,
    )
    assert not any("-i" in args for args in ffmpeg_arguments()), "unsafe live HLS reached an FFmpeg media invocation"
    assert completed.returncode == 65 and b"HLS_LIVE_UNSAFE" in completed.stderr, "live HLS was not explicitly refused before media"
    assert len(media_requests()) == before, "refused live HLS requested media"
    assert not result.exists(), "refused live HLS published a success record"
    assert sorted(output.iterdir()) == [witness], "refused live HLS left or removed destination files"
    check_hls_witness(witness, initial)
    assert not any(secret.encode() in completed.stdout + completed.stderr
                   for secret in (url_token, auth_token, cookie_token)), "live refusal disclosed a private diagnostic value"
print("Real HLS selection exposes the controlled baseline; live refusal precedes FFmpeg, while private VOD stays native.")

# A missing middle fragment must fail even when later media and both streams
# remain decodable. The source is restored to prove that a retry can complete.
hls_environment = dict(environment, YTDLP_ARIA2_YTDLP_BIN=environment["ASSEMBLED_REAL_YTDLP"])
hls_url = base + "/hls/stream.m3u8"
local_hls_output = sys.argv[5] != "true" and media_root.resolve() == (root / "output").resolve()
segments = sorted((root / "web" / "hls").glob("segment-*.ts"))
assert len(segments) >= 3
missing = segments[1]
saved = root / "missing-hls-fragment.ts"
output = media_root / "hls-missing-fragment"
output.mkdir(mode=0o700)
if sys.argv[5] == "true":
    output.chmod(0o777)
witness = output / "unrelated-user-file.txt"
original_witness = create_hls_witness(witness, b"unchanged user file\n")
result = root / "missing-fragment.result"
missing.rename(saved)
try:
    before = len(media_requests())
    completed = capture_engine(
        ["bash", str(project / "src/download-video.sh"), "--mode", "video",
         "--machine-progress", "--output-dir", str(output), "--result-file", str(result),
         hls_url], hls_environment, timeout=100,
    )
    attempts = media_requests()[before:].count("/hls/" + missing.name)
    assert attempts > 1, ("fragment was not retried", attempts)
    assert completed.returncode != 0, "missing middle HLS fragment was reported successful"
    assert not result.exists(), "missing HLS fragment published a success record"
    assert all(b"Download completed successfully." not in stream for stream in (completed.stdout, completed.stderr))
    assert not list(output.glob("*.mkv")), "missing HLS fragment published final media"
    if local_hls_output:
        assert list(output.glob("*.part")) and list(output.glob("*.ytdl")), "resumable HLS state was not retained"
    check_hls_witness(witness, original_witness)
finally:
    saved.rename(missing)
restart_before = len(media_requests())
completed = capture_engine(
    ["bash", str(project / "src/download-video.sh"), "--mode", "video",
     "--machine-progress", "--output-dir", str(output), "--result-file", str(result),
     hls_url], hls_environment, timeout=100,
)
assert completed.returncode == 0 and result.exists(), (completed.returncode, completed.stderr)
restart_requests = media_requests()[restart_before:]
assert "/hls/" + missing.name in restart_requests
if local_hls_output:
    assert "/hls/" + segments[0].name not in restart_requests, "completed fragment was fetched again"
assert Path(result.read_text().strip()).is_file()
check_hls_witness(witness, original_witness)
print("Missing middle HLS fragment fails after retries; repaired source succeeds and preserves user data.")
if local_hls_output:
    print("Local HLS retry resumes its previously acquired fragment.")

# Terminal loss is equally fatal; a temporary loss must retain normal retries.
for label, fragment, mode, transient in (
        ("terminal", segments[-1], "video", False),
        ("missing-audio", segments[1], "audio", False),
        ("temporary-audio", segments[1], "audio", True)):
    output = media_root / ("hls-" + label)
    output.mkdir(mode=0o700)
    if sys.argv[5] == "true":
        output.chmod(0o777)
    result = root / ("hls-" + label + ".result")
    saved = root / ("hls-" + label + ".ts")
    marker = root / "hls-fail-once"
    before = len(media_requests())
    if transient:
        marker.write_text("/hls/" + fragment.name, encoding="ascii")
    else:
        fragment.rename(saved)
    try:
        completed = capture_engine(
            ["bash", str(project / "src/download-video.sh"), "--mode", mode,
             "--machine-progress", "--output-dir", str(output), "--result-file", str(result),
             hls_url], hls_environment, timeout=100,
        )
    finally:
        if saved.exists():
            saved.rename(fragment)
        marker.unlink(missing_ok=True)
    attempts = media_requests()[before:].count("/hls/" + fragment.name)
    assert attempts > 1, (label, "fragment was not retried", attempts)
    if transient:
        assert completed.returncode == 0 and result.exists(), (label, completed.returncode)
        assert Path(result.read_text().strip()).is_file()
    else:
        assert completed.returncode != 0 and not result.exists(), label
        assert all(b"Download completed successfully." not in stream for stream in (completed.stdout, completed.stderr))
        assert not list(output.glob("*.mkv")), "missing fragment published final media"
        assert not list(output.glob("*.m4a")), "missing audio fragment published final media"
print("Missing terminal video and audio HLS fail; temporary audio loss succeeds after retry.")

# Keep a real retry outstanding while observing its owned native consumer.
# Subreaping belongs only to this sequential test controller, not the engine.
witness_spec = importlib.util.spec_from_file_location(
    "hls_cancellation_witness", project / "tests/hls-cancellation-witness.py")
witness_module = importlib.util.module_from_spec(witness_spec)
witness_spec.loader.exec_module(witness_module)
output = media_root / "hls-cancel-retry"
output.mkdir(mode=0o700)
if sys.argv[5] == "true":
    output.chmod(0o777)
result = root / "hls-cancel-retry.result"
saved = root / "hls-cancel-retry.ts"
missing.rename(saved)
observed = []
witness = witness_module.CancellationWitness(
    root, "/hls/" + missing.name, hls_environment["YTDLP_ARIA2_YTDLP_BIN"], int(sys.argv[6]),
    result=result, output=output)
try:
    completed = capture_engine(
        ["bash", str(project / "src/download-video.sh"), "--mode", "video",
         "--machine-progress", "--output-dir", str(output), "--result-file", str(result),
         hls_url], hls_environment, timeout=100, cancel_observed=observed,
        cancellation=witness,
    )
finally:
    witness.close(primary=sys.exception(), restore=(saved, missing))
assert completed.returncode == 143, ("cancellation status", completed.returncode)
assert observed, "no descendant observed during fragment transfer"
assert not result.exists() and not list(output.glob("*.mkv"))
assert all(b"Download completed successfully." not in stream for stream in (completed.stdout, completed.stderr))
print("Cancellation during HLS fragment retry stops without publishing a successful result.")


PY_EXISTING_ASSEMBLED
}

test_real_media_validation_mutations() {
    local extract_audio_count mutated_cover_dir mutated_cover_engine
    local inspection_status=0
    local mutated_cover_result mutated_cover_status mutated_no_extract_cover_dir
    local mutated_no_extract_cover_result mutated_no_extract_cover_status
    local mutated_no_extract_dir mutated_no_extract_engine mutated_no_extract_result
    local mutated_no_extract_status val001_audio_index val001_full_packets
    local val001_log val001_mutant val001_output_dir val001_result val001_status
    local val001_truncated val001_truncated_packets val001_video_index

    # Mutation tests execute temporary copies of the engine. Keep the private
    # aria2 planning helper beside those copies so direct HTTP reaches the
    # intended mutated validation logic instead of failing dependency discovery.
    cp -- "${PROJECT_DIR}/src/private-aria2-plan.py" "${TEST_ROOT}/private-aria2-plan.py"
    chmod 644 -- "${TEST_ROOT}/private-aria2-plan.py"
    cp -- "${PROJECT_DIR}/src/private-process-supervisor.py" \
        "${PROJECT_DIR}/src/private-process-signals.sh" "${TEST_ROOT}/"

    # VAL-001 regression: create a clean physical truncation that still exposes
    # both expected streams and retains fewer content-video packets. A temporary
    # engine injects it immediately before final validation. The production
    # packet-tail consistency gate must reject it and withhold the result-file.
    val001_truncated="${TEST_ROOT}/val001-truncated.mkv"
    python3 - "${REAL_DIRECT_FINAL}" "${val001_truncated}" <<'PY_VAL001_TRUNCATE'
import sys
from pathlib import Path

source = Path(sys.argv[1])
target = Path(sys.argv[2])
payload = source.read_bytes()
if len(payload) < 1024:
    raise SystemExit("VAL-001 source fixture is unexpectedly small")
target.write_bytes(payload[: max(1, len(payload) // 2)])
PY_VAL001_TRUNCATE

    val001_video_index=$(
        ffprobe -v error -select_streams V:0 \
            -show_entries stream=index -of csv=p=0 "${val001_truncated}" 2>/dev/null
    )
    val001_audio_index=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=index -of csv=p=0 "${val001_truncated}" 2>/dev/null
    )
    val001_full_packets=$(
        ffprobe -v error -select_streams V:0 -count_packets \
            -show_entries stream=nb_read_packets -of csv=p=0 "${REAL_DIRECT_FINAL}"
    )
    val001_truncated_packets=$(
        ffprobe -v error -select_streams V:0 -count_packets \
            -show_entries stream=nb_read_packets -of csv=p=0 \
            "${val001_truncated}" 2>/dev/null
    )

    [[ ${val001_video_index} =~ ^[0-9]+$ &&
        ${val001_audio_index} =~ ^[0-9]+$ &&
        ${val001_full_packets} =~ ^[0-9]+$ &&
        ${val001_truncated_packets} =~ ^[0-9]+$ &&
        ${val001_truncated_packets} -lt ${val001_full_packets} ]] || {
        (printf '%s\n' \
            'FAIL: VAL-001 clean-truncation fixture is not structurally suitable.' >&2) || :
        exit 65
    }

    val001_mutant="${TEST_ROOT}/download-video-val001-mutant.sh"
    cp -- "${PROJECT_DIR}/src/download-video.sh" "${val001_mutant}"
    python3 - "${val001_mutant}" <<'PY_VAL001_MUTATE'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
needle = "    emit_machine_postprocess started MediaValidation\n"
if text.count(needle) != 1:
    raise SystemExit(
        f"VAL-001 mutation expected one validation anchor; found {text.count(needle)}"
    )
injection = """    if [[ -n ${VAL001_REPLACEMENT:-} ]]; then
        cp -- "${VAL001_REPLACEMENT}" "${final_media_path}" || {
            error 'VAL-001 fixture injection failed.'
            exit 70
        }
    fi

"""
path.write_text(text.replace(needle, injection + needle, 1), encoding="utf-8")
PY_VAL001_MUTATE
    chmod 700 -- "${val001_mutant}"

    val001_output_dir="${TEST_ROOT}/output/val001-tail"
    val001_result="${TEST_ROOT}/val001-tail.result"
    val001_log="${TEST_ROOT}/val001-tail.stdout"
    mkdir -p -- "${val001_output_dir}"
    val001_status=0
    VAL001_REPLACEMENT="${val001_truncated}" \
        bash "${val001_mutant}" \
        --mode video \
        --output-dir "${val001_output_dir}" \
        --result-file "${val001_result}" \
        "http://127.0.0.1:${PORT}/av.mp4" \
        >"${val001_log}" 2>&1 || val001_status=$?

    assert_real_media_refusal "${val001_status}" "${val001_result}" \
        "${val001_log}" tail-inconsistent
    printf '%s\n' \
        'Expected regression detected: metadata-parseable clean truncation was rejected.'

    # Mutation test: make the combined summary treat attached pictures as content
    # video. The valid attached-cover fixture must then be rejected, proving this
    # test protects the content-video distinction.
    mutated_cover_engine="${TEST_ROOT}/download-video-cover-mutated.sh"
    cp -- "${PROJECT_DIR}/src/download-video.sh" "${mutated_cover_engine}"
    python3 - "${mutated_cover_engine}" <<'PY_COVER_MUTATION'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
old_guard = '        if attached_pic == 0:\n'
new_guard = '        if attached_pic >= 0:\n'
if text.count(old_guard) != 1:
    raise SystemExit(
        "expected exactly one attached-picture summary guard; "
        f"found {text.count(old_guard)}"
    )

path.write_text(text.replace(old_guard, new_guard, 1), encoding="utf-8")
PY_COVER_MUTATION
    mutated_cover_dir="${TEST_ROOT}/output/audio-cover-mutated"
    mutated_cover_result="${TEST_ROOT}/audio-cover-mutated.result"
    mkdir -p -- "${mutated_cover_dir}"
    rm -f -- "${mutated_cover_result}"
    set +e
    bash "${mutated_cover_engine}" \
        --mode audio \
        --output-dir "${mutated_cover_dir}" \
        --result-file "${mutated_cover_result}" \
        "http://127.0.0.1:${PORT}/audio-cover.mp3" \
        >"${TEST_ROOT}/audio-cover-mutated.stdout" 2>&1
    mutated_cover_status=$?
    set -e
    assert_real_media_refusal "${mutated_cover_status}" \
        "${mutated_cover_result}" \
        "${TEST_ROOT}/audio-cover-mutated.stdout" unexpected-content-video
    printf 'Expected mutation detected: attached cover art was treated as content video.\n'

    # Mutation test: remove --extract-audio from a temporary engine copy. The
    # combined A/V source then remains A/V, and final validation must reject it
    # with EX_DATAERR instead of publishing an audio success result.
    mutated_no_extract_engine="${TEST_ROOT}/download-video-no-extract-mutated.sh"
    cp -- "${PROJECT_DIR}/src/download-video.sh" "${mutated_no_extract_engine}"
    extract_audio_count=$(LC_ALL=C grep -Ec '^[[:space:]]*--extract-audio[[:space:]]*$' \
        "${mutated_no_extract_engine}") || inspection_status=$?
    if ((inspection_status > 1)); then
        (printf 'FAIL: unable to inspect the audio extraction target.\n' >&2) || :
        exit 65
    fi
    if [[ ${extract_audio_count} != 1 ]]; then
        (printf 'FAIL: no-extract mutation expected one target; found %s.\n' \
            "${extract_audio_count}" >&2) || :
        exit 65
    fi
    inspection_status=0
    LC_ALL=C sed -i '/^[[:space:]]*--extract-audio[[:space:]]*$/d' "${mutated_no_extract_engine}"
    if LC_ALL=C grep -E '^[[:space:]]*--extract-audio[[:space:]]*$' "${mutated_no_extract_engine}" >/dev/null; then
        (printf 'FAIL: unable to create the no-extract audio mutation.\n' >&2) || :
        exit 65
    else
        inspection_status=$?
    fi
    if ((inspection_status != 1)); then
        (printf 'FAIL: unable to inspect the no-extract mutation.\n' >&2) || :
        exit 65
    fi
    mutated_no_extract_dir="${TEST_ROOT}/output/audio-no-extract-mutated"
    mutated_no_extract_result="${TEST_ROOT}/audio-no-extract-mutated.result"
    mkdir -p -- "${mutated_no_extract_dir}"
    rm -f -- "${mutated_no_extract_result}"
    set +e
    bash "${mutated_no_extract_engine}" \
        --mode audio \
        --output-dir "${mutated_no_extract_dir}" \
        --result-file "${mutated_no_extract_result}" \
        "http://127.0.0.1:${PORT}/av.mp4" \
        >"${TEST_ROOT}/audio-no-extract-mutated.stdout" 2>&1
    mutated_no_extract_status=$?
    set -e
    assert_real_media_refusal "${mutated_no_extract_status}" \
        "${mutated_no_extract_result}" \
        "${TEST_ROOT}/audio-no-extract-mutated.stdout" unexpected-content-video

    # Negative control: an attached cover must not hide a real content-video
    # stream. Reuse the no-extract mutant so A/V+cover reaches final validation.
    mutated_no_extract_cover_dir="${TEST_ROOT}/output/audio-no-extract-cover-mutated"
    mutated_no_extract_cover_result="${TEST_ROOT}/audio-no-extract-cover-mutated.result"
    mkdir -p -- "${mutated_no_extract_cover_dir}"
    rm -f -- "${mutated_no_extract_cover_result}"
    set +e
    bash "${mutated_no_extract_engine}" \
        --mode audio \
        --output-dir "${mutated_no_extract_cover_dir}" \
        --result-file "${mutated_no_extract_cover_result}" \
        "http://127.0.0.1:${PORT}/av-cover.mp4" \
        >"${TEST_ROOT}/audio-no-extract-cover-mutated.stdout" 2>&1
    mutated_no_extract_cover_status=$?
    set -e
    assert_real_media_refusal "${mutated_no_extract_cover_status}" \
        "${mutated_no_extract_cover_result}" \
        "${TEST_ROOT}/audio-no-extract-cover-mutated.stdout" unexpected-content-video
}

test_real_fragment_routing_and_mutations() {
    local dash_final hls_final mutated_audio_codec mutated_audio_engine
    local mutated_audio_final mutated_engine mutation_diagnostic mutation_status
    local video_only_status
    local inspection_status=0

    # Scenario: HLS fragments stay on yt-dlp's native downloader.
    : >"${ARIA2_INVOCATION_LOG}"
    run_engine video hls "http://127.0.0.1:${PORT}/hls/stream.m3u8"
    hls_final=${RUN_FINAL_FILE}
    [[ -f ${hls_final} ]] || {
        (printf 'FAIL: HLS result is absent.\n' >&2) || :
        exit 65
    }
    assert_media_streams "${hls_final}"
    [[ -f ${ARIA2_INVOCATION_LOG} && ! -L ${ARIA2_INVOCATION_LOG} && ! -s ${ARIA2_INVOCATION_LOG} ]] || {
        (printf 'FAIL: aria2c was invoked for native HLS fragments.\n' >&2) || :
        exit 65
    }

    # Scenario: DASH fragments stay on yt-dlp's native downloader.
    : >"${ARIA2_INVOCATION_LOG}"
    run_engine video dash "http://127.0.0.1:${PORT}/dash/stream.mpd"
    dash_final=${RUN_FINAL_FILE}
    [[ -f ${dash_final} ]] || {
        (printf 'FAIL: DASH result is absent.\n' >&2) || :
        exit 65
    }
    assert_media_streams "${dash_final}"
    [[ -f ${ARIA2_INVOCATION_LOG} && ! -L ${ARIA2_INVOCATION_LOG} && ! -s ${ARIA2_INVOCATION_LOG} ]] || {
        (printf 'FAIL: aria2c was invoked for native DASH fragments.\n' >&2) || :
        exit 65
    }

    # Contract check: structural validation remains part of real-tool qualification.
    rm -f -- "${TEST_ROOT}/video-only.result"
    set +e
    bash "${PROJECT_DIR}/src/download-video.sh" \
        --mode video \
        --output-dir "${TEST_ROOT}/output" \
        --result-file "${TEST_ROOT}/video-only.result" \
        "http://127.0.0.1:${PORT}/video-only.mp4" \
        >"${TEST_ROOT}/video-only.stdout" 2>&1
    video_only_status=$?
    set -e
    assert_real_media_refusal "${video_only_status}" "${TEST_ROOT}/video-only.result" \
        "${TEST_ROOT}/video-only.stdout" missing-audio

    # Mutation test: deleting the protocol-specific override must be detected.
    mutated_engine="${TEST_ROOT}/download-video-mutated.sh"
    cp -- "${PROJECT_DIR}/src/download-video.sh" "${mutated_engine}"
    sed -i "/--downloader 'dash,m3u8:native'/d" "${mutated_engine}"
    # shellcheck disable=SC2310 # Predicate success means the mutation escaped detection.
    if assert_native_fragment_routing "${mutated_engine}"; then
        (printf 'FAIL: routing mutation was not detected.\n' >&2) || :
        exit 65
    else
        inspection_status=$?
    fi
    if ((inspection_status != 1)); then
        (printf 'FAIL: unable to inspect the routing mutation.\n' >&2) || :
        exit 65
    fi

    # Mutation test: forcing MP3 in a temporary engine copy must be caught by the
    # Opus codec-preservation assertion. The repository source is never changed.
    mutated_audio_engine="${TEST_ROOT}/download-video-audio-mutated.sh"
    cp -- "${PROJECT_DIR}/src/download-video.sh" "${mutated_audio_engine}"
    python3 - "${mutated_audio_engine}" <<'PY_FORCE_MP3'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
needle = "--audio-format best"
count = text.count(needle)
if count != 1:
    raise SystemExit(
        f"forced-MP3 mutation expected exactly one {needle!r}; found {count}"
    )
path.write_text(text.replace(needle, "--audio-format mp3", 1), encoding="utf-8")
PY_FORCE_MP3
    grep -Fq -- '--audio-format mp3' "${mutated_audio_engine}" || {
        (printf 'FAIL: unable to create the forced-MP3 audio mutation.\n' >&2) || :
        exit 65
    }
    : >"${ARIA2_INVOCATION_LOG}"
    run_engine audio audio-opus-mutated \
        "http://127.0.0.1:${PORT}/audio-opus.webm" "${mutated_audio_engine}"
    mutated_audio_final=${RUN_FINAL_FILE}
    mutation_diagnostic="${TEST_ROOT}/audio-mutation.expected.stderr"
    set +e
    assert_audio_only_codec \
        "${mutated_audio_final}" "${REAL_SOURCE_OPUS_CODEC}" \
        2>"${mutation_diagnostic}"
    mutation_status=$?
    set -e
    if ((mutation_status != 65)); then
        (printf 'FAIL: forced-MP3 mutation returned %d instead of 65.\n' "${mutation_status}" >&2) || :
        exit 65
    fi
    mutated_audio_codec=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=codec_name -of csv=p=0 \
            "${mutated_audio_final}"
    )
    [[ ${mutated_audio_codec} == mp3 ]] || {
        (printf 'FAIL: forced-MP3 mutation did not produce MP3 as expected; got %s.\n' \
            "${mutated_audio_codec}" >&2) || :
        exit 65
    }
    grep -Fq -- 'audio codec changed from opus to mp3' "${mutation_diagnostic}" || {
        (printf 'FAIL: forced-MP3 mutation failed for an unexpected reason.\n' >&2) || :
        sed -n '1,120p' -- "${mutation_diagnostic}" >&2 || true
        exit 65
    }
    printf 'Expected mutation detected: forced MP3 was rejected by Opus preservation.\n'
}

verify_cifs_directory() {
    local directory=$1
    local descriptor=$2

    # Inspect the opened inode independently of the production classifier.
    # Holding this descriptor also prevents replacement/inode reuse from
    # turning a changed visible destination into a successful qualification.
    python3 -I -B - "${directory}" "${descriptor}" <<'PY_CIFS_DIRECTORY'
import ctypes
import os
import stat
import sys

path, raw_descriptor = sys.argv[1:]
try:
    descriptor = int(raw_descriptor)
    opened = os.fstat(descriptor)
    visible = os.stat(path, follow_symlinks=False)
    if (not stat.S_ISDIR(visible.st_mode)
            or (visible.st_dev, visible.st_ino) != (opened.st_dev, opened.st_ino)):
        raise ValueError("directory identity changed")
    libc = ctypes.CDLL(None, use_errno=True)
    buffer = ctypes.create_string_buffer(256)
    libc.fstatfs.argtypes = [ctypes.c_int, ctypes.c_void_p]
    libc.fstatfs.restype = ctypes.c_int
    if libc.fstatfs(descriptor, ctypes.byref(buffer)) != 0:
        raise OSError(ctypes.get_errno(), "filesystem observation failed")
    filesystem = ctypes.c_ulong.from_buffer(buffer).value
    if filesystem not in (0xff534d42, 0xfe534d42):
        print(f"CIFS qualification: NOT EXECUTED (filesystem=0x{filesystem:x} is not CIFS/SMB2).",
              file=sys.stderr)
        raise SystemExit(77)
except OSError as error:
    print(f"CIFS qualification: NOT EXECUTED (filesystem observation errno={error.errno}).",
          file=sys.stderr)
    raise SystemExit(77)
except ValueError:
    print("CIFS qualification: NOT EXECUTED (directory identity changed).", file=sys.stderr)
    raise SystemExit(77)
PY_CIFS_DIRECTORY
}

parse_qualification_arguments() {
    local allocated_directory=''

    while (($# > 0)); do
        case $1 in
            --simulate-network)
                SIMULATE_NETWORK=true
                ;;
            --network-destination)
                [[ -n ${2:-} && -z ${NETWORK_DESTINATION} ]] || {
                    (printf 'Error: --network-destination requires one nonempty test directory.\n' >&2) || :
                    return 64
                }
                NETWORK_DESTINATION=$2
                # A trailing slash can otherwise make -L follow the final symlink.
                while [[ ${NETWORK_DESTINATION} == */ && ${NETWORK_DESTINATION} != / ]]; do
                    NETWORK_DESTINATION=${NETWORK_DESTINATION%/}
                done
                shift
                ;;
            *)
                (printf 'Error: unknown qualification option: %s\n' "$1" >&2) || :
                return 64
                ;;
        esac
        shift
    done
    if [[ ${SIMULATE_NETWORK} == true && -n ${NETWORK_DESTINATION} ]]; then
        (printf 'Error: --simulate-network and --network-destination are mutually exclusive.\n' >&2) || :
        return 64
    fi
    if [[ -n ${NETWORK_DESTINATION} ]]; then
        [[ ${NETWORK_DESTINATION} == /* && -d ${NETWORK_DESTINATION} &&
            ! -L ${NETWORK_DESTINATION} ]] || {
            (printf 'CIFS qualification: NOT EXECUTED (test directory must be absolute and physical).\n' >&2) || :
            return 64
        }
        if ! { exec {NETWORK_DESTINATION_FD}<"${NETWORK_DESTINATION}"; } 2>/dev/null; then
            (printf 'CIFS qualification: NOT EXECUTED (test directory cannot be opened).\n' >&2) || :
            return 77
        fi
        verify_cifs_directory "${NETWORK_DESTINATION}" "${NETWORK_DESTINATION_FD}"
        # Allocate relative to the authenticated parent even if its visible
        # path changes between the probe and creation. Never clean the share.
        allocated_directory=$(mktemp -d --tmpdir="/proc/self/fd/${NETWORK_DESTINATION_FD}" \
            'yt-dlp-network-qualification.XXXXXXXX')
        MEDIA_ROOT="${NETWORK_DESTINATION%/}/${allocated_directory##*/}"
        exec {NETWORK_MEDIA_FD}<"${allocated_directory}"
        verify_cifs_directory "${NETWORK_DESTINATION}" "${NETWORK_DESTINATION_FD}"
        verify_cifs_directory "${MEDIA_ROOT}" "${NETWORK_MEDIA_FD}"
        printf 'Authorized network qualification media directory: %s\n' "${MEDIA_ROOT}"
        printf '%s\n' 'The generated media directory is preserved for operator inspection.'
    fi
    if [[ ${SIMULATE_NETWORK} == true ]]; then
        printf '%s\n' 'Qualification uses real tools on permissive local directories; this is not a CIFS mount test.'
    fi
    if [[ -z ${NETWORK_DESTINATION} ]]; then
        printf '%s\n' 'CIFS qualification: NOT EXECUTED (no authorized CIFS test directory supplied).'
    fi
}

test_real_arte_scenarios() {
    python3 -I -B "${PROJECT_DIR}/tests/art-media-integration.py" --real-tools
}

test_real_ytdlp_diagnostic_scenarios() {
    python3 -I -B "${PROJECT_DIR}/tests/process-supervision-integration.py" YtdlpRealDiagnosticTests
}

main() {
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    parse_qualification_arguments "$@"
    prepare_real_tool_fixtures
    test_real_direct_audio_scenarios
    test_real_existing_assembled_output
    test_real_media_validation_mutations
    test_real_fragment_routing_and_mutations
    test_real_arte_scenarios
    test_real_ytdlp_diagnostic_scenarios
    if [[ -n ${NETWORK_DESTINATION} ]]; then
        verify_cifs_directory "${NETWORK_DESTINATION}" "${NETWORK_DESTINATION_FD}"
        verify_cifs_directory "${MEDIA_ROOT}" "${NETWORK_MEDIA_FD}"
        printf 'Real CIFS/SMB2 filesystem qualification passed.\n'
    fi
    printf 'Real-tool direct/audio/Opus/fallback/cover/HLS/DASH integration passed.\n'
}

main "$@"
