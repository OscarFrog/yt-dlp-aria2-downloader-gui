#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/private-aria2-plan-integration.sh
# Purpose     : Validate private aria2 plan construction and atomic publication.
# ==============================================================================

set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
PROJECT_DIR=$(cd -- "${SCRIPT_DIR}/.." && pwd -P)
readonly SCRIPT_DIR PROJECT_DIR

# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/assert.sh
source "${SCRIPT_DIR}/lib/assert.sh"

readonly HELPER="${PROJECT_DIR}/src/private-aria2-plan.py"

TEST_ROOT=''
CASE_ROOT=''
OUTPUT_DIR=''
STAGING_DIR=''
PRIVATE_DIR=''
PLAN_FILE=''
ARIA2_INPUT=''
MANIFEST=''

cleanup() {
    if [[ -n ${TEST_ROOT} ]]; then
        rm -rf -- "${TEST_ROOT}" || true
    fi
}

new_case() {
    local name=$1

    CASE_ROOT="${TEST_ROOT}/${name}"
    OUTPUT_DIR="${CASE_ROOT}/output"
    STAGING_DIR="${OUTPUT_DIR}/.yt-dlp-aria2-test"
    PRIVATE_DIR="${CASE_ROOT}/private"
    PLAN_FILE="${PRIVATE_DIR}/plan.json"
    ARIA2_INPUT="${PRIVATE_DIR}/aria2.input"
    MANIFEST="${PRIVATE_DIR}/manifest.json"

    mkdir -p -- "${STAGING_DIR}" "${PRIVATE_DIR}"
    chmod 700 -- "${STAGING_DIR}"
}

# Check the two names in the caller's private plan directory without following
# their terminal links. A failed observation cannot establish their absence.
assert_no_transfer_artifacts() {
    (($# == 1)) || test_error 'assert_no_transfer_artifacts requires one assertion label.'
    local label=$1 observation='' status=0
    observation=$(
        python3 -IB - "${PRIVATE_DIR}" "${ARIA2_INPUT##*/}" "${MANIFEST##*/}" 2>/dev/null <<'PY_ARTIFACT_NAMES'
import os
import sys

present = False
incomplete = False
try:
    directory = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in sys.argv[2:]:
            try:
                os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError:
                incomplete = True
            else:
                present = True
    finally:
        os.close(directory)
except OSError:
    incomplete = True
print("present" if present else "absent")
sys.exit(2 if incomplete else 0)
PY_ARTIFACT_NAMES
    ) || status=$?
    if ((status != 0)); then
        printf '%s\n' 'TEST ERROR: Cannot inspect the private plan artifact directory.' >&2
    fi
    case ${observation} in
        present) fail "${label}" ;;
        absent) ((status == 0)) || exit 2 ;;
        *) test_error 'Invalid private plan artifact observation.' ;;
    esac
}

write_single_plan() {
    local url=$1
    local filename=$2
    local header_value=$3

    python3 -I -B - \
        "${PLAN_FILE}" \
        "${url}" \
        "${filename}" \
        "${header_value}" <<'PY'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
url = sys.argv[2]
filename = sys.argv[3]
header_value = sys.argv[4]

payload = {
    "requested_downloads": [
        {
            "filename": filename,
            "url": url,
            "protocol": "https",
            "http_headers": {
                "User-Agent": header_value,
            },
        }
    ]
}

path.write_text(
    json.dumps(payload, ensure_ascii=False) + "\n",
    encoding="utf-8",
)
os.chmod(path, 0o600)
PY
}

write_double_plan() {
    python3 -I -B - \
        "${PLAN_FILE}" \
        "${OUTPUT_DIR}" <<'PY'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])

payload = {
    "requested_downloads": [
        {
            "filename": str(output_dir / "merged.mkv"),
            "requested_formats": [
                {
                    "format_id": "v1",
                    "ext": "mp4",
                    "url": "https://example.invalid/video.mp4",
                    "protocol": "https",
                    "http_headers": {
                        "User-Agent": "qualification-video",
                    },
                },
                {
                    "format_id": "a1",
                    "ext": "m4a",
                    "url": "https://example.invalid/audio.m4a",
                    "protocol": "https",
                    "http_headers": {
                        "User-Agent": "qualification-audio",
                    },
                },
            ],
        }
    ]
}

path.write_text(
    json.dumps(payload, ensure_ascii=False) + "\n",
    encoding="utf-8",
)
os.chmod(path, 0o600)
PY
}

write_native_plan() {
    python3 -I -B - \
        "${PLAN_FILE}" \
        "${OUTPUT_DIR}" <<'PY_INNER'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])

payload = {
    "requested_downloads": [
        {
            "filename": str(output_dir / "native.ts"),
            "url": "https://example.invalid/manifest.m3u8",
            "protocol": "m3u8_native",
            "is_live": False,
            "http_headers": {
                "User-Agent": "qualification-native",
            },
        }
    ]
}

path.write_text(
    json.dumps(payload, ensure_ascii=False) + "\n",
    encoding="utf-8",
)
os.chmod(path, 0o600)
PY_INNER
}

run_classify() {
    python3 "${HELPER}" classify \
        --allow-https-direct \
        --plan "${PLAN_FILE}"
}

run_build() {
    python3 "${HELPER}" build \
        --allow-https-direct \
        --plan "${PLAN_FILE}" \
        --output-dir "${OUTPUT_DIR}" \
        --staging-dir "${STAGING_DIR}" \
        --private-dir "${PRIVATE_DIR}" \
        --aria2-input "${ARIA2_INPUT}" \
        --manifest "${MANIFEST}"
}

run_classify_without_https_opt_in() {
    python3 "${HELPER}" classify --plan "${PLAN_FILE}"
}

run_build_without_https_opt_in() {
    python3 "${HELPER}" build \
        --plan "${PLAN_FILE}" \
        --output-dir "${OUTPUT_DIR}" \
        --staging-dir "${STAGING_DIR}" \
        --private-dir "${PRIVATE_DIR}" \
        --aria2-input "${ARIA2_INPUT}" \
        --manifest "${MANIFEST}"
}

run_commit() {
    python3 "${HELPER}" commit \
        --manifest "${MANIFEST}"
}

assert_private_file() {
    local path=$1
    local label=$2

    [[ -f ${path} && ! -L ${path} ]] \
        || fail "${label} is not a regular non-symlink file."

    assert_path_mode "${path}" 600 "${label} permissions"
}

# The private fixtures write one ASCII marker line per role. Check its
# complete bytes, including the final LF, without reading through a symlink.
assert_plan_component() {
    local path=$1 marker=$2
    [[ -f ${path} && ! -L ${path} ]] || fail "Invalid component file: ${path##*/}"
    assert_file_text_lf "${path}" "${marker}" \
        "Incorrect component bytes: ${path##*/}" "Cannot compare ${path##*/}"
}

# The helper reports a stable identifier and reason on its first stderr
# line, followed by recovery advice. Check the command status separately.
assert_plan_refusal() {
    local reason=$1
    assert_equals '' "${ASSERT_STDOUT}" 'No publication result on refusal'
    assert_equals "Error: ${reason}" "${ASSERT_STDERR%%$'\n'*}" 'Private plan refusal reason'
}

test_private_hls_live_admission() {
    new_case 'private-hls-admission'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_HLS_ADMISSION'
import copy
import json
from pathlib import Path
import stat
import subprocess
import sys

helper, root = map(Path, sys.argv[1:])
url_marker = 'SYNTHETIC_HLS_URL_TOKEN'
header_marker = 'SYNTHETIC_HLS_AUTHORIZATION'
secret_url = 'https://example.invalid/live.m3u8?private=' + url_marker

def base():
    return {'id': 'fixture-hls', 'extractor': 'generic', 'extractor_key': 'Generic',
            'requested_downloads': [{'format_id': 'av', 'ext': 'mp4',
                'protocol': 'm3u8_native', 'url': secret_url,
                'http_headers': {'Authorization': 'Bearer ' + header_marker}}]}

def delta(plan):
    return plan['requested_downloads'][0]

def components(plan, live_first=False):
    hls = {'format_id': 'v', 'ext': 'mp4', 'protocol': 'm3u8_native',
           'url': secret_url, 'vcodec': 'h264', 'acodec': 'none'}
    direct = {'format_id': 'a', 'ext': 'm4a', 'protocol': 'https',
              'url': 'https://example.invalid/audio.m4a', 'vcodec': 'none', 'acodec': 'aac'}
    delta(plan)['requested_formats'] = [hls, direct] if live_first else [direct, hls]
    return hls

refused = []
def reject(label, update, diagnostic_id='HLS_LIVE_UNSAFE'):
    plan = base()
    update(plan)
    refused.append((label, plan, False, None, diagnostic_id))

reject('root-live', lambda p: p.update(is_live=True))
reject('selected-live', lambda p: delta(p).update(is_live=True))
reject('live-with-empty-selection', lambda p: delta(p).update(is_live=True, requested_formats=[]))
reject('vod-with-empty-selection', lambda p: delta(p).update(is_live=False, requested_formats=[]), 'PLAN_INVALID')
reject('too-many-formats', lambda p: delta(p).update(requested_formats=[{}] * 17), 'PLAN_INVALID')
reject('boolean-component', lambda p: delta(p).update(requested_formats=[False]), 'PLAN_INVALID')
reject('url-only-live', lambda p: delta(p).update(is_live=True, http_headers={}))
reject('header-only-live', lambda p: delta(p).update(is_live=True, url='https://example.invalid/public.m3u8'))
reject('public-live', lambda p: delta(p).update(is_live=True, url='https://example.invalid/public.m3u8', http_headers={}))
reject('component-live-last', lambda p: components(p).update(is_live=True))
reject('component-live-first', lambda p: components(p, True).update(is_live=True))
reject('root-live-status', lambda p: p.update(live_status='is_live'))
reject('selected-upcoming-status', lambda p: delta(p).update(live_status='is_upcoming'))
reject('component-live-status', lambda p: components(p).update(live_status='is_live'))
reject('root-live-selected-false', lambda p: (p.update(is_live=True), delta(p).update(is_live=False)))
reject('root-live-selected-null', lambda p: (p.update(is_live=True), delta(p).update(is_live=None)))
reject('root-live-selected-vod', lambda p: (p.update(is_live=True), delta(p).update(live_status='not_live', duration=60)))
reject('root-vod-component-live', lambda p: (p.update(is_live=False), components(p).update(is_live=True)))
reject('selected-vod-component-live', lambda p: (delta(p).update(is_live=False), components(p).update(is_live=True)))
reject('root-status-selected-false', lambda p: (p.update(live_status='is_live'), delta(p).update(is_live=False)))
reject('live-with-duration', lambda p: delta(p).update(is_live=True, duration=60))
reject('null-live-status', lambda p: delta(p).update(is_live=None, live_status='is_live'))
reject('missing-live-state', lambda p: None)
reject('null-live-state', lambda p: delta(p).update(is_live=None, live_status=None))
reject('unknown-live-status', lambda p: delta(p).update(is_live=False, live_status='unknown-state'))
for index, value in enumerate(('false', '', 0, 1, [], {})):
    reject(f'malformed-is-live-{index}', lambda p, value=value: delta(p).update(is_live=value, duration=60))
for index, value in enumerate((True, 12, [], {})):
    reject(f'malformed-live-status-{index}', lambda p, value=value: delta(p).update(is_live=False, live_status=value))
for index, value in enumerate((0, -1, True, '60', float('inf'), float('nan'))):
    reject(f'uncertain-duration-{index}', lambda p, value=value: delta(p).update(duration=value))
reject('m3u8-live-alias', lambda p: delta(p).update(protocol='m3u8', is_live=True))
reject('combined-hls-live', lambda p: delta(p).update(protocol='m3u8_native+https', is_live=True))
reject('live-missing-protocol', lambda p: (delta(p).pop('protocol'), delta(p).update(is_live=True)))
reject('live-null-protocol', lambda p: delta(p).update(protocol=None, is_live=True))
reject('live-empty-protocol', lambda p: delta(p).update(protocol='', is_live=True))
reject('live-malformed-protocol', lambda p: delta(p).update(protocol=12, is_live=True))
reject('direct-vod-must-not-authorize-unknown-hls', lambda p: (
    components(p), delta(p)['requested_formats'][0].update(is_live=False)))
reject('hls-vod-must-not-authorize-other-hls', lambda p: (
    components(p), delta(p)['requested_formats'][0].update(protocol='m3u8_native', is_live=False)))
reject('native-early-return-must-not-hide-live', lambda p: (
    components(p).update(is_live=True), delta(p)['requested_formats'][0].update(format_id='invalid/id')))

reject('nested-selected-formats', lambda p: (
    components(p).update(is_live=False, requested_formats=[
        {'protocol': 'm3u8_native', 'is_live': True, 'url': secret_url}])), 'PLAN_INVALID')
reject('nested-component-downloads', lambda p: (
    components(p).update(is_live=False, requested_downloads=[
        {'protocol': 'm3u8_native', 'is_live': True, 'url': secret_url}])), 'PLAN_INVALID')
reject('nested-selected-downloads', lambda p: delta(p).update(
    is_live=False, requested_downloads=[{'protocol': 'm3u8_native', 'is_live': True,
                                       'url': secret_url}]), 'PLAN_INVALID')

reject('playlist-root-masked-by-video-selection', lambda p: (
    p.update(_type='playlist', entries=[{'_type': 'video', 'protocol': 'm3u8_native',
                                       'is_live': True, 'url': secret_url}]),
    delta(p).update(_type='video', is_live=False)), 'PLAN_INVALID')
reject('multi-video-selected-download', lambda p: delta(p).update(
    _type='multi_video', is_live=False, entries=[{'protocol': 'm3u8_native',
                                              'is_live': True, 'url': secret_url}]), 'PLAN_INVALID')
reject('url-selected-component', lambda p: components(p).update(
    _type='url', is_live=False, url=secret_url), 'PLAN_INVALID')

accepted = []
def accept(label, update, transport='isolated'):
    plan = base()
    update(plan)
    accepted.append((label, plan, True, transport, None))

accept('selected-vod', lambda p: delta(p).update(is_live=False))
accept('inherited-vod', lambda p: p.update(is_live=False))
accept('vod-status', lambda p: p.update(live_status='not_live'))
accept('was-live-recording', lambda p: delta(p).update(live_status='was_live'))
accept('post-live-recording', lambda p: delta(p).update(live_status='post_live'))
accept('generic-vod-duration', lambda p: delta(p).update(duration=12.5))
accept('m3u8-vod-alias', lambda p: delta(p).update(protocol='m3u8', is_live=False))
accept('public-vod', lambda p: delta(p).update(is_live=False,
    url='https://example.invalid/public.m3u8', http_headers={}))
accept('inherited-vod-components', lambda p: (p.update(is_live=False), components(p)))
accept('component-vod', lambda p: components(p).update(is_live=False))
accept('direct-live-with-vod-hls', lambda p: (components(p).update(is_live=False),
    delta(p)['requested_formats'][0].update(is_live=True)))
accept('overridden-unselected-components', lambda p: (
    p.update(requested_formats=[{'protocol': 'm3u8_native', 'is_live': True, 'url': secret_url}]),
    delta(p).update(requested_formats=None, is_live=False)))
accept('unselected-live-format', lambda p: (delta(p).update(is_live=False),
    p.update(formats=[{'protocol': 'm3u8_native', 'is_live': True, 'url': secret_url}])))
accept('direct-https-live', lambda p: delta(p).update(protocol='https', is_live=True,
    url='https://example.invalid/media.mp4', http_headers={}), 'direct')
accept('dash-live-native', lambda p: delta(p).update(protocol='http_dash_segments', is_live=True), 'native')
# Only transfers that yt-dlp completes by itself may keep FFmpeg reachable.
for protocol in ('ftp', 'ftps', 'http_dash_segments', 'http_dash_segments_generator', 'f4m', 'ism', 'mhtml'):
    accept(f'self-contained-{protocol}', lambda p, protocol=protocol: delta(p).update(protocol=protocol), 'native')
for index, protocol in enumerate(('m3u8_native+https', 'rtsp', 'mms', 'websocket_frag', 'niconico_live',
                                  'http_dash_segments+m3u8_native', 'future', '', None, ['https'])):
    accept(f'external-tool-protocol-{index}', lambda p, protocol=protocol: delta(p).update(
        protocol=protocol, is_live=False))
accept('unused-section-start', lambda p: delta(p).update(is_live=False, section_start=0, section_end=None))
for index, protocol in enumerate(('m3u8_native', 'https', 'http_dash_segments')):
    for key in ('section_start', 'section_end'):
        for name, target in (('root', lambda p: p), ('selected', delta), ('component', components)):
            reject(f'{name}-{key}-{index}', lambda p, protocol=protocol, key=key, target=target: (
                delta(p).update(protocol=protocol, is_live=False),
                target(p).update({key: 12.5, 'is_live': False})), 'TRANSPORT_UNSAFE')
for index, protocol in enumerate(('rtmp', 'rtmpe', 'rtmps', 'https+rtmp')):
    reject(f'rtmp-{index}', lambda p, protocol=protocol: delta(p).update(protocol=protocol), 'TRANSPORT_UNSAFE')
rtmp_url = 'RTMP://example.invalid/app?private=' + url_marker
reject('rtmp-without-protocol', lambda p: delta(p).update(protocol=None, url=rtmp_url), 'TRANSPORT_UNSAFE')
reject('rtmp-omitted-protocol', lambda p: (delta(p).pop('protocol'), delta(p).update(url=rtmp_url)), 'TRANSPORT_UNSAFE')
reject('rtmp-empty-protocol', lambda p: delta(p).update(protocol='', url=rtmp_url), 'TRANSPORT_UNSAFE')

for label, template, safe, transport, diagnostic_id in refused + accepted:
    case = root / label
    case.mkdir(mode=0o700)
    output, private = case / 'output', case / 'private'
    output.mkdir(mode=0o700)
    private.mkdir(mode=0o700)
    plan = copy.deepcopy(template)
    delta(plan)['filename'] = str(output / 'chosen.mp4')
    source = private / 'plan.json'
    source.write_text(json.dumps(plan))
    source.chmod(0o600)
    request = private / 'request'
    request.write_text('https://example.invalid/watch\n')
    request.chmod(0o600)
    # Even a colliding user file must be preserved, and a rejected plan must
    # fail for its transport before publication or ownership state is created.
    witness = output / ('unrelated-user.data' if safe else 'chosen.mp4')
    witness.write_bytes(b'pre-existing user bytes')
    witness.chmod(0o640)
    before = witness.stat()
    before_identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, stat.S_IMODE(before.st_mode))
    state = private / 'resources.json'
    identity = output.stat()
    common = ['--plan', str(source), '--output-dir', str(output),
              '--final-output-dir', str(output),
              '--final-output-identity', f'{identity.st_dev}:{identity.st_ino}', '--mode', 'video']
    commands = [
        ['classify', '--allow-https-direct', '--plan', str(source)],
        ['resource-plan', *common, '--state', str(state), '--url-file', str(request)],
        ['check-native-final', *common],
    ]
    for command in commands:
        result = subprocess.run([sys.executable, '-I', '-B', str(helper), *command],
                                text=True, capture_output=True, timeout=10, check=False)
        context = (label, command[0], result.returncode, result.stdout, result.stderr)
        assert url_marker not in result.stdout + result.stderr and header_marker not in result.stdout + result.stderr, context
        assert secret_url not in result.stdout + result.stderr, context
        if safe:
            assert result.returncode == 0, context
            if command[0] == 'classify':
                assert f'transport={transport}\n' in result.stdout, context
        else:
            assert result.returncode == 65 and not result.stdout, context
            assert f'[{diagnostic_id}]' in result.stderr, context
            assert not state.exists() and not (private / 'transfer-plan.json').exists(), context
            if label == 'too-many-formats':
                assert result.stderr.splitlines()[0] == 'Error: [PLAN_INVALID] resource planning requires bounded formats', context
            if label == 'boolean-component':
                assert result.stderr.splitlines()[0] == 'Error: [PLAN_INVALID] invalid planned component', context
        after = witness.stat()
        assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, stat.S_IMODE(after.st_mode)) == before_identity, context
        assert witness.read_bytes() == b'pre-existing user bytes', context
        assert list(output.iterdir()) == [witness], context
print(f'Private HLS admission passed: {len(refused)} refused and {len(accepted)} accepted plans at three boundaries.')
PY_HLS_ADMISSION
}

test_private_plan_classification() {
    local uri_count

    # Single direct transfer.
    printf '%s\n' 'Private aria2 plan scenario: single-stream'
    new_case 'single-stream'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 0 'single-stream classification' run_classify
    assert_equals $'transport=direct\ntransfer_count=1' "${ASSERT_STDOUT}" 'single-stream classification result'

    ARIA2_INPUT="${OUTPUT_DIR}/aria2.input" assert_status_split 65 'aria2 input in output directory' run_build
    assert_plan_refusal '[PLAN_INVALID] aria2 input file must be created inside the private metadata directory'
    assert_no_transfer_artifacts 'Rejected aria2 input left private artifacts.'
    PRIVATE_DIR="${OUTPUT_DIR}" assert_no_transfer_artifacts 'Rejected aria2 input left public artifacts.'

    MANIFEST="${OUTPUT_DIR}/manifest.json" assert_status_split 65 'manifest in output directory' run_build
    assert_plan_refusal '[PLAN_INVALID] transfer manifest must be created inside the private metadata directory'
    assert_no_transfer_artifacts 'Rejected manifest left private artifacts.'
    PRIVATE_DIR="${OUTPUT_DIR}" assert_no_transfer_artifacts 'Rejected manifest left public artifacts.'

    assert_status_split 0 'single-stream plan build' run_build
    assert_equals 'transfer_count=1' "${ASSERT_STDOUT}" 'single-stream transfer count'
    assert_private_file "${ARIA2_INPUT}" 'single-stream aria2 input'
    assert_private_file "${MANIFEST}" 'single-stream manifest'

    assert_file_has_line \
        "${ARIA2_INPUT}" \
        'https://example.invalid/media.mp4' \
        'single-stream private URI'
    assert_file_has_line \
        "${ARIA2_INPUT}" \
        '  out=item-000.download' \
        'single-stream staging filename'

    printf '%s\n' 'downloaded-media' \
        >"${STAGING_DIR}/item-000.download"

    assert_status_split 0 'single-stream commit' run_commit
    assert_equals 'published_count=1' "${ASSERT_STDOUT}" 'single-stream published count'
    assert_plan_component "${OUTPUT_DIR}/final.mp4" downloaded-media
    [[ ! -e ${STAGING_DIR}/item-000.download && ! -L ${STAGING_DIR}/item-000.download ]] \
        || fail 'Single-stream staging file remained after commit.'

    # Two selected formats.
    printf '%s\n' 'Private aria2 plan scenario: two-stream'
    new_case 'two-stream'
    write_double_plan

    assert_status_split 0 'two-stream classification' run_classify
    assert_equals $'transport=direct\ntransfer_count=2' "${ASSERT_STDOUT}" 'two-stream classification result'
    assert_status_split 0 'two-stream plan build' run_build
    assert_equals 'transfer_count=2' "${ASSERT_STDOUT}" 'two-stream transfer count'
    assert_private_file "${ARIA2_INPUT}" 'two-stream aria2 input'
    assert_private_file "${MANIFEST}" 'two-stream manifest'

    uri_count=$(grep -cE '^https://' "${ARIA2_INPUT}")
    assert_equals '2' "${uri_count}" 'two-stream URI count'

    python3 -I -B - "${MANIFEST}" "${OUTPUT_DIR}" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
output_dir = Path(sys.argv[2])

items = manifest.get("items")
assert isinstance(items, list)
assert len(items) == 2

expected = [
    output_dir / "merged.fv1.mp4",
    output_dir / "merged.fa1.m4a",
]

actual = [Path(item["destination"]) for item in items]
assert actual == expected
PY

    printf '%s\n' 'video-component' \
        >"${STAGING_DIR}/item-000.download"
    printf '%s\n' 'audio-component' \
        >"${STAGING_DIR}/item-001.download"

    assert_status_split 0 'two-stream commit' run_commit
    assert_equals 'published_count=2' "${ASSERT_STDOUT}" 'two-stream published count'
    assert_plan_component "${OUTPUT_DIR}/merged.fv1.mp4" video-component
    assert_plan_component "${OUTPUT_DIR}/merged.fa1.m4a" audio-component
    [[ ! -e ${STAGING_DIR}/item-000.download && ! -L ${STAGING_DIR}/item-000.download &&
        ! -e ${STAGING_DIR}/item-001.download && ! -L ${STAGING_DIR}/item-001.download ]] \
        || fail 'Two-stream commit retained a staged component.'

    new_case 'localized-format-identifiers'
    write_double_plan
    python3 -I -B - "${PLAN_FILE}" <<'PY_LOCALIZED'
import json
from pathlib import Path
import sys

path = Path(sys.argv[1])
plan = json.loads(path.read_text())
formats = plan['requested_downloads'][0]['requested_formats']
formats[0]['format_id'] = 'vidéo:1080'
formats[1]['format_id'] = 'audio:日本語'
path.write_text(json.dumps(plan))
PY_LOCALIZED
    assert_status_split 0 'localized format classification' run_classify
    assert_equals $'transport=direct\ntransfer_count=2' "${ASSERT_STDOUT}" 'localized classification result'
    assert_status_split 0 'localized format build' run_build
    assert_equals 'transfer_count=2' "${ASSERT_STDOUT}" 'localized transfer count'
    printf '%s\n' 'video-component' >"${STAGING_DIR}/item-000.download"
    printf '%s\n' 'audio-component' >"${STAGING_DIR}/item-001.download"
    assert_status_split 0 'localized format publication' run_commit
    assert_equals 'published_count=2' "${ASSERT_STDOUT}" 'localized published count'
    assert_plan_component "${OUTPUT_DIR}/merged.fvidéo:1080.mp4" video-component
    assert_plan_component "${OUTPUT_DIR}/merged.faudio:日本語.m4a" audio-component
    [[ ! -e ${STAGING_DIR}/item-000.download && ! -L ${STAGING_DIR}/item-000.download &&
        ! -e ${STAGING_DIR}/item-001.download && ! -L ${STAGING_DIR}/item-001.download ]] \
        || fail 'Localized commit retained a staged component.'

    # Replay-safe HTTP transfers whose component metadata cannot be represented
    # by the private direct builder must fall back to native yt-dlp.
    printf '%s\n' 'Private aria2 plan scenario: unrepresentable direct metadata'
    new_case 'unrepresentable-direct-metadata'
    python3 -I -B - "${PLAN_FILE}" "${OUTPUT_DIR}" <<'PY_UNREPRESENTABLE'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])

payload = {
    "requested_downloads": [
        {
            "filename": str(output_dir / "merged.mkv"),
            "requested_formats": [
                {
                    "format_id": "video",
                    "ext": "unknown_video",
                    "url": "https://example.invalid/video",
                    "protocol": "https",
                    "http_headers": {
                        "User-Agent": "qualification-agent",
                    },
                },
            ],
        }
    ]
}

path.write_text(
    json.dumps(payload, ensure_ascii=False) + "\n",
    encoding="utf-8",
)
os.chmod(path, 0o600)
PY_UNREPRESENTABLE

    assert_status 0 'unrepresentable direct metadata classification' run_classify
    assert_text_contains "${ASSERT_OUTPUT}" 'transport=native' 'unrepresentable component metadata falls back to native'
    assert_text_contains "${ASSERT_OUTPUT}" 'transfer_count=1' 'unrepresentable component metadata transfer count'

    assert_status 65 'unrepresentable metadata remains rejected by direct build' run_build
    assert_text_contains "${ASSERT_OUTPUT}" 'unsafe extension' 'unrepresentable component metadata direct-build diagnostic'
    assert_no_transfer_artifacts 'Unrepresentable component metadata created aria2 artifacts.'

    # Fragmented transports remain native yt-dlp downloads.
    printf '%s\n' 'Private aria2 plan scenario: native transport classification'
    new_case 'native-transport'
    write_native_plan

    assert_status 0 'native transport classification' run_classify
    assert_text_contains \
        "${ASSERT_OUTPUT}" 'transport=isolated' \
        'HLS transport runs without FFmpeg'
    assert_text_contains \
        "${ASSERT_OUTPUT}" 'transfer_count=1' \
        'native classified transfer count'

    assert_no_transfer_artifacts 'Native classification unexpectedly created aria2 artifacts.'
}

test_private_plan_input_validation() {
    local userinfo_index userinfo_url
    local authority url emitted_url

    # URL TAB injection.
    printf '%s\n' 'Private aria2 plan scenario: URL TAB rejection'
    new_case 'url-tab'
    write_single_plan \
        $'https://example.invalid/media.mp4\tout=escape' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 65 'URL TAB injection is rejected' run_build
    assert_plan_refusal '[PLAN_INVALID] URL contains an unsafe control/whitespace character'
    assert_no_transfer_artifacts 'TAB rejection left private plan artifacts.'

    # URL LF injection.
    printf '%s\n' 'Private aria2 plan scenario: URL LF rejection'
    new_case 'url-lf'
    write_single_plan \
        $'https://example.invalid/media.mp4\n  out=escape' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 65 'URL LF injection is rejected' run_build
    assert_plan_refusal '[PLAN_INVALID] URL contains an unsafe control/whitespace character'
    assert_no_transfer_artifacts 'LF rejection left private plan artifacts.'

    # URL CR injection.
    printf '%s\n' 'Private aria2 plan scenario: URL CR rejection'
    new_case 'url-cr'
    write_single_plan \
        $'https://example.invalid/media.mp4\rout=escape' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 65 'URL CR injection is rejected' run_build
    assert_plan_refusal '[PLAN_INVALID] URL contains an unsafe control/whitespace character'
    assert_no_transfer_artifacts 'CR rejection left private plan artifacts.'

    # URL parser failures must be converted into a controlled validation error.
    printf '%s\n' 'Private aria2 plan scenario: malformed URL rejection'
    new_case 'url-malformed'
    write_single_plan \
        'https://[::1' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 65 'malformed URL is rejected without a traceback' run_build
    assert_plan_refusal '[PLAN_INVALID] requested format has an invalid URL'
    assert_text_not_contains "${ASSERT_STDERR}" 'Traceback (most recent call last)' \
        'malformed URL controlled diagnostic'

    new_case 'invalid-authority'
    for authority in ':80' 'example.invalid:bad' 'example.invalid:65536'; do
        write_single_plan "https://${authority}/media.mp4" "${OUTPUT_DIR}/final.mp4" 'qualification-agent'
        assert_status 65 'invalid HTTP authority rejected at classification' run_classify
        assert_text_contains "${ASSERT_OUTPUT}" '[PLAN_INVALID]' 'authority classification diagnostic'
        assert_text_contains "${ASSERT_OUTPUT}" 'URL' 'classification identifies the malformed URL'
        assert_status 65 'invalid HTTP authority rejected by direct build' run_build
        assert_text_contains "${ASSERT_OUTPUT}" '[PLAN_INVALID]' 'authority build diagnostic'
        assert_text_contains "${ASSERT_OUTPUT}" 'URL' 'direct build identifies the malformed URL'
        assert_no_transfer_artifacts 'Invalid HTTP authority produced transfer artifacts.'
    done

    new_case 'ipv6-authority'
    url='https://[2001:db8::1]:65535/media.mp4'
    write_single_plan "${url}" "${OUTPUT_DIR}/final.mp4" 'qualification-agent'
    assert_status 0 'IPv6 authority with explicit port classified' run_classify
    assert_text_contains "${ASSERT_OUTPUT}" 'transport=direct' 'IPv6 direct classification'
    assert_status 0 'IPv6 authority with explicit port built' run_build
    IFS= read -r emitted_url <"${ARIA2_INPUT}"
    [[ ${emitted_url} == "${url}" ]] || fail 'IPv6 URL changed in the transfer plan.'

    # Credential-bearing userinfo in media URLs must never be replayed by the
    # wrapper-managed aria2 path. Classification falls back to native yt-dlp;
    # a forced direct build remains fail-closed.
    printf '%s\n' 'Private aria2 plan scenario: URL userinfo native fallback'
    userinfo_index=0
    for userinfo_url in \
        'https://user:pass@example.invalid/media.mp4' \
        'https://user@example.invalid/media.mp4'; do
        ((userinfo_index += 1))
        new_case "userinfo-${userinfo_index}"
        write_single_plan \
            "${userinfo_url}" \
            "${OUTPUT_DIR}/final.mp4" \
            'qualification-agent'

        assert_status 0 'userinfo URL classification' run_classify
        assert_text_contains "${ASSERT_OUTPUT}" 'transport=native' \
            'userinfo URL stays on native yt-dlp'
        assert_text_contains "${ASSERT_OUTPUT}" 'transfer_count=1' \
            'userinfo URL transfer count'
        assert_status 65 'forced userinfo direct build is rejected' run_build
        assert_text_contains "${ASSERT_OUTPUT}" \
            'URL user information requires native yt-dlp transport' \
            'userinfo direct-build diagnostic'
        assert_no_transfer_artifacts 'Userinfo URL created private aria2 artifacts.'
    done

    # Python's JSON parser accepts isolated UTF-16 surrogate escapes. The helper
    # must reject them as validation data before UTF-8 serialization can emit a
    # raw traceback or an ambiguous exit status.
    printf '%s\n' 'Private aria2 plan scenario: isolated Unicode surrogate rejection'
    new_case 'unicode-surrogate'
    python3 -I -B - "${PLAN_FILE}" "${OUTPUT_DIR}" <<'PY_SURROGATE'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
payload = {
    "requested_downloads": [
        {
            "filename": str(output_dir) + "/bad\ud800.mp4",
            "url": "https://example.invalid/media.mp4",
            "protocol": "https",
            "http_headers": {"User-Agent": "qualification-agent"},
        }
    ]
}
path.write_text(json.dumps(payload, ensure_ascii=True) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
PY_SURROGATE
    assert_status_split 65 'isolated Unicode surrogate is rejected cleanly' run_build
    assert_plan_refusal '[PLAN_INVALID] yt-dlp requested filename contains an unsafe control/whitespace character'
    assert_text_not_contains "${ASSERT_STDERR}" 'Traceback (most recent call last)' \
        'isolated surrogate does not produce a traceback'
    assert_no_transfer_artifacts 'Isolated surrogate rejection left private artifacts.'

    # Header values are a strict JSON string boundary; do not coerce arrays,
    # numbers, booleans, or objects into aria2 input syntax.
    printf '%s\n' 'Private aria2 plan scenario: non-string header rejection'
    new_case 'header-type'
    python3 -I -B - "${PLAN_FILE}" "${OUTPUT_DIR}" <<'PY_HEADER_TYPE'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
payload = {
    "requested_downloads": [
        {
            "filename": str(output_dir / "final.mp4"),
            "url": "https://example.invalid/media.mp4",
            "protocol": "https",
            "http_headers": {"User-Agent": ["not", "a", "string"]},
        }
    ]
}
path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
PY_HEADER_TYPE

    assert_status 65 'non-string HTTP header value is rejected' run_build
    assert_text_contains "${ASSERT_OUTPUT}" 'value must be a string' \
        'non-string header diagnostic'

    # Header injection.
    printf '%s\n' 'Private aria2 plan scenario: header injection rejection'
    new_case 'header-injection'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        $'qualification-agent\n  out=escape'

    assert_status_split 65 'HTTP header line injection is rejected' run_build
    assert_plan_refusal '[PLAN_INVALID] HTTP header value contains an unsafe control/whitespace character'
    assert_no_transfer_artifacts 'Header rejection left private plan artifacts.'

    # Destination traversal.
    printf '%s\n' 'Private aria2 plan scenario: path traversal rejection'
    new_case 'path-traversal'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/../escape.mp4" \
        'qualification-agent'

    assert_status_split 65 'destination traversal is rejected' run_build
    assert_plan_refusal '[PLAN_INVALID] yt-dlp requested filename escapes the output directory'
    assert_no_transfer_artifacts 'Traversal rejection left private artifacts.'
    [[ ! -e ${CASE_ROOT}/escape.mp4 && ! -L ${CASE_ROOT}/escape.mp4 ]] \
        || fail 'Path traversal created an outside destination.'

    # A final destination symlink must be treated as an existing destination,
    # never resolved into a different filename selected by the symlink target.
    printf '%s\n' 'Private aria2 plan scenario: destination symlink rejection'
    new_case 'destination-symlink'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status 0 'destination symlink plan build' run_build
    # The final name can become occupied after the early build check.
    ln -s -- 'redirected.mp4' "${OUTPUT_DIR}/final.mp4"
    printf '%s\n' 'downloaded-media' \
        >"${STAGING_DIR}/item-000.download"

    assert_status_split 1 'destination symlink is rejected as an existing path' run_commit
    assert_plan_refusal '[DESTINATION_EXISTS] destination already exists'
    assert_link_target "${OUTPUT_DIR}/final.mp4" 'redirected.mp4' 'Preserved destination symlink'
    [[ ! -e ${OUTPUT_DIR}/redirected.mp4 && ! -L ${OUTPUT_DIR}/redirected.mp4 ]] \
        || fail 'Destination symlink target was unexpectedly published.'
    assert_plan_component "${STAGING_DIR}/item-000.download" downloaded-media
}

test_private_plan_existing_destinations() {
    local collision_kind=''
    local destination=''

    for collision_kind in single component symlink; do
        new_case "preexisting-${collision_kind}"
        if [[ ${collision_kind} == component ]]; then
            write_double_plan
            destination="${OUTPUT_DIR}/merged.fa1.m4a"
        else
            write_single_plan \
                'https://example.invalid/media.mp4' \
                "${OUTPUT_DIR}/final.mp4" 'qualification-agent'
            destination="${OUTPUT_DIR}/final.mp4"
        fi
        if [[ ${collision_kind} == symlink ]]; then
            ln -s -- 'absent-target.mp4' "${destination}"
        else
            printf 'existing destination bytes\n' >"${destination}"
        fi

        assert_status_split 1 "${collision_kind} collision is rejected before transfer" run_build
        assert_plan_refusal '[DESTINATION_EXISTS] destination already exists'
        assert_no_transfer_artifacts "${collision_kind} early collision created transfer artifacts."
        if [[ ${collision_kind} == symlink ]]; then
            assert_link_target "${destination}" 'absent-target.mp4' 'Preserved pre-existing symlink'
            [[ ! -e ${OUTPUT_DIR}/absent-target.mp4 && ! -L ${OUTPUT_DIR}/absent-target.mp4 ]] \
                || fail 'Early collision followed or replaced the destination symlink.'
        else
            assert_plan_component "${destination}" 'existing destination bytes'
        fi
    done

    # An existing assembled output must not be passed back to yt-dlp, whose
    # metadata postprocessor can rewrite it even with no-overwrite options.
    new_case 'preexisting-assembled-output'
    write_double_plan
    printf 'existing assembled bytes\n' >"${OUTPUT_DIR}/merged.mkv"
    assert_status_split 1 'existing assembled output is rejected before its components' run_build
    assert_plan_refusal '[DESTINATION_EXISTS] destination already exists'
    assert_no_transfer_artifacts 'Existing assembled output caused transfer artifacts.'
    assert_plan_component "${OUTPUT_DIR}/merged.mkv" 'existing assembled bytes'
}

test_private_plan_final_destination_preflight() {
    local scenario final_dir final_identity expected_status

    for scenario in absent regular symlink directory replaced-directory directory-symlink; do
        new_case "final-preflight-${scenario}"
        write_double_plan
        final_dir="${CASE_ROOT}/final"
        mkdir -m 777 -- "${final_dir}"
        final_identity=$(stat -c '%d:%i' -- "${final_dir}")
        expected_status=1
        case ${scenario} in
            absent) expected_status=0 ;;
            regular) printf 'existing final media\n' >"${final_dir}/merged.mkv" ;;
            symlink) ln -s -- absent-target "${final_dir}/merged.mkv" ;;
            directory) mkdir -- "${final_dir}/merged.mkv" ;;
            replaced-directory)
                mv -- "${final_dir}" "${CASE_ROOT}/original-final"
                mkdir -- "${final_dir}"
                expected_status=65
                ;;
            directory-symlink)
                mv -- "${final_dir}" "${CASE_ROOT}/original-final"
                ln -s -- "${CASE_ROOT}/original-final" "${final_dir}"
                expected_status=70
                ;;
            *) fail "Unknown final-preflight scenario: ${scenario}" ;;
        esac
        assert_status_split "${expected_status}" "actual final destination preflight: ${scenario}" \
            python3 "${HELPER}" build --allow-https-direct \
            --plan "${PLAN_FILE}" --output-dir "${OUTPUT_DIR}" \
            --staging-dir "${STAGING_DIR}" --private-dir "${PRIVATE_DIR}" \
            --aria2-input "${ARIA2_INPUT}" --manifest "${MANIFEST}" \
            --final-output-dir "${final_dir}" --final-output-identity "${final_identity}" \
            --final-extension mkv
        if ((expected_status == 1)); then
            assert_plan_refusal '[DESTINATION_EXISTS] final media destination already exists'
        fi
        if ((expected_status != 0)); then
            assert_no_transfer_artifacts "${scenario} final collision created transfer artifacts."
        fi
        case ${scenario} in
            regular)
                assert_plan_component "${final_dir}/merged.mkv" 'existing final media'
                ;;
            symlink)
                assert_link_target "${final_dir}/merged.mkv" absent-target 'Preserved final symlink'
                [[ ! -e ${final_dir}/absent-target && ! -L ${final_dir}/absent-target ]] \
                    || fail 'Final preflight followed a destination symlink.'
                ;;
            *) ;;
        esac
    done

    new_case final-remux-preflight
    write_single_plan 'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" 'qualification-agent'
    printf 'existing remux\n' >"${OUTPUT_DIR}/final.mkv"
    final_identity=$(stat -c '%d:%i' -- "${OUTPUT_DIR}")
    assert_status_split 1 'single-stream remux checks its MKV result before transfer' \
        python3 "${HELPER}" build --allow-https-direct \
        --plan "${PLAN_FILE}" --output-dir "${OUTPUT_DIR}" \
        --staging-dir "${STAGING_DIR}" --private-dir "${PRIVATE_DIR}" \
        --aria2-input "${ARIA2_INPUT}" --manifest "${MANIFEST}" \
        --final-output-dir "${OUTPUT_DIR}" --final-output-identity "${final_identity}" \
        --final-extension mkv
    assert_plan_refusal '[DESTINATION_EXISTS] final media destination already exists'
    assert_no_transfer_artifacts 'Existing remux caused transfer artifacts.'
    assert_plan_component "${OUTPUT_DIR}/final.mkv" 'existing remux'

    new_case incomplete-final-preflight
    write_double_plan
    for final_dir in '' "${OUTPUT_DIR}"; do
        assert_status 65 'partial or empty final preflight arguments fail closed' \
            python3 "${HELPER}" build --allow-https-direct \
            --plan "${PLAN_FILE}" --output-dir "${OUTPUT_DIR}" \
            --staging-dir "${STAGING_DIR}" --private-dir "${PRIVATE_DIR}" \
            --aria2-input "${ARIA2_INPUT}" --manifest "${MANIFEST}" \
            --final-output-dir "${final_dir}"
        assert_no_transfer_artifacts 'Incomplete final preflight created transfer artifacts.'
    done
}

test_native_final_destination_preflight() {
    local scenario final_dir final_identity expected_status before='' after=''

    for scenario in absent regular symlink directory replaced-directory directory-symlink escaped-filename; do
        new_case "native-final-${scenario}"
        final_dir="${CASE_ROOT}/final 'quoted' % directory"
        mkdir -- "${final_dir}"
        final_identity=$(stat -c '%d:%i' -- "${final_dir}")
        expected_status=1
        case ${scenario} in
            absent) expected_status=0 ;;
            regular)
                printf 'existing final media\n' >"${final_dir}/native.mkv"
                before=$(stat -c '%d:%i:%s:%y:%z' -- "${final_dir}/native.mkv")
                ;;
            symlink) ln -s -- absent-target "${final_dir}/native.mkv" ;;
            directory) mkdir -- "${final_dir}/native.mkv" ;;
            replaced-directory)
                mv -- "${final_dir}" "${CASE_ROOT}/original-final"
                mkdir -- "${final_dir}"
                expected_status=65
                ;;
            directory-symlink)
                mv -- "${final_dir}" "${CASE_ROOT}/original-final"
                ln -s -- "${CASE_ROOT}/original-final" "${final_dir}"
                expected_status=70
                ;;
            escaped-filename) expected_status=65 ;;
            *) fail "Unknown native final-preflight scenario: ${scenario}" ;;
        esac
        local filename="${OUTPUT_DIR}/native.mp4"
        if [[ ${scenario} == escaped-filename ]]; then
            filename="${CASE_ROOT}/native.mp4"
        fi
        write_single_plan 'https://example.invalid/native.mp4' \
            "${filename}" 'qualification-native'
        assert_status_split "${expected_status}" "native final destination preflight: ${scenario}" \
            python3 "${HELPER}" check-native-final \
            --output-dir "${OUTPUT_DIR}" --plan "${PLAN_FILE}" \
            --final-output-dir "${final_dir}" --final-output-identity "${final_identity}"
        if ((expected_status == 1)); then
            assert_plan_refusal '[DESTINATION_EXISTS] final media destination already exists'
        fi
        if [[ ${scenario} == regular ]]; then
            after=$(stat -c '%d:%i:%s:%y:%z' -- "${final_dir}/native.mkv")
            assert_equals "${before}" "${after}" \
                'native preflight preserves final metadata and identity'
            assert_plan_component "${final_dir}/native.mkv" 'existing final media'
        elif [[ ${scenario} == symlink ]]; then
            assert_link_target "${final_dir}/native.mkv" absent-target 'Preserved final symlink'
            [[ ! -e ${final_dir}/absent-target && ! -L ${final_dir}/absent-target ]] \
                || fail 'Native preflight followed a destination symlink.'
        fi
    done
}

test_native_audio_final_destination_preflight() {
    local extension scenario final_dir final_identity target expected_status
    local before='' after='' before_bytes='' after_bytes='' expected_template=''
    local stem="native \$HOME 50% [planned]"

    for extension in m4a mp3; do
        for scenario in absent regular symlink hardlink directory; do
            new_case "native-audio-${extension}-${scenario}"
            final_dir="${CASE_ROOT}/final \$HOME % directory"
            mkdir -- "${final_dir}"
            final_identity=$(stat -c '%d:%i' -- "${final_dir}")
            target="${final_dir}/${stem}.${extension}"
            expected_status=1
            case ${scenario} in
                absent) expected_status=0 ;;
                regular) printf 'existing native audio\n' >"${target}" ;;
                symlink | hardlink)
                    printf 'foreign native audio\n' >"${CASE_ROOT}/foreign-audio"
                    if [[ ${scenario} == symlink ]]; then
                        ln -s -- "${CASE_ROOT}/foreign-audio" "${target}"
                    else
                        ln -- "${CASE_ROOT}/foreign-audio" "${target}"
                    fi
                    ;;
                directory) mkdir -- "${target}" ;;
                *) fail "Unknown native audio-preflight scenario: ${scenario}" ;;
            esac
            if [[ ${scenario} != absent ]]; then
                before=$(stat -c '%d:%i:%s:%h:%y:%z' -- "${target}")
                if [[ ${scenario} != directory ]]; then
                    before_bytes=$(sha256sum <"${target}")
                fi
            fi
            write_single_plan 'https://example.invalid/native-audio' \
                "${OUTPUT_DIR}/${stem}.${extension}" 'qualification-native'
            assert_status_split "${expected_status}" "native audio destination: ${extension}/${scenario}" \
                python3 "${HELPER}" check-native-final --mode audio \
                --output-dir "${OUTPUT_DIR}" --plan "${PLAN_FILE}" \
                --final-output-dir "${final_dir}" --final-output-identity "${final_identity}"
            if [[ ${scenario} == absent ]]; then
                expected_template="${OUTPUT_DIR}/native %(id&\$|\$)sHOME 50%% [planned].${extension}"
                assert_equals "${expected_template}" "${ASSERT_STDOUT}" \
                    'audio template preserves literal dollar/percent and the checked input extension'
                [[ ! -e ${target} && ! -L ${target} ]] \
                    || fail 'Audio preflight created the requested final file.'
            else
                assert_text_contains "${ASSERT_STDERR}" 'final media destination already exists' \
                    'audio collision is rejected by the no-overwrite guard'
                assert_equals '' "${ASSERT_STDOUT}" 'refused audio preflight emits no template'
                after=$(stat -c '%d:%i:%s:%h:%y:%z' -- "${target}")
                assert_equals "${before}" "${after}" 'audio collision preserves inode and metadata'
                if [[ ${scenario} != directory ]]; then
                    after_bytes=$(sha256sum <"${target}")
                    assert_equals "${before_bytes}" "${after_bytes}" \
                        'audio collision preserves existing bytes'
                fi
                if [[ ${scenario} == symlink ]]; then
                    [[ -L ${target} ]] || fail 'Audio preflight replaced a symlink.'
                fi
            fi
        done
    done

    new_case 'native-audio-invalid-extension'
    final_identity=$(stat -c '%d:%i' -- "${OUTPUT_DIR}")
    write_single_plan 'https://example.invalid/native-audio' \
        "${OUTPUT_DIR}/native.m4a][ext=mp3" 'qualification-native'
    assert_status_split 65 'audio extension cannot inject a yt-dlp format selector' \
        python3 "${HELPER}" check-native-final --mode audio \
        --output-dir "${OUTPUT_DIR}" --plan "${PLAN_FILE}" \
        --final-output-dir "${OUTPUT_DIR}" --final-output-identity "${final_identity}"
    assert_equals '' "${ASSERT_STDOUT}" 'invalid audio extension emits no usable template'
}

test_private_plan_duplicate_staging_names() {
    new_case 'duplicate-staging-names'
    write_double_plan
    assert_status 0 'duplicate staging fixture plan build' run_build
    printf 'first component\n' >"${STAGING_DIR}/item-000.download"
    printf 'second component\n' >"${STAGING_DIR}/item-001.download"

    # Mutating a private manifest must be rejected before publication starts,
    # not after moving a component and relying on filesystem rollback.
    python3 -I -B - "${HELPER}" "${MANIFEST}" <<'PY_DUPLICATE_STAGING'
import argparse
import errno
import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

helper_path = Path(sys.argv[1])
manifest_path = Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("private_aria2_duplicate_staging", helper_path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
staging = Path(manifest["staging_dir"])
control = staging / "item-001.download.aria2"
with control.open("xb") as handle:
    handle.write(b"unfinished")
original_lstat = os.lstat
inspection_failure = OSError(errno.EIO, "synthetic control check failure")


def fail_control_check(path, *args, **kwargs):
    if path == control:
        raise inspection_failure
    return original_lstat(path, *args, **kwargs)


def unexpected_publication(*_args):
    raise SystemExit("failed staging preflight reached publication")


with patch.object(module, "publish_without_overwrite", unexpected_publication):
    # Even the first component must stay in staging on a later inspection fault.
    with patch.object(os, "lstat", fail_control_check):
        try:
            module.commit_plan(argparse.Namespace(manifest=str(manifest_path)))
        except OSError as exc:
            if exc is not inspection_failure:
                raise
        else:
            raise SystemExit("control file inspection failure was ignored")
    if control.read_bytes() != b"unfinished":
        raise AssertionError("failed staging preflight changed the control file")
    control.unlink()
    manifest["items"][1]["staging_name"] = manifest["items"][0]["staging_name"]
    manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    try:
        module.commit_plan(argparse.Namespace(manifest=str(manifest_path)))
    except module.PlanError as exc:
        assert "duplicate staging filenames" in str(exc), exc
    else:
        raise SystemExit("duplicate staging source was accepted")

for item in manifest["items"]:
    try:
        Path(item["destination"]).lstat()
    except FileNotFoundError:
        continue
    raise AssertionError("duplicate staging source created a destination")
assert not (staging / "item-000.download").is_symlink()
assert (staging / "item-000.download").read_bytes() == b"first component\n"
assert not (staging / "item-001.download").is_symlink()
assert (staging / "item-001.download").read_bytes() == b"second component\n"
PY_DUPLICATE_STAGING
}

test_private_plan_publication_safety() {
    # Plan must itself be private.
    printf '%s\n' 'Private aria2 plan scenario: plan permissions'
    new_case 'plan-permissions'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'
    chmod 0644 -- "${PLAN_FILE}"

    assert_status_split 65 'world-readable plan is rejected' run_build
    assert_plan_refusal '[PLAN_INVALID] yt-dlp plan must not be accessible by group or other users'
    assert_no_transfer_artifacts 'Unsafe-plan rejection left private artifacts.'

    # Symlink staging entries must never be published.
    printf '%s\n' 'Private aria2 plan scenario: symlink rejection'
    new_case 'symlink'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 0 'symlink scenario plan build' run_build
    printf '%s\n' 'outside-data' >"${CASE_ROOT}/outside"
    ln -s -- "${CASE_ROOT}/outside" \
        "${STAGING_DIR}/item-000.download"

    assert_status_split 65 'staging symlink is rejected' run_commit
    assert_plan_refusal '[PLAN_INVALID] downloaded staging entry is unsafe: item-000.download'
    [[ ! -e ${OUTPUT_DIR}/final.mp4 && ! -L ${OUTPUT_DIR}/final.mp4 ]] \
        || fail 'Symlink staging entry was published.'
    [[ -L ${STAGING_DIR}/item-000.download && ${STAGING_DIR}/item-000.download -ef ${CASE_ROOT}/outside ]] \
        || fail 'Staging symlink was replaced or removed.'
    assert_plan_component "${CASE_ROOT}/outside" outside-data

    # Presence of aria2 control file means the transfer is incomplete.
    printf '%s\n' 'Private aria2 plan scenario: incomplete transfer rejection'
    new_case 'incomplete'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 0 'incomplete scenario plan build' run_build
    printf '%s\n' 'partial-data' \
        >"${STAGING_DIR}/item-000.download"
    : >"${STAGING_DIR}/item-000.download.aria2"

    assert_status_split 65 'aria2 incomplete transfer is rejected' run_commit
    assert_plan_refusal '[PLAN_INVALID] aria2 transfer is incomplete: item-000.download'
    [[ ! -e ${OUTPUT_DIR}/final.mp4 && ! -L ${OUTPUT_DIR}/final.mp4 ]] \
        || fail 'Incomplete aria2 transfer was published.'
    assert_plan_component "${STAGING_DIR}/item-000.download" partial-data
    [[ -f ${STAGING_DIR}/item-000.download.aria2 && ! -L ${STAGING_DIR}/item-000.download.aria2 &&
        ! -s ${STAGING_DIR}/item-000.download.aria2 ]] || fail 'Incomplete transfer lost its control file.'

    # Existing destinations must be preserved.
    printf '%s\n' 'Private aria2 plan scenario: overwrite refusal'
    new_case 'overwrite'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status_split 0 'overwrite scenario plan build' run_build
    printf '%s\n' 'new-data' \
        >"${STAGING_DIR}/item-000.download"
    printf '%s\n' 'existing-data' \
        >"${OUTPUT_DIR}/final.mp4"

    assert_status_split 1 'existing destination is rejected' run_commit
    assert_plan_refusal '[DESTINATION_EXISTS] destination already exists'
    assert_plan_component "${OUTPUT_DIR}/final.mp4" existing-data
    assert_plan_component "${STAGING_DIR}/item-000.download" new-data
}

test_network_media_permissions() {
    local source_identity=''
    local retained_source_identity=''
    local output_identity=''
    local file_count=''

    printf '%s\n' 'Private aria2 plan scenario: permissive media, private metadata'
    new_case 'permissive-media-private-metadata'
    mkdir -- "${CASE_ROOT}/network destination é"
    chmod 0777 -- "${CASE_ROOT}/network destination é"
    write_single_plan \
        'https://example.invalid/media.mp4?token=fictitious-signed-token' \
        "${OUTPUT_DIR}/final.mp4" 'fictitious-private-header'

    assert_status 0 'private plan remains accepted beside permissive media' run_classify
    assert_status 0 'media permissions do not impose metadata permissions' run_build
    assert_private_file "${ARIA2_INPUT}" 'separate private aria2 input'
    assert_private_file "${MANIFEST}" 'separate private manifest'
    printf 'downloaded media\n' >"${STAGING_DIR}/item-000.download"
    assert_status 0 'local staging component publication' run_commit
    source_identity=$(stat -c '%d:%i' -- "${OUTPUT_DIR}/final.mp4")
    output_identity=$(stat -c '%d:%i' -- "${CASE_ROOT}/network destination é")
    assert_status 0 'permissive final media publication' \
        python3 "${HELPER}" publish-media \
        --source "${OUTPUT_DIR}/final.mp4" \
        --source-identity "${source_identity}" \
        --output-dir "${CASE_ROOT}/network destination é" \
        --output-identity "${output_identity}"
    assert_plan_component "${CASE_ROOT}/network destination é/final.mp4" 'downloaded media'
    assert_path_mode "${CASE_ROOT}/network destination é/final.mp4" 644 'only the published media gains read access'
    assert_path_mode "${OUTPUT_DIR}/final.mp4" 600 'local publication source stays private'
    file_count=$(find "${CASE_ROOT}/network destination é" -mindepth 1 -maxdepth 1 -printf . | wc -c) \
        || test_error 'Cannot enumerate the media destination.'
    [[ ${file_count} == 1 ]] \
        || fail 'Private metadata was created in the media destination.'
    # Restore the published component so only the directory mode prevents the next commit.
    [[ ! -e ${STAGING_DIR}/item-000.download && ! -L ${STAGING_DIR}/item-000.download ]] \
        || fail 'The staging name was not released after the first commit.'
    mv -T -- "${OUTPUT_DIR}/final.mp4" "${STAGING_DIR}/item-000.download"
    chmod 0777 -- "${STAGING_DIR}"
    assert_status 65 'private local media staging remains strict' run_commit
    assert_text_contains "${ASSERT_OUTPUT}" 'Error: [PLAN_INVALID] staging directory must have mode 0700' \
        'private staging mode caused the refusal'
    retained_source_identity=$(stat -c '%d:%i' -- "${STAGING_DIR}/item-000.download") \
        || test_error "Cannot read the staging source identity after refusal (stat status $?)."
    assert_equals "${source_identity}" "${retained_source_identity}" \
        'the staging refusal preserves the source identity'
    assert_status 0 'the staging refusal preserves the source bytes' \
        cmp -s -- "${STAGING_DIR}/item-000.download" - <<<'downloaded media'
    chmod 0700 -- "${STAGING_DIR}"
    assert_status 0 'the same staged source is accepted with private mode' run_commit
    assert_status 0 'the accepted component retains its bytes' \
        cmp -s -- "${OUTPUT_DIR}/final.mp4" - <<<'downloaded media'
}

test_space_admission_before_transfer() {
    new_case 'space-admission-before-transfer'
    python3 -I -B - "${PROJECT_DIR}/src" "${CASE_ROOT}" <<'PY_SPACE_ADMISSION'
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

project, root = map(Path, sys.argv[1:])
source = (project / 'download-video.sh').read_text().rsplit('main "$@"', 1)[0]
controlled = root / 'controlled-space.py'
controlled.write_text('''import importlib.util
import os
import sys
from types import SimpleNamespace

assert sys.flags.isolated and sys.flags.dont_write_bytecode
assert sys.argv[2] == 'check-space'
spec = importlib.util.spec_from_file_location('original_helper', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
# Only filesystem type/capacity are synthetic; JSON and directory checks run.
module.filesystem_type = lambda descriptor: 0xEF53
module.os.fstatvfs = lambda descriptor: SimpleNamespace(
    f_bavail=int(os.environ['FIXTURE_CAPACITY']), f_frsize=1)
sys.argv = sys.argv[1:]
raise SystemExit(module.main())
''')
floor = 64 * 1024 * 1024
plans = (
    ('inherited-size', {'filesize': 30, 'requested_downloads': [{}]}),
    ('inherited-components', {'requested_formats': [{'filesize': 10}, {'filesize_approx': 20}],
                              'requested_downloads': [{}]}),
    ('expanded-size', {'requested_downloads': [{'filesize': 30}]}),
)
for label, payload in plans:
    for available, expected in ((floor + 89, 73), (floor + 90, 0)):
        case = root / f'{label}-{available}'
        case.mkdir(mode=0o700)
        output, final = case / 'workspace', case / 'final'
        output.mkdir(mode=0o700)
        final.mkdir(mode=0o700)
        plan = case / 'plan.json'
        plan.write_text(json.dumps(payload))
        events = case / 'events'
        engine = case / 'engine.sh'
        # Execute production main() and its actual check-space branch. Earlier
        # setup is controlled; independently observable transfer/publication
        # phases prove both refusal and that the positive path can reach them.
        engine.write_text(source + '\n' + f'''
cleanup() {{ :; }}
parse_arguments() {{ :; }}
resolve_requested_url() {{ :; }}
validate_mode_selection() {{ :; }}
initialize_runtime_dependencies() {{ :; }}
prepare_output_directory() {{
    OUTPUT_DIR={shlex.quote(str(output))}
    FINAL_OUTPUT_DIR={shlex.quote(str(final))}
    MEDIA_WORKSPACE=${{OUTPUT_DIR}}
}}
prepare_private_work_files() {{
    PRIVATE_ARIA2_HELPER={shlex.quote(str(project / 'private-aria2-plan.py'))}
    PRIVATE_ARIA2_PLAN={shlex.quote(str(plan))}
}}
configure_download_options() {{ :; }}
plan_selected_transport() {{ :; }}
acquire_resource_reservations() {{ :; }}
configure_download_reporting() {{ printf '%s\\n' reporting >>{shlex.quote(str(events))}; }}
execute_selected_transport() {{
    printf '%s\\n' transport >>{shlex.quote(str(events))}
    printf '%s\\n' 'synthetic transferred media' >"${{OUTPUT_DIR}}/media.bin"
}}
finalize_download() {{
    printf '%s\\n' publication >>{shlex.quote(str(events))}
    cp -- "${{OUTPUT_DIR}}/media.bin" "${{FINAL_OUTPUT_DIR}}/media.bin"
}}
python3() {{
    [[ $# == 8 && $1 == -I && $2 == -B && $3 == "$PRIVATE_ARIA2_HELPER" && $4 == check-space ]] || exit 98
    command {shlex.quote(sys.executable)} "$1" "$2" {shlex.quote(str(controlled))} "${{@:3}}"
}}
main "$@"
''')
        result = subprocess.run(['bash', str(engine)], env={**os.environ, 'FIXTURE_CAPACITY': str(available)},
                                text=True, capture_output=True, timeout=10)
        try:
            events.lstat()
        except FileNotFoundError:
            phases = []
        else:
            assert events.is_file() and not events.is_symlink(), 'invalid transfer record'
            phases = events.read_text(encoding='ascii').splitlines()
        workspace_files, final_files = list(output.iterdir()), list(final.iterdir())
        assert result.returncode == expected, (label, result.returncode, expected, phases,
                                               workspace_files, final_files, result.stderr)
        if expected:
            assert 'insufficient local disk space' in result.stderr, (label, result.stderr)
            assert not phases and not workspace_files and not final_files, label
        else:
            assert phases == ['reporting', 'transport', 'publication'], (label, phases)
            assert (final / 'media.bin').read_bytes() == b'synthetic transferred media\n', label
print('Engine space admission refuses insufficient inherited sizes before transfer and publication.')
PY_SPACE_ADMISSION
}

test_private_roots_and_media_faults() {
    printf '%s\n' 'Private aria2 plan scenario: private roots and publication fault boundaries'
    new_case 'network-publication-boundaries'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_NETWORK_BOUNDARIES'
import argparse
import ctypes
import errno
import importlib.util
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

spec = importlib.util.spec_from_file_location("network_publication", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = Path(sys.argv[2])


def identity(path):
    metadata = path.lstat()
    return f"{metadata.st_dev}:{metadata.st_ino}"


def mkdir(path, mode=0o700):
    path.mkdir(mode=mode)
    path.chmod(mode)
    return path


def prepare(name):
    case = mkdir(root / name)
    local = mkdir(case / "local")
    output = mkdir(case / "shared output é", 0o777)
    source = local / "media file é &.mp4"
    source.write_bytes(b"verified media bytes\n" * 65537)
    source.chmod(0o600)
    args = argparse.Namespace(source=str(source), source_identity=identity(source),
                              output_dir=str(output), output_identity=identity(output))
    return source, output, args


def fail_with(error_number):
    def injected(*args, **kwargs):
        raise OSError(error_number, "injected filesystem failure")
    return injected


def failure(args, expected):
    try:
        module.publish_media(args)
    except expected as error:
        return error
    raise AssertionError("publication unexpectedly succeeded")


def no_read_grant():
    return patch.object(module.os, "fchmod", side_effect=AssertionError("premature read grant"))


# Test candidate decisions and real exclusive creation. Only the filesystem
# identity of deliberately rejected candidates is simulated; permissions,
# ownership, directory descriptors and file creation remain real.
candidate = mkdir(root / "candidate")
fallback = mkdir(root / "fallback")
app = f"yt-dlp-aria2-downloader-{os.geteuid()}"

# A failing Linux close may already have released the descriptor number.
# Use real directory handles and inject the diagnostic only after their release.
def check_directory_close_failure(also_fail_cleanup):
    opened = []
    closed = []
    primary = OSError(errno.EIO, "injected parent close failure")
    real_open, real_close = os.open, os.close

    def open_directory(*args, **kwargs):
        handle = real_open(*args, **kwargs)
        opened.append(handle)
        return handle

    def close_directory(handle):
        closed.append(handle)
        real_close(handle)
        if len(closed) == 1:
            raise primary
        if also_fail_cleanup:
            raise OSError(errno.EIO, "injected cleanup failure")

    try:
        with patch.object(module.os, "open", open_directory), patch.object(module.os, "close", close_directory):
            try:
                with module.directory_descriptor(candidate):
                    raise AssertionError("directory traversal continued after close failure")
            except OSError as error:
                assert error is primary, "directory cleanup replaced the primary error"
                assert bool(getattr(error, "__notes__", ())) == also_fail_cleanup
        assert len(opened) == 2 and closed == opened, "each owned descriptor must be closed exactly once"
        for handle in opened:
            try:
                os.fstat(handle)
            except OSError as error:
                assert error.errno == errno.EBADF
            else:
                raise AssertionError("directory handle remained open")
    finally:
        for handle in set(opened) - set(closed):
            real_close(handle)


for also_fail_cleanup in (False, True):
    check_directory_close_failure(also_fail_cleanup)


def check_probe_cleanup(fail_sync, fail_close, fail_unlink):
    phases = []
    first = OSError(errno.ENOSPC, "injected primary")
    close_error = OSError(errno.EIO, "injected close")
    unlink_error = OSError(errno.EPERM, "injected unlink")
    parent = mkdir(root / f"probe-errors-{fail_sync}-{fail_close}-{fail_unlink}")
    real_fsync, real_close, real_unlink = os.fsync, os.close, os.unlink

    def sync(descriptor):
        assert Path(os.readlink(f"/proc/self/fd/{descriptor}")).name.startswith(".probe-")
        phases.append("sync")
        if fail_sync:
            raise first
        real_fsync(descriptor)

    def close(descriptor):
        is_probe = Path(os.readlink(f"/proc/self/fd/{descriptor}")).name.startswith(".probe-")
        real_close(descriptor)
        if is_probe:
            phases.append("close")
            if fail_close:
                raise close_error

    def unlink(name, *, dir_fd):
        assert name.startswith(".probe-")
        phases.append("unlink")
        if fail_unlink:
            raise unlink_error
        real_unlink(name, dir_fd=dir_fd)

    with (patch.object(module.os, "fsync", sync), patch.object(module.os, "close", close),
          patch.object(module.os, "unlink", unlink)):
        try:
            module.prepare_private_root(parent, runtime=True, disk=False)
        except OSError as error:
            assert error is (first if fail_sync else close_error if fail_close else unlink_error)
            notes = getattr(error, "__notes__", ())
            assert ("Private-root probe close also failed (errno 5)." in notes) == (fail_sync and fail_close)
            assert ("Private-root probe unlink also failed (errno 1)." in notes) == (fail_unlink and (fail_sync or fail_close))
        else:
            raise AssertionError("private-root admission ignored a probe failure")
    assert phases == ["sync", "close", "unlink"], phases
    # Observe the private root before the containing test fixture removes it.
    assert len(list((parent / app).iterdir())) == int(fail_unlink)


for faults in ((False, True, False), (True, True, False), (True, False, True),
               (True, True, True), (False, True, True), (False, False, True)):
    check_probe_cleanup(*faults)


def check_probe_writes(limits, expected_errno):
    parent = mkdir(root / ("write-counts-" + "-".join(map(str, limits))))
    requests, committed, synced = [], [], []
    real_write, real_fsync = os.write, os.fsync

    def write(descriptor, data):
        assert Path(os.readlink(f"/proc/self/fd/{descriptor}")).name.startswith(".probe-")
        position = len(requests)
        requests.append(bytes(data))
        limit = limits[position] if position < len(limits) else len(data)
        count = real_write(descriptor, data[:limit]) if limit else 0
        committed.append(count)
        return count

    def sync(descriptor):
        synced.append(Path(f"/proc/self/fd/{descriptor}").read_bytes())
        real_fsync(descriptor)

    with patch.object(module.os, "write", write), patch.object(module.os, "fsync", sync):
        try:
            selected = module.prepare_private_root(parent, runtime=True, disk=False)
        except OSError as error:
            assert expected_errno is not None and expected_errno == error.errno
            assert error.strerror == "private storage probe made no write progress"
        else:
            assert expected_errno is None, "a zero-progress write admitted the private root"
            assert selected == parent / app
    assert requests and requests[0]
    assert synced == ([] if expected_errno else [requests[0]])
    assert len(requests) == len(limits) + int(expected_errno is None)
    offset = 0
    for requested, count in zip(requests, committed, strict=True):
        assert requested == requests[0][offset:]
        offset += count
    assert not list((parent / app).iterdir())


for limits, expected_errno in (((), None), ((0,), errno.EIO), ((3,), None),
                              ((3, 2), None), ((3, 0), errno.EIO)):
    check_probe_writes(limits, expected_errno)

# A decimal spelling can satisfy the identity grammar and still exceed the
# interpreter's conversion limit. The CLI must reject either component before
# changing the source file or creating a destination entry.
identity_source, identity_output, identity_args = prepare("decimal-identity")
source_contents = identity_source.read_bytes()
source_inode = identity(identity_source)
digit_limit = sys.int_info.str_digits_check_threshold
long_field = "9" * (digit_limit + 1)
for option, invalid in (("--output-identity", long_field + ":1"),
                        ("--source-identity", "1:" + long_field)):
    argv = [sys.executable, "-I", "-B", "-X", f"int_max_str_digits={digit_limit}",
            str(Path(sys.argv[1]).resolve()), "publish-media",
            "--source", str(identity_source), "--source-identity", identity_args.source_identity,
            "--output-dir", str(identity_output), "--output-identity", identity_args.output_identity]
    argv[argv.index(option) + 1] = invalid
    result = subprocess.run(argv, capture_output=True, timeout=10)
    assert result.returncode == 65 and not result.stdout, option
    assert b"invalid recorded filesystem identity" in result.stderr and b"Traceback" not in result.stderr, option
    assert identity(identity_source) == source_inode and identity_source.read_bytes() == source_contents
    assert not list(identity_output.iterdir())
assert module.parse_identity("0007:0009") == (7, 9)

# Validate the reader's two owners separately. A failed fdopen of a real
# directory leaves its input descriptor open on the supported platform.
json_input = root / "private-read.json"
json_input.write_text("{}", encoding="utf-8")
json_input.chmod(0o600)

# EIO while inspecting an opened input is a storage failure even when its
# content is valid JSON. Fail before decoding and release the descriptor.
json_fstat = os.fstat
json_identity = json_input.stat()
json_refusal = OSError(errno.EIO, "PRIVATE_JSON_INPUT")
json_descriptors = []


def refuse_json_attributes(descriptor):
    info = json_fstat(descriptor)
    if os.path.samestat(info, json_identity):
        json_descriptors.append(descriptor)
        raise json_refusal
    return info


with patch.object(os, "fstat", refuse_json_attributes), patch.object(module.json, "load") as decode:
    try:
        module.read_json(json_input, "fixture")
    except module.PlanError as error:
        assert error.__cause__ is json_refusal
        assert error.diagnostic_id == "PRIVATE_STORAGE" and error.errno_number == errno.EIO
        assert str(error) == "unable to read fixture"
    else:
        raise AssertionError("private JSON reader ignored a failed descriptor inspection")
decode.assert_not_called()
json_descriptor, = json_descriptors
try:
    os.fstat(json_descriptor)
except OSError as closed:
    assert closed.errno == errno.EBADF
else:
    raise AssertionError("private JSON reader retained the unverified descriptor")

# The decoder controls its own nesting limit. Preserve its primary error
# and close the borrowed stream without assuming a particular decoder depth.
depth_failure = RecursionError("synthetic decoder refusal")
with patch.object(module.json, "load", side_effect=depth_failure) as decode:
    try:
        module.read_json(json_input, "fixture")
    except module.PlanError as error:
        assert str(error) == "unable to read valid JSON from fixture"
        assert error.__cause__ is depth_failure
    else:
        raise AssertionError("private JSON reader admitted a refused decode")
decode.assert_called_once()
assert decode.call_args.args[0].closed

# Inject a distinct ValueError at stream acquisition. It must retain its
# own identity rather than being attributed to the JSON decoder.
setup_failure = ValueError("synthetic stream setup refusal")
with patch.object(module.os, "fdopen", side_effect=setup_failure) as setup:
    try:
        module.read_json(json_input, "fixture")
    except ValueError as error:
        assert error is setup_failure
    else:
        raise AssertionError("private JSON reader admitted a failed stream setup")
setup.assert_called_once()
try:
    os.fstat(setup.call_args.args[0])
except OSError as closed:
    assert closed.errno == errno.EBADF
else:
    raise AssertionError("private JSON reader retained the failed setup descriptor")

real_open = os.open
opened_directories = []


def open_directory_for_stream(path, flags, *args, **options):
    if path == json_input.name:
        descriptor = real_open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=options["dir_fd"])
        opened_directories.append(descriptor)
        return descriptor
    return real_open(path, flags, *args, **options)


try:
    with patch.object(os, "open", open_directory_for_stream):
        try:
            module.read_json(json_input, "fixture")
        except module.PlanError as error:
            assert isinstance(error.__cause__, IsADirectoryError) and error.__cause__.errno == errno.EISDIR
        else:
            raise AssertionError("JSON reader admitted a directory")
    assert len(opened_directories) == 1
    try:
        os.fstat(opened_directories[0])
    except OSError as error:
        assert error.errno == errno.EBADF
    else:
        raise AssertionError("JSON reader retained a descriptor after failed stream construction")
finally:
    for descriptor in opened_directories:
        try:
            current = os.fstat(descriptor)
        except OSError as error:
            assert error.errno == errno.EBADF
        else:
            assert os.path.samestat(current, json_input.parent.stat())
            os.close(descriptor)


def check_json_read_close(valid):
    json_input.write_text("{}" if valid else "{", encoding="utf-8")
    close_error = OSError(errno.EIO, "injected stream close")
    closed = []

    class FailingClose(io.TextIOWrapper):
        def close(self):
            if self.closed:
                return
            closed.append(self.fileno())
            super().close()
            raise close_error

    def reader(descriptor, mode, *, encoding, closefd=True):
        assert mode == "r" and encoding == "utf-8"
        return FailingClose(io.FileIO(descriptor, mode, closefd=closefd), encoding=encoding)

    with patch.object(os, "fdopen", reader):
        try:
            module.read_json(json_input, "fixture")
        except module.PlanError as error:
            primary = error.__cause__
            if valid:
                assert primary is close_error
                assert error.diagnostic_id == "PRIVATE_STORAGE" and error.errno_number == errno.EIO
            else:
                assert error.diagnostic_id == "PLAN_INVALID" and error.errno_number is None
                assert isinstance(primary, json.JSONDecodeError) and primary.pos == 1
                assert primary.__notes__ == ["Private JSON stream close also failed (errno 5)."]
        else:
            raise AssertionError("JSON reader ignored a failed stream close")
    assert len(closed) == 1
    try:
        os.fstat(closed[0])
    except OSError as error:
        assert error.errno == errno.EBADF
    else:
        raise AssertionError("JSON reader retained the underlying descriptor")


for valid_document in (True, False):
    check_json_read_close(valid_document)

# Exercise the production fstatfs buffer decoding and local-storage decision
# on real directory descriptors. CIFS may report either CIFS_SUPER_MAGIC or
# SMB2_SUPER_MAGIC; Unix mode 0700 alone must never make either one local.
candidate_identity = candidate.stat()
for magic, local in (
    (0xEF53, True), (0x58465342, True), (0x9123683E, True),
    (0x2FC12FC1, True), (0x01021994, True),
    (0x517B, False), (0xFF534D42, False), (0xFE534D42, False),
    (0x6969, False), (0x65735546, False), (0xDEADBEEF, False),
):
    def injected_fstatfs(descriptor, buffer):
        opened = os.fstat(descriptor)
        assert (opened.st_dev, opened.st_ino) == (
            candidate_identity.st_dev, candidate_identity.st_ino)
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ulong))[0] = magic
        return 0

    probe = Mock(side_effect=injected_fstatfs)
    with patch.object(module.ctypes, "CDLL", return_value=SimpleNamespace(fstatfs=probe)):
        with module.directory_descriptor(candidate) as descriptor:
            assert module.filesystem_type(descriptor) == magic
            for disk in (False, True):
                accepted = local and (not disk or magic != 0x01021994)
                try:
                    module.require_local_filesystem(descriptor, disk=disk)
                except module.PlanError:
                    assert not accepted, hex(magic)
                else:
                    assert accepted, hex(magic)
        assert module.media_local_safe(argparse.Namespace(output_dir=str(candidate))) == (
            0 if local else 1)
    assert probe.call_count == 4

failed_probe = Mock(return_value=-1)
with (patch.object(module.ctypes, "CDLL", return_value=SimpleNamespace(fstatfs=failed_probe)) as load_libc,
      patch.object(module.ctypes, "get_errno", return_value=errno.EIO) as read_errno):
    assert module.media_local_safe(argparse.Namespace(output_dir=str(candidate))) == 1
    failed_probe.assert_called_once()
    read_errno.assert_called_once_with()
    # The public refusal hides errno. Check it at the descriptor boundary.
    with module.directory_descriptor(candidate) as descriptor:
        try:
            module.filesystem_type(descriptor)
        except OSError as error:
            assert error.errno == errno.EIO, "failed fstatfs reported a different errno"
        else:
            raise AssertionError("failed fstatfs returned a filesystem type")
        assert failed_probe.call_count == 2 and failed_probe.call_args.args[0] == descriptor, \
            "descriptor probe missed the second fstatfs"
assert read_errno.call_args_list == [call(), call()], "fstatfs did not read both saved errno values"
assert load_libc.call_args_list == [call(None, use_errno=True), call(None, use_errno=True)], \
    "fstatfs must enable ctypes errno exchange"

for invalid in (Path("relative"), root / "absent"):
    with patch.object(module, "private_root_candidates", return_value=[(invalid, True), (fallback, False)]):
        assert module.select_private_root() == fallback / app
candidate.chmod(0o755)
with patch.object(module, "private_root_candidates", return_value=[(candidate, True), (fallback, False)]):
    assert module.select_private_root() == fallback / app
assert stat.S_IMODE(candidate.stat().st_mode) == 0o755
candidate.chmod(0o700)
with patch.object(module, "private_root_candidates", return_value=[(candidate, True)]):
    assert module.select_private_root() == candidate / app
    assert stat.S_IMODE((candidate / app).stat().st_mode) == 0o700
    assert not list((candidate / app).iterdir())
    (candidate / app).chmod(0o755)
    try:
        module.select_private_root()
    except module.PlanError:
        pass
    else:
        raise AssertionError("existing nonprivate application root was accepted")
    assert stat.S_IMODE((candidate / app).stat().st_mode) == 0o755
    (candidate / app).chmod(0o700)
    with patch.object(module, "filesystem_type", return_value=0xFF534D42):
        try:
            module.select_private_root()
        except module.PlanError:
            pass
        else:
            raise AssertionError("network-backed private root was accepted")
    with patch.object(module, "filesystem_type", return_value=0x01021994):
        try:
            module.select_private_root(disk=True)
        except module.PlanError:
            pass
        else:
            raise AssertionError("memory filesystem accepted for full-media disk fallback")
with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "relative", "HOME": str(root)}, clear=True):
    assert module.private_root_candidates(disk=False, no_runtime=False)[0] == (Path("relative"), True)
    assert all(path != Path("relative") for path, _ in module.private_root_candidates(disk=False, no_runtime=True))
with patch.dict(os.environ, {}, clear=True):
    assert module.private_root_candidates(disk=False, no_runtime=False)[0] == (Path("/tmp"), False)

# Size estimates do not allocate real data. Simulate only the disk type and
# available capacity; parse a real private JSON file through the production API.
space_dir = mkdir(root / "space-estimates")
space_plan = space_dir / "plan.json"
space_args = argparse.Namespace(plan=str(space_plan), output_dir=str(space_dir), allow_https_direct=False)
floor = 64 * 1024 * 1024
known = {"requested_downloads": [{"requested_formats": [
    {"filesize": 10}, {"filesize_approx": 20},
]}]}
mixed = {"requested_downloads": [{"requested_formats": [{"filesize": 10}, {}]}]}
unknown = {"requested_downloads": [{}]}
estimates = [
    ("selected components", known, 30, False),
    ("mixed sizes", mixed, 10, True),
    ("unknown size", unknown, 0, True),
    ("inherited exact size", {"filesize": 30, "requested_downloads": [{}]}, 30, False),
    ("inherited approximate size", {"filesize_approx": 30, "requested_downloads": [{}]}, 30, False),
    ("selected size overrides root", {"filesize": 100, "requested_downloads": [{"filesize": 30}]}, 30, False),
    ("explicit null exact size", {"filesize": 100, "requested_downloads": [{"filesize": None}]}, 0, True),
    ("explicit null approximate size", {"filesize_approx": 100,
        "requested_downloads": [{"filesize_approx": None}]}, 0, True),
    ("null exact size permits approximation", {"filesize": 100, "filesize_approx": 30,
        "requested_downloads": [{"filesize": None}]}, 30, False),
    ("inherited components", {"requested_formats": known["requested_downloads"][0]["requested_formats"],
        "requested_downloads": [{}]}, 30, False),
    ("selected components override root", {"requested_formats": [{"filesize": 100}],
        **known}, 30, False),
    ("explicit null components", {"filesize": 20, "requested_formats": [{"filesize": 100}],
        "requested_downloads": [{"requested_formats": None}]}, 20, False),
    ("exact size precedes approximation", {"filesize": 20, "filesize_approx": 100,
        "requested_downloads": [{}]}, 20, False),
    ("fractional size keeps integer estimate", {"filesize": 30.75,
        "requested_downloads": [{}]}, 30, False),
    ("zero size permits approximation", {"filesize": 0, "filesize_approx": 30,
        "requested_downloads": [{}]}, 30, False),
    ("invalid truthy size does not permit approximation", {"filesize": -1, "filesize_approx": 30,
        "requested_downloads": [{}]}, 0, True),
]
for invalid_size in (True, False, "30", -1, 0, 2**63, float("inf"), float("nan")):
    estimates.append((f"invalid inherited size {invalid_size!r}",
                      {"filesize": invalid_size, "requested_downloads": [{}]}, 0, True))
    estimates.append((f"invalid selected size overrides root {invalid_size!r}",
                      {"filesize": 100, "requested_downloads": [{"filesize": invalid_size}]}, 0, True))
for label, payload, expected_bytes, incomplete in estimates:
    required = floor + 3 * expected_bytes
    for available, succeeds in ((required - 1, False), (required, True)):
        space_plan.write_text(json.dumps(payload), encoding="utf-8")
        diagnostics = io.StringIO()
        with patch.object(module, "filesystem_type", return_value=0xEF53), \
                patch.object(module.os, "fstatvfs", return_value=SimpleNamespace(f_bavail=available, f_frsize=1)), \
                redirect_stderr(diagnostics):
            try:
                status = module.check_space(space_args)
            except module.PlanError as exc:
                assert not succeeds and "insufficient local disk space" in str(exc), label
            else:
                assert succeeds and status == 0, label
        assert ("media size is unknown" in diagnostics.getvalue()) == (succeeds and incomplete), label
# Insufficient diagnostic storage cannot reverse measured space admission.
space_plan.write_text(json.dumps(unknown), encoding="utf-8")
with (patch.object(module, "filesystem_type", return_value=0xEF53),
      patch.object(module.os, "fstatvfs", return_value=SimpleNamespace(f_bavail=floor, f_frsize=1)),
      patch.object(module, "render_diagnostic", side_effect=OSError(errno.ENOSPC, "diagnostic fixture")) as warning):
    assert module.check_space(space_args) == 0
warning.assert_called_once_with("SPACE_UNKNOWN", "media size is unknown; local disk space cannot be guaranteed", severity="Warning")
# These admissions use the same merged component list. A selection falls
# back to the whole download only when the field is absent or null.
for invalid_formats in (False, 0, "", {}, []):
    for location, payload in (
            ("root", {"requested_formats": invalid_formats, "requested_downloads": [{}]}),
            ("override", {"requested_formats": [{"filesize": 10}],
                          "requested_downloads": [{"requested_formats": invalid_formats}]})):
        payload.update(format_id="root", protocol="http", url="http://example.invalid/media", filesize=1)
        space_plan.write_text(json.dumps(payload), encoding="utf-8")
        for command in (module.classify_plan, module.check_space, module.progress_plan):
            case = (command.__name__, location, invalid_formats)
            try:
                command(space_args)
            except module.PlanError as exc:
                assert exc.diagnostic_id == "PLAN_INVALID", case
                assert str(exc) == "requested_formats must be a non-empty JSON array", case
            else:
                raise AssertionError(f"accepted a malformed component list: {case!r}")
for payload in ([], {}, {"requested_downloads": []}, {"requested_downloads": ["invalid"]},
                {"requested_formats": "invalid", "requested_downloads": [{}]},
                {"requested_formats": ["invalid"], "requested_downloads": [{}]},
                {"requested_downloads": [{"requested_formats": "invalid"}]},
                {"requested_downloads": [{"requested_formats": ["invalid"]}]}):
    space_plan.write_text(json.dumps(payload), encoding="utf-8")
    try:
        module.check_space(space_args)
    except module.PlanError:
        pass
    else:
        raise AssertionError("space check accepted a malformed plan")
space_plan.write_text("{invalid JSON", encoding="utf-8")
try:
    module.check_space(space_args)
except module.PlanError:
    pass
else:
    raise AssertionError("space check accepted invalid JSON")

# A complete copy is never shown under its final name before finalization.
source, output, args = prepare("copy-phases")
real_write = module.os.write
seen_copy = False
result_path = output / source.name
record = os.fsencode(result_path) + b"\n"
record_writes = []


def inspect_copy(descriptor, data):
    global seen_copy
    if descriptor == receipt.fileno():
        assert seen_copy and result_path.read_bytes() == source.read_bytes()
        assert result_path.stat().st_mode & 0o444 == 0o444
        assert data == record[sum(record_writes):]
        count = real_write(descriptor, data if record_writes else data[:1])
        record_writes.append(count)
        return count
    seen_copy = True
    assert source.exists() and not (output / source.name).exists()
    assert len(list(output.iterdir())) == 1
    assert list(output.iterdir())[0].name.endswith(".partial")
    assert stat.S_IMODE(os.fstat(descriptor).st_mode) == 0o600
    return real_write(descriptor, data)


with tempfile.TemporaryFile() as receipt, redirect_stdout(receipt), patch.object(module.os, "write", inspect_copy):
    assert module.publish_media(args) == 0
    assert record_writes[0] == 1 and len(record_writes) >= 2
    receipt.seek(0)
    assert receipt.read() == record
assert seen_copy and source.read_bytes() == (output / source.name).read_bytes()
assert len(list(output.iterdir())) == 1

# Modify the opened source inode only after the first destination write.
# The constant-size case specifically needs the post-copy timestamp check;
# checking only the destination length cannot detect its mixed generation.
for change_size in (False, True):
    source, output, args = prepare(f"in-place-source-{change_size}")
    original_inode = identity(source)
    changed = False

    def mutate_during_copy(descriptor, data):
        global changed
        count = real_write(descriptor, data)
        if not changed:
            changed = True
            with source.open("r+b") as writer:
                writer.write(b"changed generation")
                if change_size:
                    writer.truncate(source.stat().st_size + 1024)
                writer.flush()
                os.fsync(writer.fileno())
        return count

    with patch.object(module.os, "write", mutate_during_copy), no_read_grant():
        try:
            module.publish_media(args)
        except module.PlanError as error:
            assert str(error) == "local media changed during publication"
            assert error.publication_diagnostic == ("copy-validation", "changed", False, False)
        else:
            raise AssertionError(f'in-place source mutation accepted: changed-size={change_size}')
    assert changed and identity(source) == original_inode
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert source.read_bytes().startswith(b"changed generation")
    assert not list(output.iterdir()), "unstable source published or temporary leaked"

# Exercise an actual device boundary when the host offers one. This is a real
# filesystem copy qualification, not an SMB mount qualification.
source, output, args = prepare("cross-device")
cross_device_tested = False
for parent in ("/var/tmp", "/dev/shm"):
    try:
        directory = tempfile.TemporaryDirectory(prefix="yt-dlp-cross-device-", dir=parent)
    except OSError:
        continue
    with directory as directory_name:
        remote = Path(directory_name)
        if remote.stat().st_dev == source.stat().st_dev:
            continue
        args.output_dir = str(remote)
        args.output_identity = identity(remote)
        assert module.publish_media(args) == 0
        assert source.read_bytes() == (remote / source.name).read_bytes()
        cross_device_tested = True
        break
print("Real cross-device copy: passed" if cross_device_tested else "Real cross-device copy: NOT EXECUTED (one available filesystem)")

source_one, output, args_one = prepare("concurrent-one")
source_two, _, args_two = prepare("concurrent-two")
source_two.write_bytes(b"second complete media\n" * 65537)
args_two.output_dir, args_two.output_identity = args_one.output_dir, args_one.output_identity
workers = []
try:
    for args in (args_one, args_two):
        workers.append(subprocess.Popen(
            [sys.executable, sys.argv[1], "publish-media", "--source", args.source,
             "--source-identity", args.source_identity, "--output-dir", args.output_dir,
             "--output-identity", args.output_identity],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ))
    for worker in workers:
        worker.communicate(timeout=30)
    assert sorted(worker.returncode for worker in workers) == [0, 1]
finally:
    for worker in workers:
        if worker.poll() is None:
            worker.kill()
        worker.wait()
assert (output / source_one.name).read_bytes() in (source_one.read_bytes(), source_two.read_bytes())
assert len(list(output.iterdir())) == 1 and source_one.exists() and source_two.exists()

real_fchmod = os.fchmod


def local_media_case(case):
    source, output, args = prepare("local-read-" + case)
    args.state = str(source.parent.parent / "state.json")
    state = dict(final=str(source.parent), output=str(source.parent),
                 identity=list(map(int, identity(source.parent).split(":"))),
                 final_name=source.name, family=source.stem.casefold(), owned={})
    if case == "changed":
        source.rename(output / "original")
        source.write_bytes(b"other media")
        source.chmod(0o600)
    elif case == "owned":
        info = source.stat()
        state["owned"][source.name] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    elif case == "alias":
        os.link(source, source.parent / "other.name")
    elif case in {"partial", "component"}:
        target = source.with_suffix(".mp4.part" if case == "partial" else ".f123.mp4")
        source.rename(target)
        source = target
        args.source = str(source)
    Path(args.state).write_text(json.dumps(state), encoding="utf-8")
    with no_read_grant(), redirect_stderr(io.StringIO()) as stderr:
        try:
            status = module.share_media(args)
        except module.PlanError as exc:
            assert str(exc) == {
                "changed": "local media changed during validation",
                "owned": "refusing to share an existing resource",
                "partial": "completed media is outside the reserved destination",
                "component": "completed media is outside the reserved destination",
            }[case], (case, exc)
        else:
            assert case == "alias" and status == 0 and "[MEDIA_READ_ACCESS]" in stderr.getvalue()
    assert stat.S_IMODE(source.stat().st_mode) == 0o600


for reason in ("changed", "owned", "alias", "partial", "component"):
    local_media_case(reason)


def inspect_read_grant(descriptor, mode):
    # No partial alias may become readable, even during the hard-link fallback.
    final = output / source.name
    assert not any(path.name.endswith(".partial") for path in output.iterdir())
    assert os.path.samestat(os.fstat(descriptor), final.lstat())
    assert final.read_bytes() == source.read_bytes()
    assert stat.S_IMODE(final.stat().st_mode) == 0o600 and mode == 0o644


def grant_read_access(descriptor, mode):
    inspect_read_grant(descriptor, mode)
    real_fchmod(descriptor, mode)


for case in ("without-hard-links", "without-rename-noreplace"):
    source, output, args = prepare(case)
    with ExitStack() as stack:
        if case == "without-hard-links":
            stack.enter_context(patch.object(module.os, "link", fail_with(errno.EOPNOTSUPP)))
            atomic = stack.enter_context(patch.object(
                module, "rename_without_overwrite", wraps=module.rename_without_overwrite))
        else:
            stack.enter_context(patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)))
            atomic = stack.enter_context(patch.object(module.os, "link", wraps=os.link))
        grant = stack.enter_context(patch.object(os, "fchmod", side_effect=grant_read_access))
        assert module.publish_media(args) == 0
    atomic.assert_called_once()
    grant.assert_called_once()
    assert source.read_bytes() == (output / source.name).read_bytes()
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert stat.S_IMODE((output / source.name).stat().st_mode) == 0o644
    assert len(list(output.iterdir())) == 1

source, output, args = prepare("no-atomic-primitive")
with patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)), \
        patch.object(module.os, "link", fail_with(errno.EOPNOTSUPP)):
    failure(args, module.PlanError)
assert source.exists() and not list(output.iterdir())

for operation, number in (("read", errno.EIO), ("write", errno.ENOSPC), ("fsync", errno.EIO)):
    source, output, args = prepare(f"copy-failure-{operation}")
    injected_error = OSError(number, "injected copy failure")
    with patch.object(module.os, operation, side_effect=injected_error) as injected, no_read_grant():
        error = failure(args, OSError)
    injected.assert_called_once()
    assert error.errno == number and error.__cause__ is injected_error, "copy fault identity or errno changed"
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert source.exists() and not list(output.iterdir())

# The published name reaches storage before the caller removes the local copy.
for number in (None, errno.EINVAL, errno.ENOTSUP, errno.EIO, errno.EDQUOT):
    source, output, args = prepare(f"directory-sync-{number}")
    synced = []

    def sync_publication(descriptor):
        info = os.fstat(descriptor)
        synced.append(stat.S_ISDIR(info.st_mode))
        if synced[-1]:
            assert os.path.samestat(info, output.stat()) and (output / source.name).is_file()
            if number is not None:
                raise OSError(number, "injected directory sync failure")

    with patch.object(module.os, "fsync", side_effect=sync_publication):
        if number in {None, errno.EINVAL, errno.ENOTSUP}:
            assert module.publish_media(args) == 0
        else:
            error = failure(args, OSError)
            assert error.errno == number
            assert error.publication_diagnostic == ("directory-sync", "copy-checked", True, True)
    assert synced == [False, True], synced
    assert source.exists() and (output / source.name).read_bytes() == source.read_bytes()

source, output, args = prepare("copy-create-permission-denied")
unrelated = output / "preexisting user media.mp4"
unrelated.write_bytes(b"preexisting user data")
real_open = module.os.open
denied_creation = False


def deny_exclusive_copy(path, flags, *positional, **keywords):
    global denied_creation
    if str(path).startswith(".yt-dlp-publish.") and flags & os.O_EXCL:
        denied_creation = True
        raise PermissionError(errno.EACCES, "injected destination permission denial")
    return real_open(path, flags, *positional, **keywords)


with patch.object(module.os, "open", deny_exclusive_copy):
    failure(args, PermissionError)
assert denied_creation and source.exists() and not (output / source.name).exists()
assert list(output.iterdir()) == [unrelated] and unrelated.read_bytes() == b"preexisting user data"

source, output, args = prepare("late-collision")
original_rename = module.rename_without_overwrite


def collide(*positional, **keywords):
    (output / source.name).write_bytes(b"foreign existing media")
    original_rename(*positional, **keywords)


with patch.object(module, "rename_without_overwrite", collide), no_read_grant():
    failure(args, module.DestinationExistsError)
assert (output / source.name).read_bytes() == b"foreign existing media"
assert stat.S_IMODE((output / source.name).stat().st_mode) == 0o600
assert len(list(output.iterdir())) == 1 and source.exists()

for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    source, output, args = prepare(f"copy-signal-{number}")
    signaled = False

    def interrupt_copy(descriptor, data):
        global signaled
        result = real_write(descriptor, data)
        if not signaled:
            signaled = True
            os.kill(os.getpid(), number)
        return result

    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
    with patch.object(module.os, "write", interrupt_copy), no_read_grant():
        interruption = failure(args, module.PublicationInterrupted)
    assert signaled, "copy write did not send its signal"
    assert interruption.signal_number == number, "publication reported a different signal"
    assert all(signal.getsignal(sig) == handler for sig, handler in handlers.items())
    assert source.exists() and not list(output.iterdir())

# A simulated EIO after the server applied rename remains an uncertain error.
# It never triggers deletion of a possibly published file or of the valid source.
source, output, args = prepare("ambiguous-rename")


def ambiguous_rename(*positional, **keywords):
    original_rename(*positional, **keywords)
    raise OSError(errno.EIO, "simulated missing server acknowledgement")


with patch.object(module, "rename_without_overwrite", ambiguous_rename):
    failure(args, OSError)
assert source.read_bytes() == (output / source.name).read_bytes()

# Exercise the public helper boundary so failure status, empty result output
# and sanitized diagnostics are independent of its internal exception classes.
def publish_result(arguments):
    stderr = io.StringIO()
    argv = [sys.argv[1], "publish-media", "--source", arguments.source,
            "--source-identity", arguments.source_identity,
            "--output-dir", arguments.output_dir,
            "--output-identity", arguments.output_identity]
    # Keep a real receipt outside both media directories. A TemporaryFile
    # fallback could hit the injected os.unlink before publication.
    receipt = Path(arguments.source).parent.parent / "publication-receipt"
    with receipt.open("x+b") as stdout, patch.object(sys, "argv", argv), \
            redirect_stdout(stdout), redirect_stderr(stderr):
        status = module.main()
        stdout.seek(0)
        return status, os.fsdecode(stdout.read()), stderr.getvalue()


def check_fifo_substitution(command):
    source, output, arguments = prepare("fifo-" + command)
    if command == "check-space":
        source.write_bytes(b'{"requested_downloads":[{"filesize":3}]}')
    source.chmod(0o600)
    original = source.with_name("original")
    opened = []

    def replace_before_open(name, flags, *values, **options):
        if name != source.name:
            return real_open(name, flags, *values, **options)
        assert not opened and os.path.samestat(os.fstat(options["dir_fd"]), source.parent.stat())
        source.rename(original)
        os.mkfifo(source, 0o600)
        # Fail before a regressed reader could wait indefinitely for a writer.
        if not flags & os.O_NONBLOCK:
            raise AssertionError(f"{command} would block opening the substituted FIFO")
        descriptor = real_open(name, flags, *values, **options)
        opened.append(descriptor)
        return descriptor

    with patch.object(module.os, "open", replace_before_open):
        if command == "publish-media":
            status, stdout, stderr = publish_result(arguments)
            reason = "[PUB_REFUSED] publication source must be nonempty media owned by the current user"
        else:
            out, err = io.StringIO(), io.StringIO()
            argv = [sys.argv[1], command, "--plan", str(source), "--output-dir", str(output)]
            with patch.object(sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
                status = module.main()
            stdout, stderr = out.getvalue(), err.getvalue()
            reason = "[PLAN_INVALID] yt-dlp plan changed or is not private"
    assert len(opened) == 1 and status == 65 and not stdout and reason in stderr
    assert source.name not in stderr and source.is_fifo() and not list(output.iterdir())
    assert identity(original) == arguments.source_identity
    try:
        os.fstat(opened[0])
    except OSError as error:
        assert error.errno == errno.EBADF
    else:
        raise AssertionError(f"{command} leaked the FIFO descriptor")


for operation in ("check-space", "publish-media"):
    check_fifo_substitution(operation)


def guarded_case(name):
    source, output, arguments = prepare(name)
    unrelated = output / "existing user file"
    unrelated.write_bytes(b"never replace or remove this user file")
    snapshots = [(path, path.read_bytes(), path.stat()) for path in (source, unrelated)]
    return source, output, arguments, snapshots


def check_publication_cleanup(fault, temporary_close, source_close, *, link=False):
    source, output, args, snapshots = guarded_case(f"cleanup-{fault}-{temporary_close}-{source_close}-{link}")
    first = OSError(errno.ENOSPC if fault == "write" else errno.ESTALE, "controlled I/O failure")
    close_errors = {"temporary": OSError(errno.EIO, "controlled temporary close"),
                    "source": OSError(errno.EBADF, "controlled source close")}
    opened, identities, closes, reached = {}, {}, [], []
    real_open, real_close, real_write = os.open, os.close, os.write

    def record_open(path, flags, *values, **options):
        descriptor = real_open(path, flags, *values, **options)
        if path == source.name or str(path).startswith(".yt-dlp-publish."):
            role = "source" if path == source.name else "temporary"
            assert role not in opened
            opened[role] = descriptor
            identities[role] = os.fstat(descriptor)
        return descriptor

    def close(descriptor):
        for role, current in opened.items():
            if current == descriptor:
                assert role not in closes, "publication retried an uncertain close"
                closes.append(role)
                if role == "temporary" and temporary_close == "still-open":
                    raise close_errors[role]
                real_close(descriptor)
                if (role == "temporary" and temporary_close) or (role == "source" and source_close):
                    raise close_errors[role]
                return
        real_close(descriptor)

    def write(descriptor, value):
        if fault == "write" and descriptor == opened["temporary"]:
            reached.append("write")
            raise first
        return real_write(descriptor, value)

    def ambiguous(old, new, *, source_fd, destination_fd):
        reached.append("rename")
        if fault == "committed":
            os.rename(old, new, src_dir_fd=source_fd, dst_dir_fd=destination_fd)
        raise first

    expected = first if fault else close_errors["temporary" if temporary_close else "source"]
    expected_stage = "copy-write" if fault == "write" else "rename"
    if not fault:
        expected_stage = "close-temporary" if temporary_close else "close-source"
    expected_notes = []
    if fault and temporary_close:
        expected_notes.append(f"Media publication close-temporary also failed (errno {errno.EIO}).")
    if source_close and expected is not close_errors["source"]:
        expected_notes.append(f"Media publication close-source also failed (errno {errno.EBADF}).")
    try:
        with ExitStack() as mocks:
            for operation, double in (("open", record_open), ("close", close), ("write", write)):
                mocks.enter_context(patch.object(os, operation, double))
            if link:
                mocks.enter_context(patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)))
            elif fault in ("ambiguous", "committed"):
                mocks.enter_context(patch.object(module, "rename_without_overwrite", ambiguous))
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                try:
                    module.publish_media(args)
                except OSError as error:
                    assert error.__cause__ is expected and error.errno == expected.errno
                    assert error.publication_diagnostic[0] == expected_stage
                    assert getattr(expected, "__notes__", []) == expected_notes
                else:
                    raise AssertionError("publication ignored controlled I/O failure")
        assert stdout.getvalue() == "" and "controlled" not in stderr.getvalue()
        assert closes == ["temporary", "source"]
        assert reached == ([] if not fault else ["write" if fault == "write" else "rename"])
        for path, original, metadata in snapshots:
            assert path.read_bytes() == original and os.path.samestat(metadata, path.stat())
        final = output / source.name
        assert final.exists() == (fault in ("", "committed"))
        if final.exists():
            assert final.read_bytes() == source.read_bytes()
        temporary = list(output.glob(".yt-dlp-publish.*.partial"))
        assert len(temporary) == int(link or fault == "ambiguous" or fault == "write" and bool(temporary_close))
        assert stderr.getvalue().count("[TEMPORARY_PRESERVED]") == len(temporary)
        if link:
            assert temporary[0].samefile(final)
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in temporary)
        if temporary_close == "still-open":
            assert os.path.samestat(os.fstat(opened["temporary"]), temporary[0].stat())
    finally:
        if temporary_close == "still-open" and "temporary" in closes:
            descriptor = opened["temporary"]
            try:
                observed = os.fstat(descriptor)
            except OSError as error:
                assert error.errno == errno.EBADF
            else:
                if os.path.samestat(observed, identities["temporary"]):
                    real_close(descriptor)


for primary_fault, temporary_fault, source_fault in (
    ("write", "", True), ("write", "closed", False), ("write", "still-open", True),
    ("ambiguous", "closed", True), ("committed", "closed", True),
    ("", "closed", True), ("", "", True),
):
    check_publication_cleanup(primary_fault, temporary_fault, source_fault)
check_publication_cleanup("", "closed", False, link=True)


def unchanged(snapshots):
    for path, contents, before in snapshots:
        after = path.stat()
        assert path.read_bytes() == contents
        assert after.st_mode == before.st_mode
        assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) == (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)


real_link, real_stat, real_fsync = module.os.link, module.os.stat, module.os.fsync
for delta in (-1, 1):
    source, output, args, snapshots = guarded_case(f"copy-length-{delta}")

    def resize_copy(descriptor):
        temporary, = output.glob(".yt-dlp-publish.*.partial")
        assert os.path.samestat(os.fstat(descriptor), temporary.stat())
        assert temporary.read_bytes() == snapshots[0][1]
        os.ftruncate(descriptor, len(snapshots[0][1]) + delta)
        real_fsync(descriptor)

    with patch.object(os, "fsync", side_effect=resize_copy) as sync, no_read_grant():
        status, stdout, stderr = publish_result(args)
    sync.assert_called_once()
    assert status == 65 and not stdout and "stage=copy-validation" in stderr
    assert "[PUB_REFUSED] destination copy size differs from the local media" in stderr
    assert "local media changed" not in stderr and "No new final name" in stderr
    unchanged(snapshots)
    assert list(output.iterdir()) == [snapshots[1][0]]

for stage in ("sync", "rename-refused", "rename", "link", "confirmation"):
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        source, output, args, snapshots = guarded_case(f"late-signal-{stage}-{number}")
        delivered = False

        def interrupted_operation(*positional, **keywords):
            global delivered
            if stage == "rename-refused":
                delivered = True
                os.kill(os.getpid(), number)
                raise OSError(errno.EOPNOTSUPP, "unsupported atomic rename")
            operation = {"sync": real_fsync, "rename": original_rename,
                         "link": real_link, "confirmation": real_stat}[stage]
            result = operation(*positional, **keywords)
            if not delivered and (stage != "confirmation" or (
                    str(positional[0]) == source.name and (output / source.name).exists())):
                delivered = True
                os.kill(os.getpid(), number)
            return result

        with ExitStack() as stack:
            if stage == "link":
                stack.enter_context(patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)))
            if stage == "rename-refused":
                fallback = stack.enter_context(patch.object(module.os, "link", wraps=real_link))
            owner, operation = ((module, "rename_without_overwrite") if stage in ("rename", "rename-refused") else
                                (module.os, {"sync": "fsync", "link": "link", "confirmation": "stat"}[stage]))
            stack.enter_context(patch.object(owner, operation, interrupted_operation))
            status, stdout, stderr = publish_result(args)
        if stage == "rename-refused":
            fallback.assert_not_called()
        assert delivered and status == 128 + number and stdout == "", (
            "late publication signal was reported as success", stage, number, status, stdout, stderr)
        assert "Interrupted: [PUB_INTERRUPTED]" in stderr and "Error:" not in stderr
        assert "The local source passed the copy checks" in stderr
        before_publication = stage in ("sync", "rename-refused")
        assert ("A destination result may already exist" in stderr) == (not before_publication)
        unchanged(snapshots)
        if before_publication:
            assert "No new final name was published by this attempt." in stderr
            assert list(output.iterdir()) == [snapshots[1][0]]
        else:
            assert (output / source.name).read_bytes() == snapshots[0][1]

secret = "https://publication.invalid/media?token=PRIVATE_IO_TOKEN"
for failed_report in (False, True):
    source, output, args, snapshots = guarded_case(f"link-cleanup-{failed_report}")
    final = output / source.name

    def deny_removal(name, *, dir_fd):
        assert name.endswith(".partial") and os.path.samestat(os.fstat(dir_fd), output.stat())
        assert os.path.samestat((output / name).stat(), final.stat())
        raise OSError(errno.EACCES, secret)

    with ExitStack() as stack:
        stack.enter_context(no_read_grant())
        stack.enter_context(patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)))
        remove = stack.enter_context(patch.object(os, "unlink", side_effect=deny_removal))
        report = stack.enter_context(patch.object(module, "report_error", wraps=module.report_error))
        if failed_report:
            diagnostic = stack.enter_context(patch.object(
                module, "render_diagnostic", side_effect=OSError(errno.ENOSPC, secret)))
        status, stdout, stderr = publish_result(args)
    remove.assert_called_once()
    report.assert_called_once()
    failure_report = report.call_args.args[0]
    assert status == 70 and not stdout and failure_report.errno == errno.EACCES
    assert failure_report.publication_diagnostic == ("temporary-cleanup", "copy-checked", True, True)
    if failed_report:
        assert [item.args[0] for item in diagnostic.call_args_list] == ["TEMPORARY_PRESERVED", "PUB_UNCERTAIN"]
        assert failure_report.__cause__.__notes__ == [
            f"Temporary preservation warning also failed (errno {errno.ENOSPC})."]
        assert not stderr and failure_report.__notes__ == [
            f"Reporting this failure also failed (errno {errno.ENOSPC})."]
    else:
        assert stderr.count("[TEMPORARY_PRESERVED]") == 1
        assert "[PUB_UNCERTAIN]" in stderr and "stage=temporary-cleanup" in stderr
        assert "code=EACCES" in stderr and secret not in stderr and source.name not in stderr
    unchanged(snapshots)
    temporary, = output.glob(".yt-dlp-publish.*.partial")
    assert os.path.samestat(temporary.stat(), final.stat()) and final.read_bytes() == snapshots[0][1]
    assert stat.S_IMODE(final.stat().st_mode) == 0o600

for behavior in ("refused", "ignored"):
    source, output, args, snapshots = guarded_case("read-access-" + behavior)
    final = output / source.name

    def unsupported_mode(descriptor, mode):
        inspect_read_grant(descriptor, mode)
        if behavior == "refused":
            raise PermissionError(errno.EACCES, secret, "PRIVATE_FILENAME_TOKEN")

    with patch.object(os, "fchmod", side_effect=unsupported_mode) as grant:
        status, stdout, warning = publish_result(args)
    grant.assert_called_once()
    assert status == 0 and os.fsencode(stdout) == os.fsencode(final) + b"\n"
    assert warning.count("Warning: [MEDIA_READ_ACCESS]") == 1 and "Error:" not in warning, warning
    for private in (secret, "PRIVATE_FILENAME_TOKEN", source.name, str(output), str(root)):
        assert private not in warning
    unchanged(snapshots)
    assert set(output.iterdir()) == {snapshots[1][0], final}
    assert final.read_bytes() == snapshots[0][1] and stat.S_IMODE(final.stat().st_mode) == 0o600

for stage in ("copy-read", "copy-write", "sync", "rename", "link", "confirmation"):
    for number in (errno.EIO, errno.ESTALE, errno.ENOTCONN, errno.EACCES, errno.ENOSPC, errno.EOPNOTSUPP):
        source, output, args, snapshots = guarded_case(f"errno-{stage}-{number}")
        injected = False

        def io_failure(*positional, **keywords):
            global injected
            if stage == "confirmation":
                result = real_stat(*positional, **keywords)
                if str(positional[0]) != source.name or not (output / source.name).exists():
                    return result
            injected = True
            raise OSError(number, secret, "PRIVATE_FILENAME_TOKEN")

        with ExitStack() as stack:
            stack.enter_context(no_read_grant())
            if stage == "link":
                stack.enter_context(patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)))
            if stage == "rename" and number == errno.EOPNOTSUPP:
                stack.enter_context(patch.object(module.os, "link", fail_with(errno.EOPNOTSUPP)))
            owner, operation = ((module, "rename_without_overwrite") if stage == "rename" else
                                (module.os, {"copy-read": "read", "copy-write": "write",
                                             "sync": "fsync", "link": "link", "confirmation": "stat"}[stage]))
            stack.enter_context(patch.object(owner, operation, io_failure))
            status, stdout, stderr = publish_result(args)
        expected_status = 65 if number == errno.EOPNOTSUPP and stage in {"rename", "link"} else 70
        assert injected and status == expected_status and stdout == "", (stage, number, status, stderr)
        assert secret not in stderr and "PRIVATE_FILENAME_TOKEN" not in stderr, (stage, stderr)
        expected_stage = "link" if stage == "rename" and number == errno.EOPNOTSUPP else stage
        assert f"stage={expected_stage}" in stderr and f"errno={number}" in stderr, (stage, number, stderr)
        expected_id = ("PUB_UNSUPPORTED" if expected_status == 65 else
                       "PUB_UNCERTAIN" if stage in {"rename", "link", "confirmation"} else "PUB_IO")
        assert f"[{expected_id}]" in stderr and f"code={errno.errorcode[number]}" in stderr
        assert "Cause: " in stderr and "Action: " in stderr and "Recovery: " in stderr
        assert ("A destination result may already exist" in stderr) == (expected_id == "PUB_UNCERTAIN")
        if expected_id == "PUB_UNCERTAIN":
            assert "Action: Inspect the destination and local recovery files" in stderr
        retained = stage in {"rename", "link"} and expected_status == 70
        assert stderr.count("[TEMPORARY_PRESERVED]") == int(retained), (stage, number, stderr)
        partials = list(output.glob(".yt-dlp-publish.*.partial"))
        assert len(partials) == int(retained)
        if retained:
            assert ".yt-dlp-publish.*.partial" in stderr and partials[0].name not in stderr
            assert partials[0].read_bytes() == snapshots[0][1]
        unchanged(snapshots)
        if stage == "confirmation":
            assert (output / source.name).read_bytes() == snapshots[0][1]
        else:
            assert not (output / source.name).exists()
        if stage in {"copy-read", "copy-write", "sync"} or (
                number == errno.EOPNOTSUPP and stage in {"rename", "link"}):
            assert list(output.iterdir()) == [snapshots[1][0]]

real_close = module.os.close
for stage in ("temporary-create", "close-temporary", "close-source"):
    for number in (errno.EIO, errno.ESTALE, errno.ENOTCONN, errno.EACCES, errno.ENOSPC, errno.EOPNOTSUPP):
        source, output, args, snapshots = guarded_case(f"descriptor-error-{stage}-{number}")
        selected_fd = None
        injected = False

        def select_descriptor(path, flags, *positional, **keywords):
            global selected_fd, injected
            temporary = str(path).startswith(".yt-dlp-publish.") and flags & os.O_EXCL
            if stage == "temporary-create" and temporary:
                injected = True
                raise OSError(number, secret)
            descriptor = real_open(path, flags, *positional, **keywords)
            if (stage == "close-temporary" and temporary) or (
                    stage == "close-source" and str(path) == source.name and not flags & os.O_CREAT):
                selected_fd = descriptor
            return descriptor

        def failed_close(descriptor):
            global injected
            real_close(descriptor)
            if descriptor == selected_fd and not injected:
                injected = True
                raise OSError(number, secret, "PRIVATE_FILENAME_TOKEN")

        with patch.object(module.os, "open", select_descriptor), patch.object(module.os, "close", failed_close):
            status, stdout, stderr = publish_result(args)
        assert injected and status == 70 and not stdout, (stage, number, status, stderr)
        assert f"stage={stage}" in stderr and f"errno={number}" in stderr, (stage, number, stderr)
        assert secret not in stderr and "PRIVATE_FILENAME_TOKEN" not in stderr
        assert ("[PUB_UNCERTAIN]" in stderr) == (stage != "temporary-create")
        assert ("A destination result may already exist" in stderr) == (stage != "temporary-create")
        unchanged(snapshots)
        assert (output / source.name).exists() == (stage != "temporary-create")

# Both directory descriptors close after the last sync. Neither error
# should be reported as a failure to synchronize the published name.
for folder in ("destination", "source"):
    source, output, args, snapshots = guarded_case(f"directory-close-{folder}")
    target = (output if folder == "destination" else source.parent).stat()
    failed = []

    def fail_directory_close(descriptor):
        selected = synced.called and os.path.samestat(os.fstat(descriptor), target)
        real_close(descriptor)
        if selected:
            failed.append(descriptor)
            raise OSError(errno.EIO, secret)

    with patch.object(module, "sync_directory", wraps=module.sync_directory) as synced, \
            patch.object(module.os, "close", fail_directory_close):
        status, stdout, stderr = publish_result(args)
    synced.assert_called_once()
    assert len(failed) == 1 and status == 70 and not stdout
    assert "[PUB_UNCERTAIN]" in stderr and "stage=directory-close" in stderr
    assert "closing the publication directories" in stderr and f"errno={errno.EIO}," in stderr
    assert "[TEMPORARY_PRESERVED]" not in stderr and secret not in stderr
    unchanged(snapshots)
    assert (output / source.name).read_bytes() == snapshots[0][1]
    assert not list(output.glob(".yt-dlp-publish.*.partial"))

# The fallback still lets the kernel arbitrate a name created after preflight.
source, output, args, snapshots = guarded_case("link-late-collision")


def link_collision(*positional, **keywords):
    foreign = output / source.name
    foreign.write_bytes(b"concurrent user media")
    snapshots.append((foreign, foreign.read_bytes(), foreign.stat()))
    return real_link(*positional, **keywords)


with patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)), \
        patch.object(module.os, "link", link_collision), no_read_grant():
    status, stdout, stderr = publish_result(args)
assert status == 1 and not stdout, (status, stderr)
assert "[DESTINATION_EXISTS]" in stderr
unchanged(snapshots)
assert len(list(output.iterdir())) == 2

# A lost acknowledgement can follow either atomic primitive. No retry or
# rollback may replace the server result or remove the validated local copy.
for stage in ("rename", "link"):
    for number in (errno.EIO, errno.ESTALE, errno.ENOTCONN):
        source, output, args, snapshots = guarded_case(f"server-applied-{stage}-{number}")

        def server_applied(*positional, **keywords):
            operation = original_rename if stage == "rename" else real_link
            operation(*positional, **keywords)
            raise OSError(number, secret)

        with ExitStack() as stack:
            stack.enter_context(no_read_grant())
            if stage == "link":
                stack.enter_context(patch.object(module, "rename_without_overwrite", fail_with(errno.EOPNOTSUPP)))
            owner, operation = (module, "rename_without_overwrite") if stage == "rename" else (module.os, "link")
            stack.enter_context(patch.object(owner, operation, server_applied))
            status, stdout, stderr = publish_result(args)
        assert status == 70 and not stdout and secret not in stderr
        assert f"stage={stage}" in stderr and f"errno={number}" in stderr
        assert "[PUB_UNCERTAIN]" in stderr and "A destination result may already exist" in stderr
        assert "The local source passed the copy checks" in stderr
        unchanged(snapshots)
        assert (output / source.name).read_bytes() == snapshots[0][1]
        assert len(list(output.iterdir())) == (2 if stage == "rename" else 3)
        assert stderr.count("[TEMPORARY_PRESERVED]") == int(stage == "link")

# A failed check for a leftover name and a failed warning are secondary.
source, output, args, snapshots = guarded_case("unknown-temporary")
probes = []


def unreadable_temporary(name, *values, **options):
    if failed_rename.called and str(name).startswith(".yt-dlp-publish."):
        assert not options["follow_symlinks"]
        assert os.path.samestat(os.fstat(options["dir_fd"]), output.stat())
        probes.append(name)
        raise OSError(errno.ESTALE, secret)
    return real_stat(name, *values, **options)


render = module.render_diagnostic


def unavailable_warning(identifier, *values, **options):
    if identifier == "TEMPORARY_PRESERVED":
        raise OSError(errno.ENOSPC, secret)
    return render(identifier, *values, **options)


with patch.object(module, "rename_without_overwrite", side_effect=fail_with(errno.EACCES)) as failed_rename, \
        patch.object(os, "stat", unreadable_temporary), \
        patch.object(module, "render_diagnostic", side_effect=unavailable_warning) as reports:
    status, stdout, stderr = publish_result(args)
temporary, = output.glob(".yt-dlp-publish.*.partial")
assert probes == [temporary.name] and temporary.read_bytes() == snapshots[0][1]
assert [item.args[0] for item in reports.call_args_list] == ["TEMPORARY_PRESERVED", "PUB_UNCERTAIN"]
assert status == 70 and not stdout and "stage=rename" in stderr and "code=EACCES" in stderr
assert secret not in stderr and temporary.name not in stderr and not (output / source.name).exists()
unchanged(snapshots)

# Even a successful rename does not prove that the name still identifies
# the copied bytes when read permissions are about to be granted.
source, output, args, snapshots = guarded_case("published-name-replaced")
final = output / source.name
displaced = output / "unconfirmed"


def substitute_final(*positional, **keywords):
    original_rename(*positional, **keywords)
    final.rename(displaced)
    final.write_bytes(b"replacement user media")
    snapshots.append((final, final.read_bytes(), final.stat()))


with patch.object(module, "rename_without_overwrite", side_effect=substitute_final) as renamed, no_read_grant():
    status, stdout, stderr = publish_result(args)
renamed.assert_called_once()
assert status == 65 and not stdout and "[PUB_UNCERTAIN]" in stderr and "stage=confirmation" in stderr
assert displaced.read_bytes() == snapshots[0][1] and stat.S_IMODE(displaced.stat().st_mode) == 0o600
assert final.read_bytes() == b"replacement user media"
unchanged(snapshots)

source, output, args, snapshots = guarded_case("replaced-during-grant")
final = output / source.name


def replace_during_grant(descriptor, mode):
    final.rename(output / "original")
    final.write_bytes(b"other media")
    final.chmod(0o600)
    real_fchmod(descriptor, mode)


with patch.object(os, "fchmod", side_effect=replace_during_grant) as replaced:
    status, stdout, stderr = publish_result(args)
replaced.assert_called_once()
assert status == 65 and not stdout and "[PUB_UNCERTAIN]" in stderr and "stage=confirmation" in stderr
assert final.read_bytes() == b"other media" and stat.S_IMODE(final.stat().st_mode) == 0o600
unchanged(snapshots)

# A reconnect may expose a different directory at the same path. The pinned
# original descriptor never authorizes writing into that replacement.
for stage in ("sync", "rename"):
    source, output, args, snapshots = guarded_case(f"directory-replaced-{stage}")
    previous_output = output.with_name("previous directory")

    def replace_directory(*positional, **keywords):
        operation = real_fsync if stage == "sync" else original_rename
        result = operation(*positional, **keywords)
        output.rename(previous_output)
        mkdir(output)
        (output / source.name).write_bytes(b"replacement directory user media")
        return result

    owner, operation = (module.os, "fsync") if stage == "sync" else (module, "rename_without_overwrite")
    with patch.object(owner, operation, replace_directory), no_read_grant():
        status, stdout, stderr = publish_result(args)
    assert status == 65 and not stdout, (stage, status, stderr)
    assert (output / source.name).read_bytes() == b"replacement directory user media"
    assert stat.S_IMODE((output / source.name).stat().st_mode) == 0o600
    assert list(output.iterdir()) == [output / source.name]
    unchanged([snapshots[0], (previous_output / snapshots[1][0].name, *snapshots[1][1:])])
    assert (previous_output / source.name).exists() == (stage == "rename")

# Human diagnostics distinguish unverified sources from recovery data and
# preserve the same boundary statuses without trusting exception payloads.
for stage in ("source-directory", "source-open", "source-validation"):
    source, output, args, snapshots = guarded_case(f"diagnostic-{stage}")
    original_fstat = module.os.fstat

    def source_open_failure(path, flags, *positional, **keywords):
        if str(path) == source.name and not flags & os.O_CREAT:
            raise OSError(errno.EACCES, secret, "PRIVATE_FILENAME_TOKEN")
        return real_open(path, flags, *positional, **keywords)

    def unverified_source(descriptor):
        info = original_fstat(descriptor)
        if (info.st_dev, info.st_ino) == (snapshots[0][2].st_dev, snapshots[0][2].st_ino):
            return SimpleNamespace(st_mode=info.st_mode, st_size=0, st_uid=info.st_uid,
                                   st_dev=info.st_dev, st_ino=info.st_ino)
        return info

    owner, operation, replacement = {
        "source-directory": (module, "require_local_filesystem", fail_with(errno.EIO)),
        "source-open": (module.os, "open", source_open_failure),
        "source-validation": (module.os, "fstat", unverified_source),
    }[stage]
    with patch.object(owner, operation, replacement):
        status, stdout, stderr = publish_result(args)
    assert status == (65 if stage == "source-validation" else 70) and not stdout
    assert f"stage={stage}" in stderr and "source has not been verified" in stderr
    if stage == "source-directory":
        assert "storage operation reported an input/output error" in stderr
    assert "The local source passed the copy checks" not in stderr
    assert "No new final name was published by this attempt." in stderr
    assert secret not in stderr and "PRIVATE_FILENAME_TOKEN" not in stderr
    unchanged(snapshots)
    assert list(output.iterdir()) == [snapshots[1][0]]

for number, action_hint in ((errno.EROFS, "mount is read-only"), (errno.EDQUOT, "storage quota"),
                            (errno.ENOSPC, "available space"), (errno.EACCES, "access permissions"),
                            (errno.EPERM, "access permissions"), (errno.ENOTCONN, "network mount connection"),
                            (errno.ESTALE, "mount and directory identity")):
    source, output, args, snapshots = guarded_case(f"diagnostic-extra-errno-{number}")
    with patch.object(module.os, "write", fail_with(number)):
        status, stdout, stderr = publish_result(args)
    assert status == 70 and not stdout and "[PUB_IO]" in stderr
    assert "copying media to the destination" in stderr
    assert f"errno={number}" in stderr and f"code={errno.errorcode[number]}" in stderr
    assert action_hint in next(line for line in stderr.splitlines() if line.startswith("Action: "))
    unchanged(snapshots)
    assert list(output.iterdir()) == [snapshots[1][0]]

# Signals delivered by descriptor close or handler restoration must reach the
# final checkpoint. This also exercises the after-publication recovery wording.
for boundary in ("temporary-close", "source-close", "handler-restoration"):
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        source, output, args, snapshots = guarded_case(f"diagnostic-signal-{boundary}-{number}")
        initial = {sig: signal.getsignal(sig) for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
        real_signal = signal.signal
        delivered = False

        def close_and_signal(descriptor):
            global delivered
            observed = os.readlink(f"/proc/self/fd/{descriptor}")
            selected = ((boundary == "temporary-close" and observed == str(output / source.name)) or
                        (boundary == "source-close" and observed == str(source)))
            real_close(descriptor)
            if selected and not delivered:
                delivered = True
                os.kill(os.getpid(), number)

        def restore_and_signal(sig, handler):
            global delivered
            if boundary == "handler-restoration" and sig == signal.SIGHUP and handler == initial[sig] and not delivered:
                delivered = True
                os.kill(os.getpid(), number)
            return real_signal(sig, handler)

        with patch.object(module.os, "close", close_and_signal), patch.object(signal, "signal", restore_and_signal):
            status, stdout, stderr = publish_result(args)
        assert delivered and status == 128 + number and not stdout
        assert "Interrupted: [PUB_INTERRUPTED]" in stderr and "Error:" not in stderr
        if boundary == "handler-restoration":
            assert "stage=directory-sync" in stderr
        assert "A destination result may already exist" in stderr
        assert "The local source passed the copy checks" in stderr
        assert all(signal.getsignal(sig) == handler for sig, handler in initial.items())
        unchanged(snapshots)
        assert (output / source.name).read_bytes() == snapshots[0][1]

# Refuse the second handler before opening the source. Restore the first one.
source, output, args, snapshots = guarded_case("registration-fault")
refusal = OSError(errno.EIO, "PRIVATE_REGISTER")
with patch.object(signal, "signal", side_effect=[signal.SIG_DFL, refusal, None]) as change, \
        patch.object(module, "directory_descriptor") as directory:
    status, stdout, stderr = publish_result(args)
    directory.assert_not_called()
assert [item.args[0] for item in change.call_args_list] == [signal.SIGHUP, signal.SIGINT, signal.SIGHUP]
change.assert_called_with(signal.SIGHUP, signal.SIG_DFL)
assert status == 70 and not stdout and "PRIVATE_REGISTER" not in stderr
assert "[PUB_IO]" in stderr and "code=EIO" in stderr and "stage=handler-registration" in stderr
assert "could not change a signal handler" in stderr and "Keep the local source" in stderr
assert "No new final name was published" in stderr
unchanged(snapshots)
assert list(output.iterdir()) == [snapshots[1][0]]

# A failed restoration must not mask a collision or certify a completed copy.
for collision in (True, False):
    source, output, args, snapshots = guarded_case(f"restore-fault-{collision}")
    final = output / source.name
    if collision:
        final.write_bytes(b"existing destination")
        snapshots.append((final, final.read_bytes(), final.stat()))
    initial = {sig: signal.getsignal(sig) for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
    real_signal = signal.signal
    attempts = []

    def fail_first_restore(sig, handler):
        if handler is initial[sig]:
            attempts.append(sig)
            if len(attempts) == 1:
                raise OSError(errno.EIO, "PRIVATE_RESTORE")
        return real_signal(sig, handler)

    with ExitStack() as cleanup, patch.object(signal, "signal", fail_first_restore):
        for sig, handler in initial.items():
            cleanup.callback(real_signal, sig, handler)
        status, stdout, stderr = publish_result(args)
        restored = {sig for sig in initial if signal.getsignal(sig) is initial[sig]}
    if stdout or "PRIVATE_RESTORE" in stderr or status != (1 if collision else 70):
        raise AssertionError(f"wrong publication result after restoration fault: {status}, {stderr}")
    if len(attempts) != 3 or set(attempts) != set(initial) or restored != set(attempts[1:]):
        raise AssertionError(f"incomplete publication handler cleanup: {attempts}, {restored}")
    unchanged(snapshots)
    if collision:
        assert "[DESTINATION_EXISTS]" in stderr and "stage=collision-check" in stderr
    else:
        assert "[PUB_UNCERTAIN]" in stderr and "code=EIO" in stderr and "stage=handler-restoration" in stderr
        assert "could not change a signal handler" in stderr
        assert "Inspect the destination and local recovery files" in stderr
        assert final.read_bytes() == snapshots[0][1]

# Remove or break the diagnostic sink before the real interpreter starts.
# Syntax, validation and requested help retain their own channels and statuses.
verify_stderr = """
import errno, os, sys
sink, report = sys.argv[1], int(sys.argv[2])
if sink == "closed":
    os.close(2)
try:
    if sink == "closed":
        os.fstat(2)
    else:
        os.write(2, b"x")
except OSError as failure:
    if failure.errno != {"closed": errno.EBADF, "full": errno.ENOSPC, "disconnected": errno.EPIPE}[sink]:
        raise
    if os.write(report, bytes([failure.errno])) != 1:
        raise RuntimeError("diagnostic fixture receipt was incomplete")
else:
    raise RuntimeError("diagnostic fixture did not establish the requested sink failure")
os.close(report)
os.execv(sys.argv[3], sys.argv[3:])
"""
absent_plan = root / "missing-diagnostic-fixture"
assert not absent_plan.exists()
# Embedders may redirect stderr to a writable file-like object without fileno or closed.
captured = io.StringIO()
with (patch.object(sys, "argv", [sys.argv[1], "classify", "--plan", str(absent_plan)]),
      redirect_stderr(SimpleNamespace(write=captured.write, flush=captured.flush)),
      redirect_stdout(io.StringIO()) as captured_stdout):
    assert module.main() == 65
assert captured_stdout.getvalue() == "" and "[PLAN_INVALID] yt-dlp plan does not exist" in captured.getvalue()

plan_helper = Path(sys.argv[1])
cases = [
    (plan_helper, ["classify", "--plan", str(absent_plan)], 65, b"[PLAN_INVALID] yt-dlp plan does not exist"),
    (plan_helper, ["classify"], 2, b"--plan"),
    (plan_helper, ["--help"], 0, b"private-root"),
    (plan_helper, ["classify", "--help"], 0, b"--plan"),
]
missing = str(absent_plan)
for name, subcommand, inputs, required, diagnostic in (
    ("private-art-tracks.py", "options", ["--options", missing], b"--options", b"[TRACK_SELECTION]"),
    ("private-art-media.py", "remux-arguments", ["--expected", missing, "--plan", missing],
     b"--expected", b"[MEDIA_VALIDATION]"),
    ("private-art-subtitle.py", "build", ["--expected", missing, "--plan", missing,
     "--directory", str(root), "--output", str(root / "absent-reference")], b"--expected", b"[SUBTITLE_VALIDATION]"),
):
    helper = plan_helper.with_name(name)
    cases.extend(((helper, [subcommand, *inputs], 65, diagnostic), (helper, [subcommand], 2, required),
                  (helper, ["--help"], 0, subcommand.encode("ascii")),
                  (helper, [subcommand, "--help"], 0, required)))

for helper, options, expected, marker in cases:
    cli = [sys.executable, "-IB", str(helper), *options]
    normal = subprocess.run(cli, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=False)
    assert normal.returncode == expected
    if expected:
        assert not normal.stdout and marker in normal.stderr
    else:
        assert marker in normal.stdout and not normal.stderr
    for sink in ("closed", "full", "disconnected"):
        with ExitStack() as resources:
            receipt = resources.enter_context(tempfile.TemporaryFile())
            if sink == "closed":
                target = subprocess.PIPE
            elif sink == "full":
                target = resources.enter_context(open("/dev/full", "wb", buffering=0))
            else:
                reader, target = os.pipe()
                os.close(reader)
                resources.callback(os.close, target)
            command = [sys.executable, "-IB", "-c", verify_stderr, sink, str(receipt.fileno()), *cli]
            child = subprocess.run(command, stdout=subprocess.PIPE, stderr=target, pass_fds=(receipt.fileno(),),
                                   timeout=10, check=False)
            receipt.seek(0)
            expected_errno = {"closed": errno.EBADF, "full": errno.ENOSPC, "disconnected": errno.EPIPE}[sink]
            assert receipt.read() == bytes([expected_errno]), (options, sink, "stderr fault was not established")
            if sink == "closed":
                assert child.stderr == b"", (options, sink, child.stderr)
        assert (child.returncode, child.stdout) == (expected, normal.stdout), (options, sink, child.returncode, child.stdout)

# Only a bounded integer errno is diagnostic data. Unknown errno and arbitrary
# exception class names, strerror, filename and filename2 must never be echoed.
private_marker = "PRIVATE_DIAGNOSTIC_TOKEN"
private_error = type(private_marker, (OSError,), {})
for raw_errno in (None, True, False, 0, -1, 4096, private_marker, 4095, errno.EIO):
    injected = private_error(raw_errno, secret + private_marker, private_marker, None, private_marker)
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(module, "select_private_root", side_effect=injected), \
            patch.object(sys, "argv", [sys.argv[1], "private-root"]), redirect_stdout(stdout), redirect_stderr(stderr):
        status = module.main()
    diagnostic = stderr.getvalue()
    expected = raw_errno if type(raw_errno) is int and 1 <= raw_errno <= 4095 else "none"
    assert status == 70 and not stdout.getvalue() and "[IO_ERROR]" in diagnostic
    assert f"errno={expected}" in diagnostic
    assert private_marker not in diagnostic and secret not in diagnostic
    if expected in {"none", 4095}:
        assert "code=UNKNOWN" in diagnostic and "cause of the operating-system failure is unknown" in diagnostic

# Exercise the real header validator and CLI boundary without downloading.
for value in (123, "unsafe\nvalue"):
    metadata = {"requested_downloads": [{"protocol": "http", "url": "http://example.invalid/media",
                                        "http_headers": {private_marker: value}}]}
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(module, "read_json", return_value=metadata), \
            patch.object(sys, "argv", [sys.argv[1], "classify", "--plan", "unused"]), \
            redirect_stdout(stdout), redirect_stderr(stderr):
        status = module.main()
    assert status == 65 and not stdout.getvalue()
    assert "HTTP header value" in stderr.getvalue() and private_marker not in stderr.getvalue()

source, output, args = prepare("replaced-source")
source.rename(source.with_name("original retained inode"))
source.write_bytes(b"foreign replacement")
failure(args, module.PlanError)
assert source.read_bytes() == b"foreign replacement" and not list(output.iterdir())

source, output, args = prepare("destination-symlink")
other = mkdir(output.parent / "other")
output.rename(output.parent / "renamed destination")
output.symlink_to(other, target_is_directory=True)
failure(args, OSError)
assert not list(other.iterdir()) and source.exists()

# Same-filesystem component publication and rollback remain available when
# hard links are absent. Both operations use actual Linux RENAME_NOREPLACE.
source, output, args = prepare("component-no-hard-links")
destination = source.with_name("component-final")
moved = []
with patch.object(module.os, "link", fail_with(errno.EOPNOTSUPP)):
    module.publish_without_overwrite(source, destination, moved)
    assert destination.exists() and not source.exists()
    assert module.rollback_publication(moved) == []
assert source.exists() and not destination.exists()

# Cleanup authenticates the caller's root, retained files, and both tree passes.
workspace = mkdir(root / "cleanup")
media = workspace / "keep.mp4"
media.write_bytes(b"valid retained media")
(workspace / "resume.ytdl").write_text('{"downloader": {}}')
nested = mkdir(workspace / "temporary-cookies")
(nested / "copy.sqlite").write_bytes(b"fictitious browser copy")
cleanup_args = argparse.Namespace(path=str(workspace), identity=identity(workspace),
                                  keep=[str(media)], keep_identity=[identity(media)])
assert module.cleanup_workspace(cleanup_args) == 0
assert list(workspace.iterdir()) == [media]
(workspace / "foreign-link").symlink_to(root / "outside")
try:
    module.cleanup_workspace(cleanup_args)
except module.PlanError:
    pass
else:
    raise AssertionError("cleanup accepted a symbolic link")
assert (workspace / "foreign-link").is_symlink() and media.exists()
(workspace / "foreign-link").unlink()
changed = workspace / "changed"
changed.write_bytes(b"owned temporary")
real_listdir = module.os.listdir
for turn in (1, 2):
    moved = workspace / 'relocated.mp4'
    visits = []

    def move_retained(descriptor):
        visits.append(descriptor)
        if len(visits) == turn:
            media.rename(moved)
        return real_listdir(descriptor)

    with patch.object(module.os, "listdir", move_retained):
        try:
            module.cleanup_workspace(cleanup_args)
        except module.PlanError as exc:
            assert "retained media identity changed" in str(exc)
        else:
            raise AssertionError("a renamed retained file was treated as scratch")
    assert len(visits) == turn and moved.read_bytes() == b"valid retained media"
    assert changed.read_bytes() == b"owned temporary"
    moved.rename(media)

calls = 0


def substitute_between_passes(descriptor):
    global calls
    calls += 1
    if calls == 2:
        changed.rename(root / "original temp inode")
        changed.write_bytes(b"foreign replacement")
    return real_listdir(descriptor)


with patch.object(module.os, "listdir", substitute_between_passes):
    try:
        module.cleanup_workspace(cleanup_args)
    except module.PlanError:
        pass
    else:
        raise AssertionError("cleanup removed a file replaced between inspection passes")
assert changed.read_bytes() == b"foreign replacement" and media.exists()
print("Private-root, copy-publication and cleanup boundaries passed.")
PY_NETWORK_BOUNDARIES
}

test_workspace_mount_boundaries() {
    printf '%s\n' 'Private aria2 plan scenario: descriptor-bound cleanup mount boundaries'
    new_case 'cleanup-mount-boundaries'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_CLEANUP_MOUNTS'
import argparse
import builtins
import errno
import importlib.util
import io
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("private_cleanup_mounts", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = Path(sys.argv[2])
real_open = builtins.open
real_listdir = os.listdir
real_unlink = os.unlink


def inode(path):
    metadata = path.stat()
    return metadata.st_dev, metadata.st_ino


def descriptor_inode(descriptor):
    metadata = os.fstat(descriptor)
    return metadata.st_dev, metadata.st_ino


invalid_records = {
    "short-id": "mnt_id:\t17",
    "short-tail": "mnt_id:\t17\nino:\t1",
    "cr-id": "mnt_id:\t17\r",
    "crlf-id": "mnt_id:\t17\r\n",
    "crlf-tail": "mnt_id:\t17\nino:\t1\r\n",
    "underscore-id": "mnt_id:\t1_7\n",
    "signed-id": "mnt_id:\t+17\n",
}
for scenario in ("ordinary", "zero-id", "child-bind", "root-bind", "missing-id",
                 "malformed-id", "duplicate-id", "unreadable-id", "changed-id", *invalid_records):
    workspace = root / scenario
    workspace.mkdir(mode=0o700)
    nested = workspace / "nested"
    nested.mkdir(mode=0o700)
    protected = nested / "must-not-delete.bin"
    protected.write_bytes(b"private fixture payload behind a simulated mount")
    root_identity = inode(workspace)
    nested_identity = inode(nested)
    assert root_identity[0] == nested_identity[0] == inode(root)[0]
    original = protected.read_bytes()
    original_identity = inode(protected)
    traversals = []
    deletions = []
    observations = []

    def inspected_listdir(descriptor):
        if isinstance(descriptor, int):
            observed = descriptor_inode(descriptor)
            if observed == nested_identity:
                traversals.append(observed)
        return real_listdir(descriptor)

    def observed_unlink(filename, *args, **kwargs):
        descriptor = kwargs.get("dir_fd")
        if descriptor is not None and descriptor_inode(descriptor) == nested_identity:
            deletions.append(os.fspath(filename))
        return real_unlink(filename, *args, **kwargs)

    def fdinfo_open(filename, *args, **kwargs):
        pathname = os.fspath(filename) if not isinstance(filename, int) else ""
        match = re.fullmatch(r"/proc/self/fdinfo/([0-9]+)", pathname)
        if not match:
            return real_open(filename, *args, **kwargs)
        descriptor = int(match.group(1))
        observed = descriptor_inode(descriptor)
        observations.append(observed)
        affected = observed == (root_identity if scenario == "root-bind" else nested_identity)
        if affected and scenario == "unreadable-id":
            raise OSError(errno.EIO, "fixture unavailable mount identity")
        with real_open(filename, *args, **kwargs) as stream:
            content = stream.read()
        binary = isinstance(content, bytes)
        text = content.decode("ascii") if binary else content
        mount = re.search(r"^mnt_id:\s*([0-9]+)$", text, re.MULTILINE)
        assert mount is not None, "Linux fixture fdinfo lacks a mount ID"
        replacement = mount.group(0)
        if scenario == "zero-id":
            replacement = "mnt_id:\t0"
        elif affected:
            if scenario in {"child-bind", "root-bind"} or (scenario == "changed-id" and traversals):
                replacement = f"mnt_id:\t{int(mount.group(1)) + 1000000}"
            elif scenario == "missing-id":
                replacement = ""
            elif scenario == "malformed-id":
                replacement = "mnt_id:\tnot-a-number"
            elif scenario == "duplicate-id":
                replacement = f"{mount.group(0)}\n{mount.group(0)}"
        text = text[:mount.start()] + replacement + text[mount.end():]
        if scenario in invalid_records:
            # A permissive reader would see the same ID on all three descriptors.
            text = invalid_records[scenario] if affected else "mnt_id:\t17\n"
        return io.BytesIO(text.encode("ascii")) if binary else io.StringIO(text, newline=kwargs.get("newline"))

    arguments = argparse.Namespace(
        path=str(workspace), identity=f"{root_identity[0]}:{root_identity[1]}",
        keep=[], keep_identity=[],
    )
    refused = False
    with patch("builtins.open", fdinfo_open), patch("io.open", fdinfo_open), \
         patch.object(module.os, "listdir", inspected_listdir), \
         patch.object(module.os, "unlink", observed_unlink):
        try:
            result = module.cleanup_workspace(arguments)
        except (module.PlanError, OSError) as exc:
            if scenario in {"missing-id", "malformed-id", "duplicate-id", "unreadable-id", *invalid_records}:
                assert nested_identity in observations, (scenario, "child fdinfo not observed")
                assert type(exc) is module.PlanError, (scenario, type(exc))
                assert str(exc) == "unable to authenticate mount identity; preserving workspace", scenario
            refused = True
        else:
            assert result == 0
    if scenario in {"ordinary", "zero-id"}:
        assert not refused and not workspace.exists(), "ordinary same-mount cleanup failed"
        continue
    assert refused, (scenario, "cleanup crossed an unresolved mount boundary",
                     "nested traversals", len(traversals), "deleted names", deletions)
    assert not deletions, (scenario, "cleanup deleted behind an unresolved mount boundary")
    assert protected.read_bytes() == original and inode(protected) == original_identity
    assert workspace.is_dir() and nested.is_dir()
    assert observations, "mount-boundary refusal did not observe real descriptor fdinfo"
    if scenario == "changed-id":
        assert len(traversals) == 1, "mount change was not rejected between inspection and removal"
    else:
        assert not traversals, "cleanup traversed a foreign or unauthenticated mounted subtree"
print("Workspace mount-boundary and uncertain-identity preservation checks passed.")
PY_CLEANUP_MOUNTS
}

test_workspace_mount_oracle_ignores_optimization() {
    printf '%s\n' 'Private aria2 plan scenario: optimized environment retains cleanup assertions'
    new_case 'cleanup-oracle-optimization'
    python3 -I -B - "${BASH_SOURCE[0]}" "${HELPER}" "${CASE_ROOT}" <<'PY_CLEANUP_ORACLE'
import os
from pathlib import Path
import re
import subprocess
import sys

source = Path(sys.argv[1]).read_text(encoding="utf-8")
match = re.search(
    r"^    ([^\n]+ <<'PY_CLEANUP_MOUNTS')\n(.*?)^PY_CLEANUP_MOUNTS$",
    source, re.MULTILINE | re.DOTALL,
)
if match is None:
    raise AssertionError("the actual cleanup mount oracle was not found")
command, driver = match.groups()
anchor = "spec.loader.exec_module(module)\n"
if driver.count(anchor) != 1:
    raise AssertionError("cleanup oracle helper import is ambiguous")
# Change the helper only inside the child: the real oracle must detect a
# cleanup that discards its mount boundary even in an optimized environment.
mutant = driver.replace(anchor, anchor + '''
import shutil
def unsafe_cleanup(arguments):
    shutil.rmtree(arguments.path)
    return 0
module.cleanup_workspace = unsafe_cleanup
''')
for level in ("1", "2"):
    root = Path(sys.argv[3]) / level
    root.mkdir()
    environment = dict(os.environ, PYTHONOPTIMIZE=level,
                       HELPER=sys.argv[2], CASE_ROOT=str(root))
    result = subprocess.run(
        ["bash", "-c", command + "\n" + mutant + "\nPY_CLEANUP_MOUNTS\n"],
        env=environment, text=True, capture_output=True, timeout=15,
    )
    if result.returncode == 0 or "AssertionError" not in result.stderr:
        raise AssertionError((level, "unsafe cleanup escaped the actual oracle",
                              result.returncode, result.stdout, result.stderr))
    if "cleanup crossed an unresolved mount boundary" not in result.stderr:
        raise AssertionError((level, "mutation failed for an unrelated reason", result.stderr))
print("Cleanup mount oracle rejects destructive mutations under PYTHONOPTIMIZE=1/2.")
PY_CLEANUP_ORACLE
}

test_private_plan_signal_rollback() {
    local checkpoint signal_number index component
    local -a components=(video audio)

    for checkpoint in link rename component; do
        for signal_number in 1 2 15; do
            new_case "signal-${checkpoint}-${signal_number}"
            write_double_plan
            assert_status 0 'signal rollback fixture plan build' run_build
            printf 'video component\n' >"${STAGING_DIR}/item-000.download"
            printf 'audio component\n' >"${STAGING_DIR}/item-001.download"

            # Use real catchable signals at both transaction boundaries. In
            # particular, os.link has already created the destination when
            # the first checkpoint runs, before rollback registration.
            assert_status_split "$((128 + signal_number))" \
                "signal rollback at ${checkpoint}, signal ${signal_number}" \
                python3 -I -B - \
                "${HELPER}" "${MANIFEST}" "${checkpoint}" "${signal_number}" <<'PY_SIGNAL_ROLLBACK'
import importlib.util
import errno
import os
import signal
import sys
from pathlib import Path

helper = Path(sys.argv[1])
manifest = sys.argv[2]
checkpoint = sys.argv[3]
signal_number = int(sys.argv[4])
spec = importlib.util.spec_from_file_location("private_aria2_signal", helper)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
original = (module.os.link if checkpoint == "link" else
            module.rename_without_overwrite if checkpoint == "rename" else
            module.publish_without_overwrite)
armed = True
previous_handlers = {
    sig: signal.getsignal(sig) for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
}


def inject_signal(*args, **kwargs):
    global armed
    result = original(*args, **kwargs)
    if armed:
        armed = False
        os.kill(os.getpid(), signal_number)
    return result


if checkpoint == "link":
    module.os.link = inject_signal
elif checkpoint == "rename":
    def unavailable_link(*args, **kwargs):
        raise OSError(errno.EOPNOTSUPP, "injected unavailable hard links")
    module.os.link = unavailable_link
    module.rename_without_overwrite = inject_signal
else:
    module.publish_without_overwrite = inject_signal
sys.argv = [str(helper), "commit", "--manifest", manifest]
status = module.main()
assert all(signal.getsignal(sig) == old for sig, old in previous_handlers.items())
assert not armed, "rollback signal injection was not reached"
print(f"checkpoint={checkpoint} signal={signal_number}", flush=True)
sys.exit(status)
PY_SIGNAL_ROLLBACK
            assert_equals "checkpoint=${checkpoint} signal=${signal_number}" "${ASSERT_STDOUT}" \
                'signal injection and handler restoration receipt'
            assert_text_contains "${ASSERT_STDERR}" '[PUB_INTERRUPTED]' 'the commit reported interruption'
            [[ ! -e ${OUTPUT_DIR}/merged.fv1.mp4 && ! -L ${OUTPUT_DIR}/merged.fv1.mp4 &&
                ! -e ${OUTPUT_DIR}/merged.fa1.m4a && ! -L ${OUTPUT_DIR}/merged.fa1.m4a ]] \
                || fail 'Interrupted publication left a final component.'
            for index in "${!components[@]}"; do
                component=${components[index]}
                assert_file_text_lf "${STAGING_DIR}/item-00${index}.download" "${component} component" \
                    "Interrupted publication changed the ${component} source bytes." \
                    "Cannot compare the interrupted publication ${component} source"
            done
        done
    done
}

test_private_plan_rollback_safety() {
    # Rollback must never delete a destination that no longer has the inode
    # originally published by this transaction.
    printf '%s\n' 'Private aria2 plan scenario: conservative rollback identity'
    new_case 'rollback-identity'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_ROLLBACK'
import importlib.util
import sys
from pathlib import Path

helper_path = Path(sys.argv[1])
case_root = Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("private_aria2_plan", helper_path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

published = case_root / "published-original"
published.write_text("original\n", encoding="utf-8")
st = published.lstat()
identity = (st.st_dev, st.st_ino)

source = case_root / "rollback-source"
destination = case_root / "rollback-destination"
destination.write_text("foreign\n", encoding="utf-8")

module.rollback_publication([(source, destination, identity)])

assert destination.read_text(encoding="utf-8") == "foreign\n"
assert not source.exists()
PY_ROLLBACK

    # A destination is registered for rollback immediately after os.link(). If
    # post-link verification itself raises, rollback must still remove only the
    # helper-owned hardlink and leave the original staging inode available.
    printf '%s\n' 'Private aria2 plan scenario: post-link verification rollback'
    new_case 'post-link-verification-rollback'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_POST_LINK'
import importlib.util
import os
import sys
from pathlib import Path

helper_path = Path(sys.argv[1])
case_root = Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("private_aria2_plan_post_link", helper_path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

source = case_root / "source"
destination = case_root / "destination"
source.write_text("payload\n", encoding="utf-8")
original = source.lstat()
original_identity = (original.st_dev, original.st_ino)
real_match = module.path_matches_identity

# Even a matching device and inode must describe a regular file.
link = case_root / "source-link"
link.symlink_to(source)
for entry in (link, case_root):
    info = entry.lstat()
    assert not real_match(entry, (info.st_dev, info.st_ino))
assert not real_match(link, original_identity)

moved = []
post_link_error = OSError("injected post-link verification failure")
raised = False

def injected_match(path, identity):
    global raised
    if path == destination and not raised:
        raised = True
        raise post_link_error
    return real_match(path, identity)

module.path_matches_identity = injected_match
try:
    module.publish_without_overwrite(source, destination, moved)
except OSError as error:
    if not raised or error is not post_link_error:
        raise
else:
    raise SystemExit("post-link fault injection did not fail")
finally:
    module.path_matches_identity = real_match

assert len(moved) == 1, moved
failures = module.rollback_publication(moved)
assert failures == [], failures
assert source.exists()
assert (source.lstat().st_dev, source.lstat().st_ino) == original_identity
assert not os.path.lexists(destination)

# An error removing the source remains the primary result if verification or
# removal of the new hard link also fails. The registered transaction can
# retry its own rollback; it must preserve a replacement at the destination.
from unittest.mock import patch
import errno

real_unlink = Path.unlink
real_lstat = Path.lstat
outcomes = {}
for fault in ('none', 'verification', 'removal', 'replacement', 'absent', 'replacement-verification'):
    first = OSError(errno.EACCES, 'fixture source removal')
    second = OSError(errno.EIO, 'fixture destination cleanup')
    events = []
    moved = []

    def inspect(path, *args, **kwargs):
        if path == destination and 'source' in events:
            events.append('inspect')
            if fault in ('verification', 'replacement-verification'):
                raise second
        return real_lstat(path, *args, **kwargs)

    def unlink(path, missing_ok=False):
        if path == source:
            assert not missing_ok
            events.append('source')
            if fault in ('replacement', 'replacement-verification', 'absent'):
                real_unlink(destination)
            if fault in ('replacement', 'replacement-verification'):
                destination.write_bytes(b'replacement')
            raise first
        assert path == destination and missing_ok
        events.append('remove')
        if fault == 'removal':
            raise second
        return real_unlink(path, missing_ok=missing_ok)

    with patch.object(Path, 'lstat', inspect), patch.object(Path, 'unlink', unlink):
        try:
            module.publish_without_overwrite(source, destination, moved)
        except OSError as error:
            notes = getattr(error, '__notes__', [])
            outcomes[fault] = (error is first, error.errno, notes)
        else:
            raise AssertionError('source-removal fault did not stop publication')
    assert moved == [(source, destination, original_identity)]
    assert events == (['source', 'inspect'] if fault in ('verification', 'replacement', 'replacement-verification', 'absent')
                      else ['source', 'inspect', 'remove']), (fault, events)
    assert real_match(source, original_identity)
    assert real_match(destination, original_identity) == (fault in ('verification', 'removal'))
    assert module.rollback_publication(moved) == []
    assert real_match(source, original_identity)
    if fault in ('replacement', 'replacement-verification'):
        assert destination.read_bytes() == b'replacement'
        destination.unlink()
    else:
        assert not os.path.lexists(destination)
expected_note = [f'Component cleanup also failed (errno {errno.EIO}).']
assert outcomes == {
    fault: (True, errno.EACCES, expected_note if fault in ('verification', 'removal', 'replacement-verification') else [])
    for fault in ('none', 'verification', 'removal', 'replacement', 'absent', 'replacement-verification')
}, outcomes

PY_POST_LINK

    # Rollback failure is no longer silent: callers receive the list of final
    # names that could not be restored, without deleting an identity-mismatched
    # foreign destination.
    printf '%s\n' 'Private aria2 plan scenario: rollback failure reporting'
    new_case 'rollback-failure-reporting'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_ROLLBACK_FAILURE'
import importlib.util
import sys
from pathlib import Path

helper_path = Path(sys.argv[1])
case_root = Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("private_aria2_plan_rollback_failure", helper_path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

source = case_root / "occupied-source"
destination = case_root / "published"
destination.write_text("published\n", encoding="utf-8")
st = destination.lstat()
identity = (st.st_dev, st.st_ino)
source.write_text("foreign\n", encoding="utf-8")

failures = module.rollback_publication([(source, destination, identity)])
assert failures == [destination.name], failures
assert source.read_text(encoding="utf-8") == "foreign\n"
assert destination.read_text(encoding="utf-8") == "published\n"
PY_ROLLBACK_FAILURE

    # An I/O failure while writing a private file remains an I/O failure. Invalid
    # Unicode is validation data, but fsync/write failures must not be collapsed
    # into PlanError/EX_DATAERR.
    printf '%s\n' 'Private aria2 plan scenario: private-file I/O error class'
    new_case 'private-file-io-error'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_PRIVATE_IO'
from contextlib import redirect_stderr, redirect_stdout
import errno
import importlib.util
import io
import os
import sys
from pathlib import Path
from unittest.mock import patch

helper_path = Path(sys.argv[1])
case_root = Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("private_aria2_plan_io_error", helper_path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

target = case_root / "private-output"
real_fsync = module.os.fsync

# A text stream retries a buffered write when it closes. The first errno
# remains the reason the output was refused, even if that retry also fails.
first_write_error = OSError(errno.ENOSPC, "injected write failure")
close_write_error = OSError(errno.EIO, "injected retry failure")
attempts = []


class FailingOutput(io.FileIO):
    def write(self, data):
        attempts.append(len(data))
        raise first_write_error if len(attempts) == 1 else close_write_error


def text_output(fd, mode, *, encoding, newline, closefd):
    assert mode == "w" and not closefd
    return io.TextIOWrapper(io.BufferedWriter(FailingOutput(fd, "wb", closefd=False)),
                            encoding=encoding, newline=newline)


with patch.object(os, "fdopen", text_output):
    try:
        module.write_private_new(target, "fixture")
    except OSError as error:
        assert error is first_write_error and len(attempts) >= 2
        assert any(f"errno {errno.EIO}" in note for note in error.__notes__)
    else:
        raise AssertionError("private output accepted a failed write")
assert not target.exists()

# Close the stream before translating an encoding failure to PlanError.
# Its cleanup note belongs to the original Unicode error.
class FailingClose(io.TextIOWrapper):
    def close(self):
        super().close()
        raise OSError(errno.EIO, "injected stream close failure")


def fail_after_close(fd, mode, *, encoding, newline, closefd):
    return FailingClose(io.FileIO(fd, mode, closefd=closefd), encoding=encoding, newline=newline)


with patch.object(os, "fdopen", fail_after_close):
    try:
        module.write_private_new(target, "\ud800")
    except module.PlanError as error:
        assert error.diagnostic_id == "PRIVATE_STORAGE" and isinstance(error.__cause__, UnicodeEncodeError)
        notes = getattr(error.__cause__, "__notes__", [])
        assert notes == [f"Private stream cleanup also failed (errno {errno.EIO})."]
    else:
        raise AssertionError("private output accepted an encoding error")
assert not os.path.lexists(target)

# Close the authenticated parent after exclusive creation and optionally replace
# the new directory entry. Cleanup must release the child and preserve a replacement.
for replace_entry in (False, True):
    real_close = os.close
    real_open = os.open
    child = []
    refused = []

    def track_new(name, flags, *args, **kwargs):
        fd = real_open(name, flags, *args, **kwargs)
        if name == target.name and flags & os.O_EXCL:
            child.append((fd, os.fstat(fd)))
        return fd

    def refuse_parent_close(fd):
        is_parent = child and not refused and os.path.samestat(os.fstat(fd), case_root.stat())
        real_close(fd)
        if is_parent:
            refused.append(True)
            if replace_entry:
                target.unlink()
                target.write_text("replacement")
            raise OSError(errno.EIO, "injected parent close")

    try:
        with patch.object(module.os, "open", track_new), patch.object(module.os, "close", refuse_parent_close):
            try:
                module.write_private_new(target, "payload")
            except module.PlanError as error:
                assert error.diagnostic_id == "PRIVATE_STORAGE" and error.errno_number == errno.EIO
            else:
                raise AssertionError("injected parent close failure was not preserved")
        assert refused and len(child) == 1
        try:
            os.fstat(child[0][0])
        except OSError as error:
            assert error.errno == errno.EBADF
        else:
            raise AssertionError("private writer retained its child after a parent close failure")
        if replace_entry:
            assert target.read_text() == "replacement"
        else:
            assert not target.exists(), "partial private output survived a failed creation"
    finally:
        if child:
            try:
                fd, original = child[0]
                if os.path.samestat(original, os.fstat(fd)):
                    real_close(fd)
            except OSError as error:
                assert error.errno == errno.EBADF
        target.unlink(missing_ok=True)


fsync_error = OSError(errno.EIO, "injected fsync failure")


def require_output_descriptor(descriptor):
    try:
        identity = os.fstat(descriptor)
    except OSError as error:
        raise AssertionError("fsync received an invalid private output descriptor") from error
    if not os.path.samestat(identity, target.lstat()):
        raise AssertionError("fsync received a different private output inode")


def injected_fsync(descriptor):
    require_output_descriptor(descriptor)
    raise fsync_error


module.os.fsync = injected_fsync
try:
    module.write_private_new(target, "payload\n")
except OSError as error:
    if error is not fsync_error:
        raise
except module.PlanError as exc:
    raise SystemExit("private-file I/O failure was collapsed into PlanError") from exc
else:
    raise SystemExit("private-file I/O fault injection did not fail")
finally:
    module.os.fsync = real_fsync

assert not os.path.lexists(target)

# Exercise the real writer and main boundary, retaining its create/encode/fsync
# status distinctions while denying private basenames and exception payloads.
marker = "PRIVATE_WRITER_TOKEN"
target = case_root / marker
real_open = module.os.open
real_fstat = module.os.fstat

def open_fixture(path, flags, *arguments, **keywords):
    if str(path) == marker and phase == "create":
        raise OSError(errno.EACCES, marker, marker)
    fd = real_open(path, flags, *arguments, **keywords)
    if str(path) == marker and phase == "metadata":
        child.append(fd)
    return fd

def metadata_fixture(fd):
    if fd in child:
        raise OSError(errno.EIO, marker, marker)
    return real_fstat(fd)

for phase, expected_status in (("create", 65), ("encode", 65), ("sync", 70), ("metadata", 65)):
    child = []
    def write_fixture(_args):
        module.write_private_new(target, "\ud800" if phase == "encode" else "payload\n")
        return 0

    def sync_fixture(descriptor):
        if phase == "sync":
            require_output_descriptor(descriptor)
            raise OSError(errno.EIO, marker, marker)
        return real_fsync(descriptor)

    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(module, "private_root", write_fixture), \
            patch.object(module.os, "open", open_fixture), \
            patch.object(module.os, "fstat", metadata_fixture), \
            patch.object(module.os, "fsync", sync_fixture):
        with patch.object(sys, "argv", [str(helper_path), "private-root"]), redirect_stdout(stdout), redirect_stderr(stderr):
            status = module.main()
    assert status == expected_status and not stdout.getvalue(), (phase, status)
    assert marker not in stderr.getvalue(), phase
    assert ("[IO_ERROR]" if phase == "sync" else "[PRIVATE_STORAGE]") in stderr.getvalue()
    if phase == "metadata":
        assert len(child) == 1
        try:
            real_fstat(child[0])
        except OSError as error:
            assert error.errno == errno.EBADF
        else:
            raise AssertionError("private writer retained an unverified descriptor")
        assert target.read_bytes() == b""
        assert "code=EIO" in stderr.getvalue()
        assert "private file created but its identity could not be confirmed" in stderr.getvalue()
    else:
        assert "private file created" not in stderr.getvalue()
        assert not os.path.lexists(target), phase
PY_PRIVATE_IO

    # If a previously published destination is replaced before a later item
    # fails, and the staging source is already gone, rollback cannot claim that
    # the original component was restored. Preserve the foreign destination and
    # report the incomplete rollback.
    printf '%s\n' 'Private aria2 plan scenario: replaced-destination rollback reporting'
    new_case 'replaced-destination-rollback'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_REPLACED_DEST'
import importlib.util
import os
import sys
from pathlib import Path

helper_path = Path(sys.argv[1])
case_root = Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("private_aria2_plan_replaced_dest", helper_path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

source = case_root / "source"
destination = case_root / "destination"
anchor = case_root / "original-inode-anchor"

source.write_text("original\n", encoding="utf-8")
identity = (source.lstat().st_dev, source.lstat().st_ino)
os.link(source, destination, follow_symlinks=False)
os.link(source, anchor, follow_symlinks=False)
source.unlink()

destination.unlink()
destination.write_text("foreign\n", encoding="utf-8")

failures = module.rollback_publication([(source, destination, identity)])
assert failures == [destination.name], failures
assert not os.path.lexists(source)
assert destination.read_text(encoding="utf-8") == "foreign\n"
assert anchor.read_text(encoding="utf-8") == "original\n"
PY_REPLACED_DEST
}

test_private_plan_ownership() {
    printf '%s\n' 'Private aria2 plan scenario: ownership of private state'
    new_case 'private-state-ownership'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'
    python3 -I -B - \
        "${HELPER}" "${PLAN_FILE}" "${OUTPUT_DIR}" "${STAGING_DIR}" \
        "${ARIA2_INPUT}" "${MANIFEST}" <<'PY_PRIVATE_OWNERSHIP'
import argparse
import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import patch

helper_path, plan, output, staging, aria2_input, manifest = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("private_plan_ownership", helper_path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
args = argparse.Namespace(
    plan=str(plan), output_dir=str(output), staging_dir=str(staging),
    private_dir=str(plan.parent),
    aria2_input=str(aria2_input), manifest=str(manifest), allow_https_direct=True,
)
real_lstat = Path.lstat
foreign_path = None

# Model a foreign UID without requiring chown privileges. All file operations,
# permission bits, and the build/commit validation paths remain real.
def foreign_owner(path, *positional, **keywords):
    metadata = real_lstat(path, *positional, **keywords)
    if path == foreign_path:
        fields = list(metadata)
        fields[4] = os.geteuid() + 1
        return os.stat_result(fields)
    return metadata

for target in (plan, staging):
    foreign_path = target
    with patch.object(Path, "lstat", foreign_owner):
        try:
            module.build_plan(args)
        except module.PlanError as exc:
            assert "owned by the current user" in str(exc), str(exc)
        else:
            raise AssertionError(f"foreign private state accepted: {target.name}")
    assert not aria2_input.exists() and not manifest.exists()
    assert not (output / "final.mp4").exists()

# A collision after preflight belongs to the other creator. Refusing either
# write must preserve that entry and discard only this build's private input.
real_open = os.open
for collision in (aria2_input, manifest):
    def collide(name, flags, *args, **kwargs):
        if name == collision.name and flags & os.O_EXCL:
            collision.write_bytes(b"other plan")
        return real_open(name, flags, *args, **kwargs)

    with patch.object(os, "open", collide):
        try:
            module.build_plan(args)
        except module.PlanError as error:
            assert isinstance(error.__cause__, FileExistsError)
        else:
            raise AssertionError("competing plan creation succeeded")
    assert collision.read_bytes() == b"other plan", "unowned plan removed on failure"
    remaining = manifest if collision == aria2_input else aria2_input
    assert not remaining.exists()
    collision.unlink()

# A failed second output preserves the primary exception even if cleanup
# also fails. A changed first output belongs to its replacement's owner.
for replacement in (False, True):
    primary = OSError("test write refused")

    def refuse_manifest(path, _payload):
        assert path == manifest and aria2_input.is_file()
        if replacement:
            aria2_input.unlink()
            aria2_input.write_bytes(b"replacement")
        raise primary

    real_unlink = os.unlink

    def refuse_rollback(name, *, dir_fd=None):
        if name == aria2_input.name:
            raise OSError("test cleanup refused")
        return real_unlink(name, dir_fd=dir_fd)

    with patch.object(module, "write_private_new", refuse_manifest), \
            patch.object(os, "unlink", real_unlink if replacement else refuse_rollback):
        try:
            module.build_plan(args)
        except OSError as error:
            assert error is primary
            assert bool(getattr(error, "__notes__", ())) == (not replacement)
        else:
            raise AssertionError("manifest write failure ignored")
    assert not manifest.exists()
    if replacement:
        assert aria2_input.read_bytes() == b"replacement"
    aria2_input.unlink()

# The temporary name is consumed by a successful replacement. On refusal,
# a cleanup error must retain the original I/O error and the old record.
record = plan.parent / "replacement.json"
record.write_bytes(b"old record")
record.chmod(0o600)
primary = OSError(28, "injected replacement failure")
with patch.object(os, "replace", side_effect=primary), \
        patch.object(os, "unlink", side_effect=OSError(13, "injected cleanup failure")):
    try:
        module.replace_private_json(record, {"value": "new"})
    except OSError as error:
        assert error is primary and error.__notes__
    else:
        raise AssertionError("replacement failure ignored")
assert record.read_bytes() == b"old record"
with patch.object(os, "unlink", side_effect=AssertionError("published name already consumed")):
    module.replace_private_json(record, {"value": "new"})
assert record.read_bytes() == b'{"value": "new"}'

# Current-user state still builds. A foreign manifest cannot publish its source.
assert module.build_plan(args) == 0
source = staging / "item-000.download"
source.write_bytes(b"downloaded media\n")
foreign_path = manifest
with patch.object(Path, "lstat", foreign_owner):
    try:
        module.commit_plan(args)
    except module.PlanError as exc:
        assert "owned by the current user" in str(exc), str(exc)
    else:
        raise AssertionError("foreign manifest was accepted")
assert source.read_bytes() == b"downloaded media\n"
assert not (output / "final.mp4").exists()

assert module.commit_plan(args) == 0
assert (output / "final.mp4").read_bytes() == b"downloaded media\n"
assert not source.exists()
PY_PRIVATE_OWNERSHIP
}

test_https_direct_requires_explicit_opt_in() {
    printf '%s\n' 'Private aria2 plan scenario: HTTPS direct opt-in'
    new_case 'https-direct-opt-in'
    write_single_plan \
        'https://example.invalid/media.mp4' \
        "${OUTPUT_DIR}/final.mp4" \
        'qualification-agent'

    assert_status 0 'HTTPS classification without opt-in' \
        run_classify_without_https_opt_in
    assert_text_contains "${ASSERT_OUTPUT}" 'transport=native' \
        'HTTPS defaults to native transport'
    assert_status 65 'HTTPS direct build without opt-in is rejected' \
        run_build_without_https_opt_in
    assert_text_contains "${ASSERT_OUTPUT}" \
        'HTTPS requires native yt-dlp transport on this aria2 build' \
        'HTTPS build rejection explains the transport policy'

    assert_status 0 'reviewed HTTPS classification opt-in' run_classify
    assert_text_contains "${ASSERT_OUTPUT}" 'transport=direct' \
        'reviewed HTTPS opt-in permits direct transport'
}

test_private_plan_protocol_metadata() {
    local scenario=''

    for scenario in secret-protocol list-protocol object-protocol; do
        printf 'Private aria2 plan scenario: %s\n' "${scenario}"
        new_case "${scenario}"
        python3 -I -B - "${PLAN_FILE}" "${OUTPUT_DIR}" "${scenario}" <<'PY_PROTOCOL_METADATA'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
protocols = {
    "secret-protocol": "https://private.example/protocol-secret-token/" + "x" * 32768,
    "list-protocol": ["https"],
    "object-protocol": {"protocol": "https"},
}
payload = {
    "requested_downloads": [{
        "filename": str(output_dir / "final.mp4"),
        "url": "https://example.invalid/media.mp4",
        "protocol": protocols[sys.argv[3]],
        "http_headers": {"User-Agent": "qualification-agent"},
    }],
}
path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
PY_PROTOCOL_METADATA
        assert_status 0 "${scenario} classification selects a safe transport" run_classify
        assert_text_contains "${ASSERT_OUTPUT}" 'transport=isolated' \
            "${scenario} runs without FFmpeg"
        assert_text_not_contains "${ASSERT_OUTPUT}" 'protocol-secret-token' \
            'classification never prints raw protocol metadata'

        assert_status 65 "${scenario} direct build is rejected" run_build
        assert_text_contains "${ASSERT_OUTPUT}" 'unsupported direct-transfer protocol' \
            'protocol rejection retains useful error context'
        assert_text_not_contains "${ASSERT_OUTPUT}" 'protocol-secret-token' \
            'protocol rejection never prints private metadata'
        assert_text_not_contains "${ASSERT_OUTPUT}" 'Traceback' \
            'non-string protocol metadata never produces a traceback'
        ((${#ASSERT_OUTPUT} < 256)) \
            || fail 'Protocol rejection emitted an unbounded diagnostic.'
        assert_no_transfer_artifacts 'Invalid protocol metadata left private plan artifacts.'
    done
}

test_private_plan_duplicate_headers() {
    local scenario=''

    # Duplicate field names have case-insensitive HTTP semantics. Preserve the
    # native downloader's handling instead of replaying ambiguous aria2 fields.
    for scenario in different-values identical-values; do
        printf 'Private aria2 plan scenario: duplicate headers %s\n' "${scenario}"
        new_case "duplicate-headers-${scenario}"
        python3 -I -B - "${PLAN_FILE}" "${OUTPUT_DIR}" "${scenario}" <<'PY_DUPLICATE_HEADERS'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
second_value = "application/json" if sys.argv[3] == "different-values" else "text/plain"
payload = {
    "requested_downloads": [{
        "filename": str(output_dir / "final.mp4"),
        "url": "https://example.invalid/media.mp4",
        "protocol": "https",
        "http_headers": {"Accept": "text/plain", "accept": second_value},
    }],
}
path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
PY_DUPLICATE_HEADERS
        assert_status 0 'duplicate header names classify without failing extraction' run_classify
        assert_text_contains "${ASSERT_OUTPUT}" 'transport=native' \
            'duplicate header names use the native downloader'
        assert_status 65 'forced direct replay rejects duplicate header names' run_build
        assert_text_contains "${ASSERT_OUTPUT}" 'HTTP headers require native yt-dlp transport' \
            'duplicate header rejection explains the safe transport'
        assert_no_transfer_artifacts 'Duplicate header rejection left private plan artifacts.'
    done

    printf '%s\n' 'Private aria2 plan scenario: unique mixed-case header'
    new_case 'unique-mixed-case-header'
    python3 -I -B - "${PLAN_FILE}" "${OUTPUT_DIR}" <<'PY_UNIQUE_HEADER'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
payload = {
    "requested_downloads": [{
        "filename": str(output_dir / "final.mp4"),
        "url": "https://example.invalid/media.mp4",
        "protocol": "https",
        "http_headers": {"aCcEpT": "application/json"},
    }],
}
path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
PY_UNIQUE_HEADER
    assert_status 0 'unique mixed-case header classification' run_classify
    assert_text_contains "${ASSERT_OUTPUT}" 'transport=direct' \
        'unique allowlisted header remains direct regardless of case'
    assert_status 0 'unique mixed-case header direct build' run_build
    assert_file_has_line "${ARIA2_INPUT}" '  header=aCcEpT: application/json' \
        'unique field spelling and value remain unchanged'
}

test_resource_directory_incarnation() {
    new_case 'resource-directory-incarnation'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_DIRECTORY_INCARNATION'
import argparse
import contextlib
import copy
import ctypes
import errno
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('incarnations', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = Path(sys.argv[2])
output = root / 'output'
identity = (output.stat().st_dev, output.stat().st_ino)

# Real optional capability: never turn its absence into a claimed real PASS.
actual = module.directory_incarnation(output, identity)
if actual is None:
    print('Real directory file-handle capability unavailable; conservative fallback tested below.')
else:
    alias = root / 'alias'
    alias.symlink_to(output, target_is_directory=True)
    assert module.directory_incarnation(alias.resolve(), identity) == actual
    moved = root / 'renamed-output'
    output.rename(moved)
    try:
        assert module.directory_incarnation(moved, identity) == actual, 'rename changed incarnation'
        content = moved / 'unrelated-content'
        content.write_bytes(b'content is not a directory incarnation')
        assert module.directory_incarnation(moved, identity) == actual, 'directory contents changed incarnation'
        content.unlink()
    finally:
        moved.rename(output)
    print('Real file handle remains stable across symlink alias, rename and directory content changes.')

class Header(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('kind', ctypes.c_int32),
                ('data', ctypes.c_ubyte * 128)]

assert ctypes.sizeof(Header) == 136 and Header.data.offset == 8
real_fstat = module.os.fstat
observations = []

class Provider:
    def __init__(self, error=0, size=8, kind=1):
        self.error, self.size, self.kind = error, size, kind

    def __call__(self, descriptor, name, buffer, mount_id, flags):
        info = real_fstat(descriptor)
        assert (info.st_dev, info.st_ino) == identity
        assert name == b'' and flags == 0x1000
        header = ctypes.cast(buffer, ctypes.POINTER(Header)).contents
        assert header.size == 128, 'unbounded provider allocation'
        header.size, header.kind = self.size, self.kind
        for index in range(min(self.size, 128)):
            header.data[index] = index + 1
        # Different mount IDs must never distinguish aliases of one directory.
        ctypes.cast(mount_id, ctypes.POINTER(ctypes.c_int)).contents.value = 123 + len(observations)
        observations.append(descriptor)
        ctypes.set_errno(self.error)
        return -1 if self.error else 0

for error in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM, errno.EACCES, errno.EIO, errno.EOVERFLOW):
    with patch.object(module.ctypes, 'CDLL', return_value=SimpleNamespace(name_to_handle_at=Provider(error))):
        assert module.directory_incarnation(output, identity) is None, ('provider error became proof', error)
for size, kind in ((0, 1), (129, 1), (8, -1)):
    with patch.object(module.ctypes, 'CDLL', return_value=SimpleNamespace(name_to_handle_at=Provider(size=size, kind=kind))):
        assert module.directory_incarnation(output, identity) is None, 'malformed provider result became proof'
with patch.object(module.ctypes, 'CDLL', return_value=SimpleNamespace()):
    assert module.directory_incarnation(output, identity) is None
with patch.object(module.ctypes, 'CDLL', side_effect=OSError(errno.EIO, 'provider unavailable')):
    assert module.directory_incarnation(output, identity) is None
with patch.object(module.ctypes, 'CDLL', return_value=SimpleNamespace(name_to_handle_at=Provider())):
    first = module.directory_incarnation(output, identity)
    assert first == module.directory_incarnation(output, identity), 'mount ID entered the incarnation token'
    assert first['handle'] == '0102030405060708'
    calls = []
    def changed_fstat(descriptor):
        info = real_fstat(descriptor)
        calls.append(descriptor)
        if len(calls) == 2:
            return SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino + 1, st_mode=info.st_mode)
        return info
    with patch.object(module.os, 'fstat', changed_fstat):
        try:
            module.directory_incarnation(output, identity)
        except module.PlanError:
            pass
        else:
            raise AssertionError('post-provider FD identity change was ignored')
    assert len(calls) == 2
    try:
        module.directory_incarnation(output, (identity[0], identity[1] + 1))
    except module.PlanError:
        pass
    else:
        raise AssertionError('provider accepted a descriptor of another destination')

token_a = {'provider': 'linux-file-handle', 'schema': 1, 'type': 1, 'handle': '01' * 8}
token_b = {**token_a, 'handle': '02' * 8}
# Fresh token-B admission below is the discriminating positive oracle.
for unknown in (None, {}, {**token_a, 'schema': 2}, {**token_a, 'provider': 'future'},
                {**token_a, 'type': 2}, {**token_a, 'handle': '02' * 12},
                {**token_a, 'handle': 'not-hex'}, {**token_a, 'schema': True}):
    assert not module.different_directory_incarnations(unknown, token_b)
    assert not module.different_directory_incarnations(token_b, unknown)

# The state-machine oracle injects only the provider token. Actual inode reuse
# is qualified separately on a filesystem that demonstrably reuses an inode.
current = None
sequence = 0
registry = root / 'registry'
registry.mkdir(mode=0o700)

def plan(name, request='same-request'):
    global sequence
    sequence += 1
    private = root / ('plan-' + str(sequence))
    private.mkdir(mode=0o700)
    info = {'id': 'fixture', 'extractor_key': 'Generic', 'format_id': 'audio',
            'ext': 'webm', 'protocol': 'http', 'filename': str(output / (name + '.webm'))}
    source = private / 'plan.json'
    source.write_text(json.dumps({**info, 'requested_downloads': [dict(info)]}))
    url = private / 'request'
    url.write_text('https://example.invalid/' + request)
    args = argparse.Namespace(plan=str(source), state=str(private / 'resources.json'),
                              output_dir=str(output), final_output_dir=str(output),
                              final_output_identity=f'{identity[0]}:{identity[1]}',
                              url_file=str(url), mode='audio', hls=False)
    with tempfile.TemporaryFile() as captured, contextlib.redirect_stdout(captured):
        module.resource_plan(args)
        captured.seek(0)
        return args, captured.read().decode('ascii')

def action(args, name):
    return module.resource_state(argparse.Namespace(state=args.state, registry=str(registry), action=name))

def record(args):
    name = module.resource_record_name(json.loads(Path(args.state).read_text()))
    records = list(registry.glob('resources-*/' + name))
    assert len(records) == 1, ('checkpoint path is not unique', records)
    return records[0]

def refused(error, function, *args):
    try:
        function(*args)
    except error:
        return
    raise AssertionError('missing expected refusal: ' + error.__name__)

with patch.object(module, 'directory_incarnation', side_effect=lambda *args: copy.deepcopy(current)):
    current = token_a
    owner, old_keys = plan('incarnation')
    action(owner, 'admit')
    old_record = record(owner)
    preserved = old_record.read_bytes()
    same, same_keys = plan('incarnation')
    assert same_keys == old_keys
    refused(module.ResourceBusyError, action, same, 'admit')
    current = token_b
    fresh, new_keys = plan('incarnation')
    assert old_keys == new_keys, 'incarnation split the flock namespace'
    assert json.loads(Path(owner.state).read_text())['binding'] != json.loads(Path(fresh.state).read_text())['binding']
    action(fresh, 'admit')
    assert record(fresh) != old_record
    assert record(fresh).parent == old_record.parent, 'incarnation split the dev/ino bucket'
    assert old_record.read_bytes() == preserved, 'new incarnation changed the prior active checkpoint'
    action(same, 'save')
    assert old_record.read_bytes() == preserved, 'refused transaction released the active old incarnation'
    refused(module.PlanError, action, owner, 'save')
    assert old_record.read_bytes() == preserved, 'old owner checkpointed another directory incarnation'
    action(fresh, 'save')

    for label, old_token, new_token in (('old-unknown', None, token_b),
                                        ('new-unknown', token_a, None),
                                        ('both-unknown', None, None)):
        current = old_token
        owner, _ = plan(label)
        action(owner, 'admit')
        saved = record(owner).read_bytes()
        current = new_token
        retry, _ = plan(label)
        refused(module.ResourceBusyError, action, retry, 'admit')
        action(retry, 'save')
        assert record(owner).read_bytes() == saved, 'unknown incarnation lost its active protection'

    current = None
    ordinary_unknown, _ = plan('ordinary-without-provider')
    action(ordinary_unknown, 'admit')
    action(ordinary_unknown, 'save')
    assert json.loads(record(ordinary_unknown).read_text())['active'] is False

    current = token_a
    lost_owner, _ = plan('provider-lost-with-active-owner')
    action(lost_owner, 'admit')
    lost_record = record(lost_owner).read_bytes()
    lost_retry, _ = plan('provider-lost-with-active-owner')
    current = None
    refused(module.ResourceBusyError, action, lost_retry, 'admit')
    refused(module.PlanError, action, lost_owner, 'save')
    assert record(lost_owner).read_bytes() == lost_record

    # A v1 active record remains authoritative; a valid new token supplies no
    # missing historic generation and cannot grant an inspection-free reset.
    current = None
    legacy_active, _ = plan('legacy-active')
    action(legacy_active, 'admit')
    legacy_path = record(legacy_active)
    legacy = json.loads(legacy_path.read_text())
    legacy['version'] = 1
    del legacy['incarnation']
    legacy_path.write_text(json.dumps(legacy))
    legacy_active_bytes = legacy_path.read_bytes()
    current = token_b
    retry, _ = plan('legacy-active')
    refused(module.ResourceBusyError, action, retry, 'admit')
    assert legacy_path.read_bytes() == legacy_active_bytes

    # Migrate a demonstrably quiescent v1 resume without replacing that record.
    current = None
    legacy_owner, _ = plan('legacy-resume')
    action(legacy_owner, 'admit')
    partial = output / 'legacy-resume.webm.part'
    partial.write_bytes(b'owned legacy partial')
    action(legacy_owner, 'save')
    legacy_path = record(legacy_owner)
    legacy = json.loads(legacy_path.read_text())
    legacy['version'] = 1
    del legacy['incarnation']
    legacy_path.write_text(json.dumps(legacy))
    legacy_bytes = legacy_path.read_bytes()
    current = token_b
    foreign, _ = plan('legacy-resume', 'foreign-request')
    refused(module.DestinationExistsError, action, foreign, 'admit')
    retry, _ = plan('legacy-resume')
    action(retry, 'admit')
    assert legacy_path.read_bytes() == legacy_bytes
    assert record(retry) != legacy_path
    assert json.loads(Path(retry.state).read_text())['owned']
    action(retry, 'save')
    partial.write_bytes(b'foreign bytes after the valid checkpoint')
    altered, _ = plan('legacy-resume')
    refused(module.DestinationExistsError, action, altered, 'admit')
    assert partial.read_bytes() == b'foreign bytes after the valid checkpoint'

    current = token_a
    unstable, _ = plan('provider-lost-before-admit')
    current = None
    refused(module.PlanError, action, unstable, 'admit')
    assert not list(registry.glob('resources-*/' + module.resource_record_name(json.loads(Path(unstable.state).read_text()))))

    # A generation observation must remain anchored through the decision.
    # At the provider->snapshot barrier, replace only this fixture's directory;
    # verify an authenticated FD still pins the old inode and the current path
    # fails validation before a new checkpoint can be published.
    current = token_a
    pinned_owner, _ = plan('pin-barrier')
    action(pinned_owner, 'admit')
    pinned_record = record(pinned_owner)
    pinned_bytes = pinned_record.read_bytes()
    current = token_b
    replaced, _ = plan('pin-barrier')
    real_descriptor = module.directory_descriptor
    real_snapshot = module.resource_snapshot
    open_destination_descriptors = []
    barrier = []

    @contextlib.contextmanager
    def tracked_descriptor(path, **kwargs):
        with real_descriptor(path, **kwargs) as descriptor:
            relevant = path == output
            if relevant:
                open_destination_descriptors.append(descriptor)
            try:
                yield descriptor
            finally:
                if relevant:
                    open_destination_descriptors.remove(descriptor)

    def replaced_snapshot(state):
        assert open_destination_descriptors, 'incarnation FD no longer pinned at snapshot'
        descriptor = open_destination_descriptors[-1]
        before = os.fstat(descriptor)
        assert (before.st_dev, before.st_ino) == identity
        moved = root / 'moved-before-snapshot'
        output.rename(moved)
        output.mkdir(mode=0o700)
        protected = output / 'pin-barrier.webm.part'
        protected.write_bytes(b'foreign replacement must remain untouched')
        after = os.fstat(descriptor)
        assert (after.st_dev, after.st_ino) == identity, 'old inode lost its FD anchor'
        assert (output.stat().st_dev, output.stat().st_ino) != identity
        barrier.append((descriptor, identity))
        with patch.object(module.os, 'listdir', side_effect=AssertionError('listed before authenticating the destination')):
            return real_snapshot(state)

    with patch.object(module, 'directory_descriptor', tracked_descriptor), \
            patch.object(module, 'resource_snapshot', replaced_snapshot):
        refused(module.PlanError, action, replaced, 'admit')
    assert len(barrier) == 1 and not open_destination_descriptors
    assert pinned_record.read_bytes() == pinned_bytes
    assert (output / 'pin-barrier.webm.part').read_bytes() == b'foreign replacement must remain untouched'
    assert not list(registry.glob('resources-*/' + module.resource_record_name(json.loads(Path(replaced.state).read_text()))))

# Replace the visible path just after the snapshot observes the directory.
# Neither listing a different generation nor returning a stale inventory is safe.
snapshot_dir = root / 'snapshot'
snapshot_dir.mkdir(mode=0o700)
original = snapshot_dir.stat()
expected = (original.st_dev, original.st_ino)
switched = []
real_listdir = os.listdir

def switch_after_stat(descriptor):
    observed = real_fstat(descriptor)
    if not switched and (observed.st_dev, observed.st_ino) == expected:
        snapshot_dir.rename(root / 'snapshot-moved')
        snapshot_dir.mkdir(mode=0o700)
        (snapshot_dir / 'film.webm.part').write_bytes(b'unrelated generation')
        switched.append(descriptor)
    elif switched and (observed.st_dev, observed.st_ino) != expected:
        pinned = real_fstat(switched[0])
        assert (pinned.st_dev, pinned.st_ino) == expected, 'snapshot lost its original descriptor'
    return observed

def list_authenticated(descriptor):
    metadata = real_fstat(descriptor)
    assert (metadata.st_dev, metadata.st_ino) == expected, 'snapshot listed the replacement'
    return real_listdir(descriptor)

with patch.object(module.os, 'fstat', switch_after_stat), patch.object(module.os, 'listdir', list_authenticated):
    try:
        module.resource_snapshot({'final': str(snapshot_dir), 'identity': list(expected), 'family': 'film'})
    except module.PlanError as error:
        assert type(error) is module.PlanError and str(error) == 'resource destination identity changed'
    else:
        raise AssertionError('snapshot accepted a changed destination')
assert len(switched) == 1, 'snapshot replacement not reached'
assert (snapshot_dir / 'film.webm.part').read_bytes() == b'unrelated generation'

print('Incarnation provider, conservative fallback, independent checkpoints and authenticated legacy resume passed.')
PY_DIRECTORY_INCARNATION
}

test_frozen_replay_contract() {
    new_case 'frozen-replay'
    python3 -I -B - "${PROJECT_DIR}/src" "${CASE_ROOT}" <<'PY_FROZEN_REPLAY'
import argparse
import contextlib
import copy
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

project, case = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location('helper', project / 'private-aria2-plan.py')
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
output = case / 'output'
identity = output.stat()
source = (project / 'download-video.sh').read_text().rsplit('main "$@"', 1)[0]
common = {'id': 'fixture', 'extractor': 'generic', 'extractor_key': 'Generic'}
original_template = str(output / '%(title).160B [%(id).64B].%(ext)s')
for label, plan in (
        ('inherited', {**common, 'title': 'Inherited', 'format_id': 'av', 'ext': 'mp4',
            'url': 'http://example.invalid/media.mp4', 'protocol': 'http',
            'requested_downloads': [{'filename': str(output / 'Inherited [fixture].mp4')}]}),
        ('live', {**common, 'title': 'Live 2026-09-30 13:51', 'is_live': True,
            'webpage_url': 'http://example.invalid/do-not-reextract',
            'formats': [{'format_id': 'unselected', 'url': 'http://example.invalid/other'}],
            'requested_downloads': [{'filename': str(output / 'Live 2026-09-30 13_51 [fixture].mkv'),
                'requested_formats': [
                    {'format_id': 'v', 'ext': 'mp4', 'protocol': 'http',
                     'vcodec': 'h264', 'acodec': 'none', 'url': 'http://example.invalid/v.mp4'},
                    {'format_id': 'VOF-audio_0-français', 'ext': 'm4a', 'protocol': 'http',
                     'vcodec': 'none', 'acodec': 'aac', 'url': 'http://example.invalid/a.m4a'}]}]})):
    root = case / label
    root.mkdir(mode=0o700)
    (root / 'registry').mkdir(mode=0o700)
    (root / 'private').mkdir(mode=0o700)
    plan_file = root / 'private/plan.json'
    plan_file.write_text(json.dumps(plan))
    request = root / 'private/request'
    request.write_text('http://example.invalid/request\n')
    engine = root / 'engine.sh'
    engine.write_text(source + '\n' + f'''
PRIVATE_ARIA2_HELPER={shlex.quote(str(project / 'private-aria2-plan.py'))}
PRIVATE_ARIA2_METADATA={shlex.quote(str(root / 'private'))}
PRIVATE_ARIA2_PLAN="${{PRIVATE_ARIA2_METADATA}}/plan.json"
YTDLP_BATCH_FILE_TMP="${{PRIVATE_ARIA2_METADATA}}/request"
get_path_identity YTDLP_BATCH_PARENT_IDENTITY "${{YTDLP_BATCH_FILE_TMP%/*}}" directory
get_path_identity YTDLP_BATCH_FILE_IDENTITY "${{YTDLP_BATCH_FILE_TMP}}" regular-file
OUTPUT_DIR={shlex.quote(str(output))}
FINAL_OUTPUT_DIR=${{OUTPUT_DIR}}
FINAL_OUTPUT_IDENTITY={shlex.quote(f'{identity.st_dev}:{identity.st_ino}')}
MODE=video
YOUTUBE_HLS_FIREFOX=false
YT_DLP_OPTIONS=(--output {shlex.quote(original_template)})
resolve_lock_root() {{ printf -v "${{1:-OUTPUT_LOCK_ROOT}}" '%s' {shlex.quote(str(root / 'registry'))}; }}
resolve_coordination_roots() {{
    RESOURCE_LOCK_ROOT={shlex.quote(str(root / 'registry'))}
    RESOURCE_LOCK_ROOTS=("${{RESOURCE_LOCK_ROOT}}")
    RESOURCE_REGISTRY_OPTIONS=()
}}
trap cleanup EXIT
acquire_output_lock "${{OUTPUT_DIR}}"
acquire_resource_reservations
printf '%s\\0' "${{YT_DLP_OPTIONS[@]}}"
''')
    environment = dict(os.environ, PYTHONIOENCODING='cp037' if label == 'live' else 'utf-8')
    result = subprocess.run(['bash', str(engine)], capture_output=True, check=True, timeout=30,
                            env=environment)
    downloads = plan['requested_downloads']
    assert isinstance(downloads, list) and len(downloads) == 1
    planned = downloads[0]['filename']
    assert isinstance(planned, str)
    expected = str(Path(planned).with_suffix('')).replace('%', '%%').replace('$', '%(id&$|$)s') + '.%(ext)s'
    # Keep empty arguments and the terminal NUL, including for non-ASCII paths.
    options = result.stdout.split(b'\0')
    assert options == [b'--output', os.fsencode(original_template), b'--output', os.fsencode(expected), b''], \
        'engine replay did not freeze its admitted basename and exact output arguments'
    template = os.fsdecode(options[3])
    frozen = json.loads((root / 'private/transfer-plan.json').read_text())
    assert 'webpage_url' not in frozen
    assert all('webpage_url' not in f and 'original_url' not in f for f in frozen['formats'])
    if label == 'inherited':
        actual = frozen['formats'][0]
        assert tuple(actual.get(key) for key in ('format_id', 'ext', 'protocol', 'url')) == (
            'av', 'mp4', 'http', plan['url']), 'inherited format was lost during replay freezing'
        # Classification and component publication must agree with the same
        # effective selected format, not merely the requested_downloads delta.
        classified = subprocess.run([sys.executable, '-B', project / 'private-aria2-plan.py', 'classify',
                                     '--plan', plan_file, '--allow-https-direct'], capture_output=True,
                                    env=dict(os.environ, PYTHONIOENCODING='cp037'), timeout=10)
        assert classified.returncode == 0 and classified.stderr == b'', classified.stderr
        assert classified.stdout == b'transport=direct\ntransfer_count=1\n', 'classification protocol changed'
        ownership = root / 'private/resources.json'
        state_args = argparse.Namespace(state=str(ownership), registry=str(root / 'registry'), action='admit')
        module.resource_state(state_args)
        partial = Path(planned + '.part')
        partial.write_bytes(b'owned partial of the inherited format')
        state_args.action = 'save'
        module.resource_state(state_args)
        for field, value in (('format_id', 'different'), ('ext', 'webm'), ('protocol', 'https')):
            changed = {**plan, field: value}
            candidate = root / ('changed-' + field)
            candidate.mkdir(mode=0o700)
            (candidate / 'plan.json').write_text(json.dumps(changed))
            (candidate / 'request').write_text('http://example.invalid/request\n')
            args = argparse.Namespace(plan=str(candidate / 'plan.json'),
                state=str(candidate / 'resources.json'), url_file=str(candidate / 'request'),
                output_dir=str(output), final_output_dir=str(output),
                final_output_identity=f'{identity.st_dev}:{identity.st_ino}', mode='video', hls=False)
            with open(os.devnull, 'wb') as sink, contextlib.redirect_stdout(sink):
                module.resource_plan(args)
            try:
                module.resource_state(argparse.Namespace(state=args.state,
                    registry=str(root / 'registry'), action='admit'))
            except module.DestinationExistsError:
                pass
            else:
                raise AssertionError('changed inherited format was adopted for resume: ' + field)
        partial.unlink()
    else:
        assert [f['format_id'] for f in frozen['formats']] == ['v', 'VOF-audio_0-français']
    # The full contract stays hermetic without the optional yt-dlp package.
    # When available, also execute its real template/format processing without
    # transfer, network access, postprocessing or cache writes.
    try:
        from yt_dlp import YoutubeDL
    except ImportError:
        print('Optional real yt-dlp replay check unavailable; engine/helper contract checked.')
    else:
        options = dict(quiet=True, simulate=True, skip_download=True, cachedir=False,
                       format='bv*+ba/b', merge_output_format='mkv', outtmpl=template)
        with YoutubeDL(options) as downloader:
            replayed = downloader.process_ie_result(copy.deepcopy(frozen), download=True)
        assert replayed['requested_downloads'][0]['filename'] == planned, 'real replay escaped the admitted name'
        if label == 'live':
            with YoutubeDL({**options, 'outtmpl': original_template}) as downloader:
                unbound = downloader.process_ie_result(copy.deepcopy(frozen), download=True)
            assert unbound['requested_downloads'][0]['filename'] != planned, 'live naming negative control was not discriminating'
print('Frozen direct/native replay and inherited-format contract passed.')
PY_FROZEN_REPLAY
}

test_resource_activation_signal_handoff() {
    new_case 'resource-activation-signal'
    python3 -I -B - "${PROJECT_DIR}/src" "${CASE_ROOT}" <<'PY_RESOURCE_SIGNAL'
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time

project, root = map(Path, sys.argv[1:])
engine_source = (project / 'download-video.sh').read_text().rsplit('main "$@"', 1)[0]
gui_source = (project / 'download-video-gui.sh').read_text().rsplit('main "$@"', 1)[0]
gui_source += (project / 'private-process-signals.sh').read_text()
events = []


def marked_workers(marker, failure=None):
    """Observe readable environments only. Unrelated processes may be private."""
    for name in os.listdir('/proc'):
        if not name.isdecimal():
            continue
        entry = Path('/proc') / name
        try:
            matches = marker in (entry / 'environ').read_bytes().split(b'\0')
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        except OSError as error:
            if failure is None:
                raise
            failure.add_note(f'worker {entry.name} inspection failed: {error}')
            continue
        if matches:
            yield entry


def rescue_workers(marker, failure):
    """Recheck the private marker after binding the signal to the process."""
    for entry in marked_workers(marker, failure):
        try:
            descriptor = os.pidfd_open(int(entry.name))
            try:
                if marker in (entry / 'environ').read_bytes().split(b'\0'):
                    signal.pidfd_send_signal(descriptor, signal.SIGKILL)
            finally:
                os.close(descriptor)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as error:
            failure.add_note(f'worker {entry.name} rescue failed: {error}')


for phase in ('before-activation', 'after-activation'):
    case = root / phase
    case.mkdir(mode=0o700)
    for name in ('output', 'private', 'registry'):
        (case / name).mkdir(mode=0o700)
    output = case / 'output'
    plan = {'id': 'fixture', 'extractor_key': 'Generic', 'requested_downloads': [{
        'filename': str(output / 'fixture.mp4'), 'format_id': 'av', 'ext': 'mp4',
        'protocol': 'http', 'url': 'http://example.invalid/media'}]}
    (case / 'private/plan.json').write_text(json.dumps(plan))
    (case / 'private/request').write_text('http://example.invalid/request\n')
    helper = case / 'helper.py'
    helper.write_text('''import importlib.util, json, os, signal, sys, time
from pathlib import Path
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('helper', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
case = Path(sys.argv[2]); phase = sys.argv[3]
sys.argv = [sys.argv[1], *sys.argv[4:]]
real_replace = m.os.replace
def replace(source, target, *args, **kwargs):
    admission = ('admit' in sys.argv and str(target).endswith('.resume.json'))
    if not admission or phase == 'after-activation':
        result = real_replace(source, target, *args, **kwargs)
    if admission:
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
        (case / 'ready').write_text(str(os.getpid()))
        while True:
            signal.pause()
    return result
m.os.replace = replace
raise SystemExit(m.main())
''')
    # Keep the command interface real; instrumentation only gates its atomic
    # replacement. The signal comes from the actual GUI worker-group path.
    shim = case / 'helper-shim.py'
    shim.write_text('import os,sys\nos.execv(sys.executable, [sys.executable, ' +
                    repr(str(helper)) + ', ' + repr(str(project / 'private-aria2-plan.py')) +
                    ', ' + repr(str(case)) + ', ' + repr(phase) + ', *sys.argv[1:]])\n')
    engine = case / 'engine.sh'
    engine.write_text(engine_source + '\n' + f'''
PRIVATE_ARIA2_HELPER={shlex.quote(str(shim))}
PRIVATE_ARIA2_METADATA={shlex.quote(str(case / 'private'))}
PRIVATE_ARIA2_PLAN="${{PRIVATE_ARIA2_METADATA}}/plan.json"
YTDLP_BATCH_FILE_TMP="${{PRIVATE_ARIA2_METADATA}}/request"
get_path_identity YTDLP_BATCH_PARENT_IDENTITY "${{YTDLP_BATCH_FILE_TMP%/*}}" directory
get_path_identity YTDLP_BATCH_FILE_IDENTITY "${{YTDLP_BATCH_FILE_TMP}}" regular-file
OUTPUT_DIR={shlex.quote(str(output))}
FINAL_OUTPUT_DIR=${{OUTPUT_DIR}}
FINAL_OUTPUT_IDENTITY=$(stat -c '%d:%i' -- "${{OUTPUT_DIR}}")
MODE=video
YOUTUBE_HLS_FIREFOX=false
YT_DLP_OPTIONS=()
resolve_lock_root() {{ printf -v "${{1:-OUTPUT_LOCK_ROOT}}" '%s' {shlex.quote(str(case / 'registry'))}; }}
resolve_coordination_roots() {{
    RESOURCE_LOCK_ROOT={shlex.quote(str(case / 'registry'))}
    RESOURCE_LOCK_ROOTS=("${{RESOURCE_LOCK_ROOT}}")
    RESOURCE_REGISTRY_OPTIONS=()
}}
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
acquire_output_lock "${{OUTPUT_DIR}}"
acquire_resource_reservations
exit 91
''')
    gui = case / 'gui.sh'
    token = os.urandom(24).hex()
    gui.write_text(gui_source + '\n' + f'''
PGID_FILE={shlex.quote(str(case / 'pgid'))}
LOG_FILE={shlex.quote(str(case / 'engine.log'))}
WORKER_IDENTITY_TOKEN={shlex.quote(token)}
COMMAND=(bash {shlex.quote(str(engine))})
start_download_worker
IFS= read -r action
[[ ${{action}} == cancel ]] || exit 92
signal_worker_tree TERM
status=0
wait "${{WORKER_PID}}" || status=$?
exit "${{status}}"
''')
    marker = ('YTDLP_ARIA2_GUI_WORKER_TOKEN=' + token).encode('ascii')
    process = subprocess.Popen(['bash', str(gui)], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    before = {'status': None, 'live': None, 'records': None}
    try:
        deadline = time.monotonic() + 5
        while not (case / 'ready').exists():
            assert process.poll() is None, ('GUI exited before admission barrier', process.returncode)
            assert time.monotonic() < deadline, 'activation barrier was not reached'
            time.sleep(.01)
        events.append((time.monotonic_ns(), phase, 'activation-barrier'))
        events.append((time.monotonic_ns(), phase, 'gui-cancel-request'))
        stdout, stderr = process.communicate(b'cancel\n', timeout=8)
        events.append((time.monotonic_ns(), phase, 'gui-exited'))
        before['status'] = process.returncode
        live = [entry.name for entry in marked_workers(marker)]
        before['live'] = live
        assert process.returncode == 143, (phase, process.returncode, stdout, stderr)
        assert not live, ('live admission consumers before rescue', live)
        records = [json.loads(p.read_text()) for p in (case / 'registry').glob('resources-*/*.resume.json')]
        before['records'] = records
        (case / 'before-rescue.json').write_text(json.dumps(before))
        assert all(not item['active'] for item in records), 'GUI cancellation left an active admission checkpoint'
        assert not list(output.iterdir()), 'admission unexpectedly modified media'
        # Exercise actual new admission, not merely absence of a live process.
        retry = case / 'retry'
        retry.mkdir(mode=0o700)
        info = output.stat()
        state = retry / 'resources.json'
        common = [sys.executable, str(project / 'private-aria2-plan.py')]
        request = retry / 'request'
        request.write_text('http://example.invalid/request\n')
        subprocess.run([*common, 'resource-plan', '--plan', str(case / 'private/plan.json'),
            '--state', str(state), '--url-file', str(request), '--mode', 'video',
            '--output-dir', str(output), '--final-output-dir', str(output),
            '--final-output-identity', f'{info.st_dev}:{info.st_ino}'], check=True,
            stdout=subprocess.PIPE)
        subprocess.run([*common, 'resource-state', '--action', 'admit', '--state', str(state),
                        '--registry', str(case / 'registry')], check=True)
        subprocess.run([*common, 'resource-state', '--action', 'save', '--state', str(state),
                        '--registry', str(case / 'registry')], check=True)
        events.append((time.monotonic_ns(), phase, 'new-admission-succeeded'))
    except BaseException as failure:
        # A reaped GUI can leave its worker alive. Journal errors must not
        # prevent rescue, nor can a successful rescue change the verdict.
        try:
            before['status'] = process.poll()
            if before['live'] is None:
                before['live'] = [entry.name for entry in marked_workers(marker)]
            (case / 'before-rescue.json').write_text(json.dumps(before))
        except OSError as error:
            failure.add_note(f'before-rescue observation failed: {error}')
        try:
            if process.poll() is None:
                process.terminate()
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=2)
        except (OSError, subprocess.TimeoutExpired) as error:
            failure.add_note(f'GUI rescue failed: {error}')
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is None:
                failure.add_note('a requested GUI pipe was not created')
                continue
            try:
                stream.close()
            except OSError as error:
                failure.add_note(f'GUI pipe close failed: {error}')
        try:
            rescue_workers(marker, failure)
        except OSError as error:
            failure.add_note(f'worker rescue failed: {error}')
        remaining = None
        try:
            deadline = time.monotonic() + 2
            while remaining := [entry.name for entry in marked_workers(marker)]:
                if time.monotonic() >= deadline:
                    failure.add_note(f'live admission consumers after rescue: {remaining}')
                    break
                time.sleep(.01)
        except OSError as error:
            remaining = None
            failure.add_note(f'after-rescue observation failed: {error}')
        try:
            events.append((time.monotonic_ns(), phase, 'after-rescue', process.poll(), remaining))
            (root / 'events.json').write_text(json.dumps(events))
        except OSError as error:
            failure.add_note(f'event recording failed: {error}')
        raise
    (root / 'events.json').write_text(json.dumps(events))
print('GUI admission signal handoff before/after activation passed.')
PY_RESOURCE_SIGNAL
}

test_resource_reservations_and_resume() {
    new_case 'resource-reservations'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_RESOURCES'
import argparse
import contextlib
import errno
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('resources', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = Path(sys.argv[2])
output = root / 'output'
registry = root / 'registry'
registry.mkdir(mode=0o700)
alias = root / 'alias'
alias.symlink_to(output, target_is_directory=True)
sequence = 0

def plan(name, request='one', directory=output, formats=None, mode='video', *,
         identity=None, download_identity=None, media_url='https://example.invalid/media?signature=one',
         final_directory=None):
    global sequence
    sequence += 1
    private = root / str(sequence)
    private.mkdir(mode=0o700)
    source = private / 'plan.json'
    url = private / 'request'
    url.write_text('https://example.invalid/' + request)
    if identity is None:
        identity = {'id': 'fixture-media', 'extractor': 'generic', 'extractor_key': 'Generic'}
    source.write_text(json.dumps({**identity, 'webpage_url': 'https://example.invalid/reextract',
        'requested_downloads': [{'filename': str(directory / name),
            'format_id': 'av', 'ext': Path(name).suffix[1:], 'protocol': 'http',
            'url': media_url, **(download_identity or {}),
            **({'requested_formats': formats} if formats else {})}]}))
    final = directory if final_directory is None else final_directory
    info = final.stat()
    args = argparse.Namespace(output_dir=str(directory), final_output_dir=str(final),
        final_output_identity=f'{info.st_dev}:{info.st_ino}', plan=str(source),
        state=str(private / 'resources.json'), url_file=str(url), mode=mode, hls=False)
    with tempfile.TemporaryFile() as captured, contextlib.redirect_stdout(captured):
        module.resource_plan(args)
        captured.seek(0)
        records = captured.read().decode('ascii')
    frozen = json.loads((private / 'transfer-plan.json').read_text())
    assert 'webpage_url' not in frozen, 'replay can reextract outside its plan'
    return args, [line.split() for line in records.splitlines()]

def acquire(keys):
    opened = []
    conflict = None
    try:
        for mode, key in keys:
            fd = os.open(registry / (key + '.lock'), os.O_CREAT | os.O_RDWR, 0o600)
            opened.append(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_SH if mode == 'shared' else fcntl.LOCK_EX))
            except BlockingIOError as error:
                if error.errno == errno.EWOULDBLOCK:
                    conflict = error
                raise
        return opened
    except BaseException as error:
        release(opened, primary=error)
        if error is conflict:
            return None
        raise

def release(opened, *, primary=None):
    # Finish every owned close before raising. Busy is a normal outcome only
    # when release itself completed successfully.
    failed = False
    for fd in opened:
        try:
            os.close(fd)
        except OSError as error:
            failed = True
            if primary is None:
                primary = error
            else:
                number = error.errno if type(error.errno) is int else 'unknown'
                primary.add_note(f'Reservation close failed (errno={number}).')
    if failed:
        raise primary

def state(args, action):
    return module.resource_state(argparse.Namespace(state=args.state, registry=str(registry), action=action))

def rejected(error, function, *arguments, diagnostic_id=None):
    try:
        function(*arguments)
    except error as failure:
        if diagnostic_id is not None:
            assert failure.diagnostic_id == diagnostic_id, f'expected [{diagnostic_id}] from the rejected operation'
        return
    raise AssertionError(f'{error.__name__} was not raised')

# Equal paths, aliases, Unicode normalization/case, different URLs, and an
# overlapping component with a different final basename all exclude each other.
for left, right in [('Film.mp4', 'Film.webm'), ('café.mp4', 'CAFE\u0301.webm'),
                    ('Ａudio.mp4', 'audio.webm'),
                    ('a.mkv', 'a.f137.webm'), ('x % $.mp4', 'x % $.webm')]:
    _, keys = plan(left)
    first = acquire(keys)
    assert first is not None
    _, keys2 = plan(right, 'other-url', alias)
    assert acquire(keys2) is None, (left, right)
    independent, independent_keys = plan('independent.mp4')
    other = acquire(independent_keys)
    assert other is not None
    release(other)
    release(first)
    next_owner = acquire(keys2)
    assert next_owner is not None
    release(next_owner)

# Only literal basenames become paths. A normalized alias can start with
# dots or contain a slash even when the literal component contains neither.
for stem, normalized in [('… et la suite', '... et la suite'), ('…', '...'),
                         ('Chanson／Artiste', 'chanson/artiste'), ('Prix ℅ Dupont', 'prix c/o dupont'),
                         ('.cache', '.cache'), ('La suite…', 'la suite...')]:
    title = stem + ' [abc123]'
    owner, locks = plan(title + '.mp4')
    record = json.loads(Path(owner.state).read_text())
    assert record['family'] == normalized + ' [abc123]'
    assert record['final_name'] == title + '.mkv'
    assert len(locks) == len({key for _, key in locks})
    if stem == '…':
        # The normalized dots have two nonempty ancestors. Keep the exact key before sorting.
        info = output.stat()
        identity = (info.st_dev, info.st_ino)
        expected = [[mode, hashlib.sha256(f'{identity}\0{prefix}'.encode()).hexdigest()]
                    for mode, prefix in [('shared', '.'), ('shared', '..'), ('exclusive', '... [abc123]')]]
        assert record['key'] == expected[-1][1]
        assert locks == sorted(expected, key=lambda item: item[1])
    if stem == '.cache':
        assert len(locks) == 1 and locks[0][0] == 'exclusive'
    held = acquire(locks)
    assert held is not None
    try:
        _, child_keys = plan(title + '.f137.webm', 'second')
        assert acquire(child_keys) is None
        state(owner, 'admit')
        owner.ownership = owner.state
        assert module.native_final_template(owner).endswith('/' + title + '.%(ext)s')
        partial = output / (title + '.mp4.part')
        partial.write_bytes(b'own transfer')
        state(owner, 'save')
        retry, same_keys = plan(title + '.mp4')
        assert same_keys == locks
        state(retry, 'admit')
        assert partial.name in json.loads(Path(retry.state).read_text())['owned']
        state(retry, 'save')
        partial.write_bytes(b'changed elsewhere')
        refused, _ = plan(title + '.mp4')
        rejected(module.DestinationExistsError, state, refused, 'admit', diagnostic_id='DESTINATION_EXISTS')
        assert partial.read_bytes() == b'changed elsewhere'
    finally:
        release(held)

# Compatibility equivalents still contend for the same lock.
for left, right in [('… test.mp4', '... test.webm'), ('A／B.mp4', 'a／b.webm'),
                    ('Prix ℅ Dupont.mp4', 'Prix c／o Dupont.webm')]:
    _, first_keys = plan(left)
    _, second_keys = plan(right)
    assert first_keys == second_keys

# Admission budgets are UTF-8 bytes, including the 24-byte fragment/metadata
# reserve. Only the filesystem limit is controlled; planning, component names,
# private output and the frozen replay use the production implementations.
with patch.object(module.os, 'pathconf', return_value=255):
    for identifier in ('x' * 220, 'é' * 110, '日' * 73 + 'x', '𐐀' * 55):
        component = 'short.f' + identifier + '.mp4'
        assert len(component.encode('utf-8')) == 231
        accepted, _ = plan('short.mkv', formats=[{'format_id': identifier, 'ext': 'mp4'}])
        replay = json.loads(Path(accepted.state).with_name('transfer-plan.json').read_text())
        assert replay['formats'][0]['format_id'] == identifier, 'format ID was rewritten'
        assert module.component_destination(output / 'short.mkv', replay['formats'][0]) == output / component, 'derived component ID was rewritten'
        for suffix, expected_bytes in (('x', 232), ('é', 233)):
            oversized = identifier + suffix
            assert len(('short.f' + oversized + '.mp4').encode('utf-8')) == expected_bytes
            try:
                plan('short.mkv', formats=[{'format_id': oversized, 'ext': 'mp4'}])
            except module.PlanError as exc:
                assert 'too long' in str(exc), 'oversized component failed for an unrelated reason'
            else:
                raise AssertionError('UTF-8 component exceeding the reserved byte budget was admitted')
            private = root / str(sequence)
            assert not (private / 'resources.json').exists()
            assert not (private / 'transfer-plan.json').exists()

# Reservation aliases may normalize, but selected IDs and filenames remain
# literal. Component processing stays private when the final directory has
# permissive modes. Real-tools tests separately qualify actual media assembly.
local = root / 'Unicode processing'
local.mkdir(mode=0o700)
shared = root / 'Shared destination é 日本語'
shared.mkdir(mode=0o777)
shared.chmod(0o777)
assert shared.stat().st_mode & 0o777 == 0o777
identifiers = ['VOF-audio_0-français', 'Ａudio:日本語']
literal, _ = plan('ARTE français 日本語.mkv', directory=local, final_directory=shared,
    formats=[{'format_id': identifier, 'ext': 'mp4', 'protocol': 'http',
              'url': 'http://example.invalid/synthetic'} for identifier in identifiers])
private = Path(literal.state).parent
staging = local / '.unicode-components'
staging.mkdir(mode=0o700)
components = [local / 'ARTE français 日本語.fVOF-audio_0-français.mp4',
              local / 'ARTE français 日本語.fＡudio:日本語.mp4']
build_args = argparse.Namespace(plan=literal.plan, output_dir=str(local),
    staging_dir=str(staging), private_dir=str(private), aria2_input=str(private / 'input'),
    manifest=str(private / 'manifest.json'), allow_https_direct=False,
    final_output_dir=str(shared), final_output_identity=literal.final_output_identity,
    final_extension='mkv')


def refuse_lookup_failure(target, operation, *operands):
    failure = OSError(errno.EIO, 'synthetic directory entry inspection failure')

    def intercept(original):
        def inspect(path, *args, **kwargs):
            if not isinstance(path, int) and Path(os.fsdecode(path)) == target:
                raise failure
            return original(path, *args, **kwargs)
        return inspect

    with patch.object(os, 'stat', intercept(os.stat)), patch.object(os, 'lstat', intercept(os.lstat)):
        try:
            operation(*operands)
        except OSError as exc:
            if exc is not failure:
                raise
        else:
            raise AssertionError(f'{operation.__name__} ignored failed lookup of {target.name}')


record = private / 'untrusted.json'
record.write_bytes(b'preserve this record')
record.chmod(0o644)
before_record = record.lstat()
refuse_lookup_failure(record, module.replace_private_json, record, {})
assert os.path.samestat(record.lstat(), before_record) and record.read_bytes() == b'preserve this record'
for entry in (components[-1], private / 'input', private / 'manifest.json'):
    refuse_lookup_failure(entry, module.build_plan, build_args)
    assert {'input', 'manifest.json'}.isdisjoint(os.listdir(private))
refuse_lookup_failure(components[-1], module.native_final_template, literal)
with tempfile.TemporaryFile('w+', encoding='cp037') as receipt, contextlib.redirect_stdout(receipt):
    assert module.build_plan(build_args) == 0
    receipt.seek(0)
    assert receipt.buffer.read() == b'transfer_count=2\n', 'build summary bytes'
manifest = json.loads((private / 'manifest.json').read_text())
assert [item['destination'] for item in manifest['items']] == [str(path) for path in components], 'component ID was normalized or case-folded'
replay = json.loads((private / 'transfer-plan.json').read_text())
assert [item['format_id'] for item in replay['formats']] == identifiers
component_payloads = [b'audio fixture', b'video fixture']
for index, payload in enumerate(component_payloads):
    (staging / f'item-{index:03d}.download').write_bytes(payload)
commit_args = argparse.Namespace(manifest=str(private / 'manifest.json'))
with patch.object(module, 'publish_without_overwrite', side_effect=AssertionError('premature publication')):
    refuse_lookup_failure(components[-1], module.commit_plan, commit_args)
with tempfile.TemporaryFile('w+', encoding='cp037') as receipt, contextlib.redirect_stdout(receipt):
    assert module.commit_plan(commit_args) == 0
    receipt.seek(0)
    assert receipt.buffer.read() == b'published_count=2\n', 'commit summary bytes'
assert [path.read_bytes() for path in components] == component_payloads
assert not list(staging.iterdir()) and not list(shared.iterdir())

def file_snapshot(path):
    info = path.stat()
    return path.read_bytes(), (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

def publish(arguments):
    stderr = io.StringIO()
    with tempfile.TemporaryFile('w+', encoding='utf-8') as stdout, patch.object(sys, 'argv', arguments), \
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        status = module.main()
        stdout.seek(0)
        return status, stdout.buffer.read(), stderr.getvalue()

assembled = local / 'ARTE français 日本語.mkv'
assembled.write_bytes(b'assembled fixture\n' + b'|'.join(path.read_bytes() for path in components))
source_before = file_snapshot(assembled)
witness = shared / 'Existing user media'
witness.write_bytes(b'preserve this unrelated media')
witness_before = file_snapshot(witness)
info = assembled.stat()
publish_arguments = [sys.argv[1], 'publish-media', '--source', str(assembled),
    '--source-identity', f'{info.st_dev}:{info.st_ino}', '--output-dir', str(shared),
    '--output-identity', literal.final_output_identity]
final_media = shared / 'ARTE français 日本語.mkv'
result = subprocess.run([sys.executable, '-B', *publish_arguments], timeout=10,
                        capture_output=True, env=dict(os.environ, PYTHONIOENCODING='ascii:ignore'))
assert result.returncode == 0 and result.stderr == b'', (result.returncode, result.stderr)
assert result.stdout == os.fsencode(final_media) + b'\n', 'publication lost filesystem bytes'
assert final_media.read_bytes() == source_before[0]
assert file_snapshot(assembled) == source_before and file_snapshot(witness) == witness_before
final_before = file_snapshot(final_media)
assembled.write_bytes(b'a different assembled media must not replace the first')
source_before = file_snapshot(assembled)
status, stdout, stderr = publish(publish_arguments)
assert status == 1 and not stdout, (status, stdout, stderr)
assert file_snapshot(final_media) == final_before, 'Unicode collision replaced the published media'
assert file_snapshot(assembled) == source_before and file_snapshot(witness) == witness_before
assert set(shared.iterdir()) == {final_media, witness}
assert [path.read_bytes() for path in components] == component_payloads
no_receipt = root / 'missing receipt'
no_receipt.mkdir(mode=0o700)
folder = no_receipt.stat()
with open('/dev/full', 'wb', buffering=0) as sink:
    failed = subprocess.run([sys.executable, '-B', *publish_arguments[:-4],
                             '--output-dir', no_receipt, '--output-identity', f'{folder.st_dev}:{folder.st_ino}'],
                            stdout=sink, stderr=subprocess.PIPE, timeout=10,
                            env=dict(os.environ, PYTHONUNBUFFERED='0', PYTHONIOENCODING='utf-8'))
assert failed.returncode == 70 and b'[PUB_UNCERTAIN]' in failed.stderr, (failed.returncode, failed.stderr)
assert b'stage=result-record' in failed.stderr and b'errno=28' in failed.stderr
assert failed.stderr.splitlines()[1] == b'Cause: The helper could not write the result to standard output.'
assert b'Action: Inspect the destination and local recovery files' in failed.stderr
assert b'A destination result may already exist' in failed.stderr and os.fsencode(assembled.name) not in failed.stderr
assert list(no_receipt.iterdir()) == [no_receipt / assembled.name]
assert (no_receipt / assembled.name).read_bytes() == source_before[0]
assert file_snapshot(assembled) == source_before and file_snapshot(final_media) == final_before
staging.rmdir()

def check_component_budget(name_limit):
    overhead = len('boundary.f.mp4'.encode('utf-8'))
    identifier_bytes = name_limit - 24 - overhead
    assert identifier_bytes > 0, 'filesystem cannot hold the component test and its suffix reserve'
    identifier = 'é' * (identifier_bytes // 2) + 'x' * (identifier_bytes % 2)
    component = 'boundary.f' + identifier + '.mp4'
    assert len(component.encode('utf-8')) + 24 == name_limit
    accepted, _ = plan('boundary.mkv', directory=local, final_directory=shared,
                      formats=[{'format_id': identifier, 'ext': 'mp4'}])
    replay = json.loads(Path(accepted.state).with_name('transfer-plan.json').read_text())
    assert replay['formats'][0]['format_id'] == identifier
    try:
        plan('boundary.mkv', directory=local, final_directory=shared,
             formats=[{'format_id': identifier + 'x', 'ext': 'mp4'}])
    except module.PlanError as exc:
        assert 'too long' in str(exc), 'component budget failed for an unrelated reason'
    else:
        raise AssertionError('component exceeded the smaller processing/final byte budget')
    private = root / str(sequence)
    assert not (private / 'resources.json').exists()
    assert not (private / 'transfer-plan.json').exists()

# First exercise the real filesystem limits, with no patched observation.
processing_limit = os.pathconf(local, 'PC_NAME_MAX')
final_limit = os.pathconf(shared, 'PC_NAME_MAX')
check_component_budget(min(processing_limit, final_limit))
print(f'Real PC_NAME_MAX component boundary passed: processing={processing_limit}, final={final_limit}.')

# Each side must constrain admission independently, even without a second mount.
for processing_limit, final_limit in ((255, 254), (254, 255)):
    limits = {local.resolve(): processing_limit, shared.resolve(): final_limit}

    def controlled_name_limit(path, option):
        assert option == 'PC_NAME_MAX'
        return limits[Path(path).resolve()]

    with patch.object(module.os, 'pathconf', side_effect=controlled_name_limit):
        check_component_budget(254)

args, _ = plan('resume.mp4')
part = output / 'resume.mp4.part'
part.write_bytes(b'ambiguous legacy state')
# On relatime a stale access time exposes a read even within the same second.
os.utime(part, ns=(0, part.stat().st_mtime_ns))
before = part.lstat()
rejected(module.DestinationExistsError, state, args, 'admit')
# Snapshot before our own read can update atime on a relatime mount.
after = part.lstat()
assert after == before, 'admission changed the unowned partial file metadata'
assert (after.st_atime_ns, after.st_mtime_ns, after.st_ctime_ns) == (
    before.st_atime_ns, before.st_mtime_ns, before.st_ctime_ns
), 'admission changed the unowned partial file timestamps'
assert part.read_bytes() == b'ambiguous legacy state', 'admission changed the unowned partial file contents'
part.unlink()
state(args, 'admit')
part.write_bytes(b'owned partial transfer')
# An uncertain stop cannot release protection, even when no FD survives.
same, _ = plan('resume.mp4')
rejected(module.ResourceBusyError, state, same, 'admit')
records = list(registry.rglob(module.resource_record_name(json.loads(Path(args.state).read_text()))))
assert len(records) == 1, 'admitted resource checkpoint is not unique'
record = records[0]
active_record = record.read_bytes()
# Cleanup was prudently registered before attempted admission. It must neither
# release somebody else's active record nor invent ownership after a refusal.
state(same, 'save')
assert record.read_bytes() == active_record, 'failed admission cleared another transaction'
overlap, _ = plan('resume.mp4.f137.mp4')
rejected(module.ResourceBusyError, state, overlap, 'admit')
state(args, 'save')
state(same, 'admit')
state(same, 'save')
foreign_request, _ = plan('resume.mp4', 'different-request')
rejected(module.DestinationExistsError, state, foreign_request, 'admit')
passive_record = record.read_bytes()
state(foreign_request, 'save')
assert record.read_bytes() == passive_record, 'failed admission adopted foreign resources'
with part.open('r+b') as handle:
    handle.write(b'foreign modification')
changed, _ = plan('resume.mp4')
rejected(module.DestinationExistsError, state, changed, 'admit')

# A late native collision must never become resume authority during cleanup.
# Both historical registries receive the same transaction and must remain safe.
second_registry = root / 'registry-second'
second_registry.mkdir(mode=0o700)
for name, foreign_name in (('late-native.mp4', 'late-native.mp4'),
                           ('late-final.mp4', 'late-final.mkv'),
                           ('late-component.mp4', 'late-component.f1.mp4.part'),
                           ('late-caption.mp4', 'late-caption.fr.srt')):
    owner, _ = plan(name)
    def both(action):
        return module.resource_state(argparse.Namespace(
            state=owner.state, registry=[str(registry), str(second_registry)], action=action))
    both('admit')
    foreign = output / foreign_name
    foreign.write_bytes(b'foreign media must survive')
    before = file_snapshot(foreign)
    preflight = argparse.Namespace(plan=owner.plan, output_dir=str(output),
        final_output_dir=str(output), final_output_identity=owner.final_output_identity,
        mode='video', ownership=owner.state)
    if name == 'late-final.mp4':
        original_state = Path(owner.state).read_bytes()
        altered = json.loads(original_state)
        altered["final_name"] = "late-final.other.mkv"
        Path(owner.state).write_text(json.dumps(altered))
        rejected(module.PlanError, module.check_native_final, preflight, diagnostic_id="PLAN_INVALID")
        assert json.loads(Path(owner.state).read_bytes())["binding"] is None
        assert file_snapshot(foreign) == before
        Path(owner.state).write_bytes(original_state)
    if foreign_name == name:
        # The native preflight must reject malformed resume authority while
        # retaining the foreign file and the transaction's revoked binding.
        original_state = Path(owner.state).read_bytes()
        Path(owner.state).write_text("[]")
        rejected(module.PlanError, module.check_native_final, preflight, diagnostic_id="PLAN_INVALID")
        assert file_snapshot(foreign) == before
        for key, value in (("owned", None), ("owned", []), ("owned", "invalid"),
                           ("final_name", "sub/file.mkv"), ("final_name", "unrelated.mkv")):
            malformed = json.loads(original_state)
            malformed[key] = value
            Path(owner.state).write_text(json.dumps(malformed))
            rejected(module.PlanError, module.check_native_final, preflight, diagnostic_id="PLAN_INVALID")
            assert json.loads(Path(owner.state).read_text())["binding"] is None
            assert file_snapshot(foreign) == before
        Path(owner.state).write_bytes(original_state)
    rejected(module.DestinationExistsError, module.check_native_final, preflight, diagnostic_id="DESTINATION_EXISTS")
    assert file_snapshot(foreign) == before
    both('save')
    for request in ('one', 'different-request'):
        for retry_registry in (registry, second_registry):
            retry, _ = plan(name, request)
            retry_args = argparse.Namespace(state=retry.state, registry=str(retry_registry), action='admit')
            rejected(module.DestinationExistsError, module.resource_state, retry_args)
            assert file_snapshot(foreign) == before
    foreign.unlink()

# Revocation precedes collision inspection, including an interrupted helper.
interrupted, _ = plan('interrupted-native.mp4')
state(interrupted, 'admit')
foreign = output / 'interrupted-native.mp4'
foreign.write_bytes(b'preserve on interruption')
preflight = argparse.Namespace(plan=interrupted.plan, output_dir=str(output),
    final_output_dir=str(output), final_output_identity=interrupted.final_output_identity,
    mode='video', ownership=interrupted.state)
with patch.object(module, 'native_final_template', side_effect=KeyboardInterrupt):
    rejected(KeyboardInterrupt, module.check_native_final, preflight)
assert json.loads(Path(interrupted.state).read_text())['binding'] is None
state(interrupted, 'save')
retry, _ = plan('interrupted-native.mp4')
rejected(module.DestinationExistsError, state, retry, 'admit')
assert foreign.read_bytes() == b'preserve on interruption'
foreign.unlink()

# Successful preflight restores authority for a legitimate interrupted transfer.
legitimate, _ = plan('legitimate-été.mp4')
state(legitimate, 'admit')
command = [sys.executable, '-B', sys.argv[1], 'check-native-final', '--plan', legitimate.plan,
           '--output-dir', str(output), '--final-output-dir', str(output),
           '--final-output-identity', legitimate.final_output_identity, '--mode', 'video']
for encoding, options in [('ascii:ignore', ['--ownership', legitimate.state]), ('utf-16', [])]:
    result = subprocess.run([*command, *options], env=dict(os.environ, PYTHONIOENCODING=encoding),
                            capture_output=True, timeout=10)
    assert (result.returncode, result.stderr) == (0, b''), (encoding, result.returncode)
    assert result.stdout == os.fsencode(output / 'legitimate-été.%(ext)s') + b'\n', encoding
assert json.loads(Path(legitimate.state).read_text())['binding'] is not None
partial = output / 'legitimate-été.mp4.part'
partial.write_bytes(b'legitimate partial')
# Distinguish the saved modification time from the inode change time.
os.utime(partial, ns=(0, 1_000_000_000))
state(legitimate, 'save')
retry, _ = plan('legitimate-été.mp4')
state(retry, 'admit')
state(retry, 'save')
content, metadata = file_snapshot(partial)
assert content == b'legitimate partial'
assert json.loads(Path(retry.state).read_text())['owned'] == {partial.name: list(metadata)}

# Full media IDs can differ beyond the output template's 64-byte truncation.
# The same request, filename and formats must not adopt another media's bytes.
prefix = 'i' * 64
identity = {'id': prefix + '-first', 'extractor': 'generic', 'extractor_key': 'Generic'}
name = f'identity [{prefix}].mp4'
owner, _ = plan(name, identity=identity)
state(owner, 'admit')
partial = output / (name + '.part')
partial.write_bytes(b'partial bytes belonging only to the first media')
before = partial.stat()
state(owner, 'save')
for field, value in (('id', prefix + '-second'), ('extractor', 'other'), ('extractor_key', 'Other')):
    changed_identity = {**identity, field: value}
    for metadata in ({'identity': changed_identity},
                     {'identity': identity, 'download_identity': {field: value}}):
        candidate, _ = plan(name, **metadata)
        rejected(module.DestinationExistsError, state, candidate, 'admit')
assert partial.read_bytes() == b'partial bytes belonging only to the first media'
after = partial.stat()
assert (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (
    after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)

# Moving inherited identity to the download and refreshing a signed transfer URL
# does not change the media. The unchanged owned partial remains resumable.
refreshed, _ = plan(name, identity={}, download_identity=identity,
                    media_url='https://example.invalid/media?signature=refreshed')
state(refreshed, 'admit')
state(refreshed, 'save')

# Either extractor identity field is sufficient when the other is unavailable.
for field in ('extractor', 'extractor_key'):
    available = {'id': identity['id'], field: identity[field]}
    available_name = f'available-{field}.mp4'
    owner, _ = plan(available_name, identity=available)
    state(owner, 'admit')
    (output / (available_name + '.part')).write_bytes(b'owned with one extractor identity')
    state(owner, 'save')
    retry, _ = plan(available_name, identity=available,
                    media_url='https://example.invalid/media?signature=refreshed')
    state(retry, 'admit')
    state(retry, 'save')

# Missing/malformed identity permits a fresh transfer, never a later adoption.
for index, metadata in enumerate((
        {'identity': {}},
        {'identity': {'id': 'only-id'}},
        {'identity': {'extractor_key': 'Generic'}},
        {'identity': {**identity, 'id': ''}},
        {'identity': {**identity, 'id': 123}},
        {'identity': {**identity, 'extractor_key': []}},
        {'identity': identity, 'download_identity': {'id': None}})):
    missing_name = f'missing-identity-{index}.mp4'
    unidentified, _ = plan(missing_name, **metadata)
    state(unidentified, 'admit')
    missing_partial = output / (missing_name + '.part')
    missing_partial.write_bytes(b'partial without a stable extracted identity')
    state(unidentified, 'save')
    retry, _ = plan(missing_name, **metadata)
    rejected(module.DestinationExistsError, state, retry, 'admit')
    assert missing_partial.read_bytes() == b'partial without a stable extracted identity'

# Final and native entries remain passive user data; they are not lock errors.
for extension in ('mkv', 'mp4', 'webm'):
    witness = output / ('external.' + extension)
    witness.write_bytes(b'another media')
    before = witness.stat()
    candidate, _ = plan('external.' + ('mp4' if extension == 'mkv' else extension))
    rejected(module.DestinationExistsError, state, candidate, 'admit')
    assert witness.stat() == before and witness.read_bytes() == b'another media'
    witness.unlink()
rejected(module.PlanError, plan, 'x' * 240 + '.mp4')
for unsafe_id in ('../escape', 'a/b', 'a\\b', 'a\nheader=value', 'a\r', 'a\t',
                  'a\0', '', None, 123, 'a b', 'a+b', 'a[0]', 'a\u202e',
                  'a\u200d', 'a\ufe0f', 'franc\u0327ais', 'a*b', 'a?b', 'a<b',
                  'a>b', 'a|b', 'a"b'):
    rejected(module.PlanError, plan, 'ordinary.mkv', 'one', output,
             [{'format_id': unsafe_id, 'ext': 'mp4'}])

# A malformed resource plan is a data refusal on both operations. Even a save
# with no active record must validate its input before creating a bucket.
subject, _ = plan("shape.mp4")
untrusted = Path(subject.state)
valid = json.loads(untrusted.read_bytes())
isolated_registry = root / "shape-registry"
isolated_registry.mkdir(mode=0o700)
for malformed in ([], {}, {**valid, "identity": [True, 1]}, {**valid, "final": 1},
                  {**valid, "family": None}, {**valid, "family": "."}, {**valid, "binding": []},
                  {**valid, "family": ""}, {**valid, "family": ".", "final_name": "."},
                  {**valid, "family": "..", "final_name": ".."},
                  {**valid, "family": "a/b", "final_name": "a/b.mkv"},
                  {**valid, "final_name": "sub/shape.mkv"}, {**valid, "final_name": "other.mkv"},
                  {**valid, "transaction": None}, {**valid, "key": "../invalid"}):
    untrusted.write_text(json.dumps(malformed))
    for action in ("admit", "save"):
        status, stdout, stderr = publish([sys.argv[1], "resource-state", "--state", subject.state,
            "--registry", str(isolated_registry), "--action", action])
        assert status == 65 and not stdout and "[PLAN_INVALID]" in stderr and "Traceback" not in stderr
        assert not list(isolated_registry.iterdir()), "invalid plan changed the registry"

# Upstream basenames remain private even on collisions observed by admission,
# early build or final commit. Observe real CLI statuses and unchanged inodes.
marker = 'PRIVATE_DESTINATION_TOKEN'
candidate, _ = plan(marker + '.mp4')
witness = output / (marker + '.mkv')
witness.write_bytes(b'existing private-name media')
before = file_snapshot(witness)
status, stdout, stderr = publish([sys.argv[1], 'resource-state', '--state', candidate.state,
    '--registry', str(registry), '--action', 'admit'])
assert status == 1 and not stdout and '[DESTINATION_EXISTS]' in stderr
assert 'final media destination already exists; refusing to overwrite it' in stderr
assert marker not in stderr and file_snapshot(witness) == before
witness.unlink()
witness = output / (marker + '.mp4')
witness.write_bytes(b'existing private-name component')
before = file_snapshot(witness)
private = Path(candidate.state).parent
staging = output / '.private-diagnostic-components'
staging.mkdir(mode=0o700)
build_arguments = [sys.argv[1], 'build', '--plan', candidate.plan, '--output-dir', str(output),
    '--staging-dir', str(staging), '--private-dir', str(private), '--aria2-input', str(private / 'input'),
    '--manifest', str(private / 'manifest.json'), '--allow-https-direct']
status, stdout, stderr = publish(build_arguments)
assert status == 1 and not stdout and '[DESTINATION_EXISTS]' in stderr
assert marker not in stderr and file_snapshot(witness) == before
assert not (private / 'input').exists() and not (private / 'manifest.json').exists()
witness.unlink()
status, stdout, stderr = publish(build_arguments)
assert status == 0, (status, stderr)
assert stdout == b'transfer_count=1\n', 'unexpected build summary after collision'
component = staging / 'item-000.download'
component.write_bytes(b'completed synthetic component')
component_before = file_snapshot(component)

# A failed no-replace fallback must report its own cause, not the
# unsupported hard link that selected it. Neither exception may leak a name.
for number in (errno.EIO, errno.ENOSPC, errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
    with patch.object(module.os, 'link', side_effect=OSError(errno.EOPNOTSUPP, marker)), \
            patch.object(module, 'rename_without_overwrite', side_effect=OSError(number, marker)) as rename:
        status, stdout, stderr = publish([sys.argv[1], 'commit', '--manifest', str(private / 'manifest.json')])
    rename.assert_called_once_with(component, witness)
    reason = ('component filesystem does not support safe no-overwrite publication'
              if number == errno.EOPNOTSUPP else 'unable to publish downloaded component')
    assert status == 65 and not stdout and '[PLAN_INVALID]' in stderr
    assert reason in stderr and f'errno={number},' in stderr and marker not in stderr
    assert file_snapshot(component) == component_before and not os.path.lexists(witness)

# A filesystem can remove the staging name before reporting an I/O error.
# Rollback must restore the same component, even though its ctime changes.
real_unlink = Path.unlink


def remove_then_fail(path, *, missing_ok=False):
    real_unlink(path, missing_ok=missing_ok)
    if path == component:
        raise OSError(errno.EIO, marker)


with patch.object(Path, 'unlink', remove_then_fail):
    status, stdout, stderr = publish([sys.argv[1], 'commit', '--manifest', str(private / 'manifest.json')])
assert status == 70 and not stdout and '[IO_ERROR]' in stderr
assert f'errno={errno.EIO},' in stderr and marker not in stderr
assert not os.path.lexists(witness)
restored = file_snapshot(component)
assert restored[0] == component_before[0] and restored[1][:2] == component_before[1][:2]
component_before = restored

witness.write_bytes(b'new private-name collision')
before = file_snapshot(witness)
status, stdout, stderr = publish([sys.argv[1], 'commit', '--manifest', str(private / 'manifest.json')])
assert status == 1 and not stdout and '[DESTINATION_EXISTS]' in stderr
assert marker not in stderr and file_snapshot(witness) == before
assert file_snapshot(component) == component_before
real_link = module.os.link
real_rename = module.rename_without_overwrite
for atomic in ('link', 'rename'):
    witness.unlink()

    def late_collision(*arguments, **keywords):
        witness.write_bytes(b'concurrent private-name media')
        return (real_link if atomic == 'link' else real_rename)(*arguments, **keywords)

    with contextlib.ExitStack() as stack:
        if atomic == 'rename':
            stack.enter_context(patch.object(module.os, 'link', side_effect=OSError(errno.EOPNOTSUPP, marker)))
            stack.enter_context(patch.object(module, 'rename_without_overwrite', late_collision))
        else:
            stack.enter_context(patch.object(module.os, 'link', late_collision))
        status, stdout, stderr = publish([sys.argv[1], 'commit', '--manifest', str(private / 'manifest.json')])
    assert status == 1 and not stdout and '[DESTINATION_EXISTS]' in stderr
    assert marker not in stderr and witness.read_bytes() == b'concurrent private-name media'
    assert file_snapshot(component) == component_before

# Losing the receipt does not undo a completed component publication.
witness.unlink()
with open('/dev/full', 'wb', buffering=0) as sink:
    failed = subprocess.run([sys.executable, '-IB', sys.argv[1], 'commit',
                             '--manifest', str(private / 'manifest.json')],
                            stdout=sink, stderr=subprocess.PIPE, timeout=10)
assert failed.returncode == 70 and b'[IO_ERROR]' in failed.stderr, failed.stderr
assert b'components already published' in failed.stderr and b'standard output' in failed.stderr
assert b'Action: Check the result channel' in failed.stderr and b'ENOSPC' in failed.stderr
assert marker.encode() not in failed.stderr and b'free space' not in failed.stderr
assert not component.exists() and witness.read_bytes() == component_before[0]

converted, _ = plan('converted.webm', mode='audio')
state(converted, 'admit')
final = output / 'converted.opus'
final.write_bytes(b'completed native audio in its extracted container')
module.resource_state(argparse.Namespace(state=converted.state, registry=str(registry),
                                        action='save', completed_path=str(final)))
repeated, _ = plan('converted.webm', mode='audio')
rejected(module.DestinationExistsError, state, repeated, 'admit')
# A verified publication receipt can veto its exact name without granting
# a resume, even when the final mount reports a mapped UID.
def verify_publication_checkpoint(case):
    common = case == 'local'
    workspace = root / ('workspace-' + case)
    workspace.mkdir(mode=0o700)
    folder = root / ('published-' + case)
    folder.mkdir(mode=0o700)
    roots = [root / (case + suffix) for suffix in ('-first', '-second')]
    for directory in roots:
        directory.mkdir(mode=0o700)

    def fresh():
        return plan('shared.webm', mode='audio', directory=folder if common else workspace,
                    final_directory=folder)[0]

    def request(args, action, completed=''):
        return module.resource_state(argparse.Namespace(
            state=args.state, registry=list(map(str, roots)), action=action, completed_path=completed))

    owner = fresh()
    request(owner, 'admit')
    media = folder / 'shared.opus'
    if case == 'link':
        media.symlink_to(workspace / 'absent')
    elif case != 'moved':
        media.write_bytes(b'published')
    other = folder / 'shared.part'
    if case == 'sidecar':
        other.write_bytes(b'unrelated')
    foreign = other if case == 'sidecar' else media
    real_stat = os.stat
    mapped = []

    def look_up(name, *args, **kwargs):
        info = real_stat(name, *args, **kwargs)
        if (case not in ('moved', 'normal') and name == foreign.name and kwargs.get('dir_fd') is not None
                and not kwargs.get('follow_symlinks', True)):
            mapped.append(name)
            fields = list(info)
            fields[4] = os.geteuid() + 1
            return os.stat_result(fields)
        return info

    copies = [next(directory.rglob('*.resume.json')) for directory in roots]
    before = [path.read_bytes() for path in copies]
    with patch.object(module.os, 'stat', look_up):
        if case in ('local', 'sidecar', 'link', 'no-receipt'):
            rejected(module.DestinationExistsError, request, owner, 'save',
                     '' if case == 'no-receipt' else str(media), diagnostic_id='DESTINATION_EXISTS')
            assert mapped and [path.read_bytes() for path in copies] == before
            rejected(module.ResourceBusyError, request, fresh(), 'admit')
            if case == 'sidecar':
                assert other.read_bytes() == b'unrelated'
            return
        if case == 'moved':
            expected_message = 'completed media disappeared before checkpoint'
            try:
                request(owner, 'save', str(media))
            except module.PlanError as error:
                assert error.diagnostic_id == 'PLAN_INVALID' and str(error) == expected_message
            else:
                raise AssertionError('missing publication must be reported')
            media.write_bytes(b'returned')
        else:
            assert request(owner, 'save', str(media)) == 0
            assert bool(mapped) == (case == 'mapped')
        for path in copies:
            saved = json.loads(path.read_bytes())
            assert saved['active'] is False and saved['completed'] == media.name
            assert saved['binding'] is None and saved['owned'] == {}
        rejected(module.DestinationExistsError, request, fresh(), 'admit')
        assert media.read_bytes() == (b'returned' if case == 'moved' else b'published')
    media.unlink()
    retry = fresh()
    assert request(retry, 'admit') == 0
    assert request(retry, 'save') == 0

# An interrupted publication can leave converted audio without a receipt.
# A later run using local processing must not adopt the published file.
shared_output = root / 'published-without-receipt'
shared_output.mkdir(mode=0o700)
pending, _ = plan('lost.webm', mode='audio', final_directory=shared_output)
state(pending, 'admit')
published_audio = shared_output / 'lost.opus'
published_audio.write_bytes(b'published before receipt')
state(pending, 'save')
local_retry, _ = plan('lost.webm', mode='audio', directory=shared_output)
rejected(module.DestinationExistsError, state, local_retry, 'admit', diagnostic_id='DESTINATION_EXISTS')
assert published_audio.read_bytes() == b'published before receipt'

for publication_case in ('moved', 'mapped', 'normal', 'local', 'sidecar', 'link', 'no-receipt'):
    verify_publication_checkpoint(publication_case)

print('Resource families, alias exclusion, independent locks, uncertain-stop protection and authenticated resume passed.')
PY_RESOURCES
}

test_arte_resource_selection_and_progress() {
    new_case 'arte-resources-and-progress'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_ARTE_RESOURCES'
import argparse
import contextlib
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

helper, root = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location('arte_resource_helper', helper)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
output = root / 'output'
registry = root / 'registry'
registry.mkdir(mode=0o700)
identity = output.stat()
sequence = 0
ids = ['vidéo_1080', 'VF-STF-audio_0-japonais__VO_', 'audio_français', 'audio_allemand']
formats = [{'format_id': key, 'ext': 'mp4' if index == 0 else 'm4a',
            'protocol': 'm3u8_native', 'url': f'https://media.invalid/component-{index}?token=PRIVATE_ARTE_TOKEN'}
           for index, key in enumerate(ids)]
binding = {
    'version': 1, 'policy': 'ordinary-tracks-v2',
    'selection': {'version': 1, 'catalogue_id': 'a' * 64,
                  'audio': ['ja', 'fr', 'de'], 'subtitles': ['fr', 'fr-forced', 'de', 'de-forced'],
                  'default_audio': 'ja', 'default_subtitle': 'fr'},
    'sources': {'video': 'v-source-identity', 'audio': ['ja-source', 'fr-source', 'de-source'],
                'subtitles': ['fr-full-source', 'fr-forced-source', 'de-full-source', 'de-forced-source']},
    'postprocess': {'container': 'mkv', 'video': 'copy', 'audio': 'copy', 'subtitle': 'srt'},
}

def plan(name, selection=binding, *, audio=False):
    global sequence
    sequence += 1
    private = root / f'arte-{sequence}'
    private.mkdir(mode=0o700)
    source = private / 'plan.json'
    payload = {'id': 'ring-fixture', 'extractor': 'ArteTV', 'extractor_key': 'ArteTV', 'is_live': False,
               'requested_formats': formats, 'webpage_url': 'https://www.arte.tv/fr/videos/example/',
               'requested_downloads': [{'filename': str(output / name)}]}
    if audio:
        payload.pop('requested_formats')
        payload.update(formats[1], vcodec="none", arte_audio_selection=selection)
    elif selection is not None:
        payload['arte_selection'] = selection
    source.write_text(json.dumps(payload), encoding='utf-8')
    source.chmod(0o600)
    request = private / 'request'
    request.write_text('https://www.arte.tv/fr/videos/example/\n')
    request.chmod(0o600)
    args = argparse.Namespace(output_dir=str(output), final_output_dir=str(output),
        final_output_identity=f'{identity.st_dev}:{identity.st_ino}', plan=str(source),
        state=str(private / 'resources.json'), url_file=str(request), mode='audio' if audio else 'video', hls=False)
    with open(os.devnull, 'wb') as sink, contextlib.redirect_stdout(sink):
        module.resource_plan(args)
    replay = json.loads((private / 'transfer-plan.json').read_text())
    assert [item['format_id'] for item in replay['formats']] == ([ids[1]] if audio else ids)
    assert replay.get('arte_audio_selection' if audio else 'arte_selection') == selection
    state = json.loads(Path(args.state).read_text())
    expected_name = name if audio else Path(name).stem + ('.tracks.mkv' if selection is not None else '.mkv')
    assert state['final_name'] == expected_name
    return args

def state(args, action):
    module.resource_state(argparse.Namespace(state=args.state, registry=str(registry), action=action))

def snapshot(path):
    info = path.stat()
    return path.read_bytes(), (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

def refused(args, path):
    before = snapshot(path)
    checkpoints = {item: item.read_bytes() for item in registry.rglob('*.resume.json')}
    try:
        state(args, 'admit')
    except module.DestinationExistsError:
        pass
    else:
        raise AssertionError('incompatible ARTE selection or foreign resource was adopted')
    state(args, 'save')
    assert snapshot(path) == before, 'refused ARTE resume changed the existing bytes or inode'
    assert checkpoints == {item: item.read_bytes() for item in registry.rglob('*.resume.json')}, 'failed admission changed ownership'

owner = plan('Ring 日本語.mkv')
state(owner, 'admit')
partial = output / 'Ring 日本語.fVF-STF-audio_0-japonais__VO_.m4a.part'
partial.write_bytes(b'authenticated Japanese audio partial')
state(owner, 'save')
same = plan('Ring 日本語.mkv', copy.deepcopy(binding))
state(same, 'admit')
state(same, 'save')
mutations = []
for field, value in [('audio', ['fr']), ('subtitles', []), ('subtitles', ['fr-forced']),
                     ('default_audio', 'de'), ('default_subtitle', None)]:
    changed = copy.deepcopy(binding)
    changed['selection'][field] = value
    mutations.append(changed)
changed = copy.deepcopy(binding)
changed['postprocess']['subtitle'] = 'webvtt'
mutations.append(changed)
changed = copy.deepcopy(binding)
changed['policy'] = 'obsolete-accessibility-policy'
mutations.append(changed)
changed = copy.deepcopy(binding)
changed['sources']['subtitles'][0] = 'another-full-French-resource'
mutations.append(changed)
for changed in mutations:
    refused(plan('Ring 日本語.mkv', changed), partial)

# Absence of the new contract and an old SDH-bearing selection are both
# incompatible with a freshly normalized, admissible inventory.
for name, previous in [('legacy-arte.mkv', None), ('excluded-arte.mkv', copy.deepcopy(binding))]:
    if previous is not None:
        previous['selection']['subtitles'].append('de-acc')
        previous['sources']['subtitles'].append('VA-MAL-source')
    old = plan(name, previous)
    state(old, 'admit')
    retained = output / (Path(name).stem + '.de-forced.vtt.part')
    retained.write_bytes(b'old subtitle state must not be reused')
    state(old, 'save')
    refused(plan(name), retained)

# Family ownership covers subtitle downloads, conversions, and Unicode aliases;
# a filename pattern alone must never authorize adopting or deleting them.
for index, suffix in enumerate(('.fr.vtt', '.fr.srt', '.de-forced.vtt.part', '.tracks.mkv')):
    name = f'Été 日本語 {index}.mkv'
    candidate = plan(name)
    foreign = output / (f'E\u0301te\u0301 日本語 {index}' + suffix)
    foreign.write_bytes(b'pre-existing subtitle or final media')
    refused(candidate, foreign)

# A new sidecar between admission and the final native preflight is foreign.
# Refusing it must also revoke the cleanup checkpoint's resumption authority.
late = plan('Late été.mkv')
state(late, 'admit')
late_subtitle = output / 'Late été.fr.srt'
late_subtitle.write_bytes(b'foreign translated text created after admission')
before = snapshot(late_subtitle)
# The preflight revokes once. A collision must propagate without another
# write that can replace its primary error or restore resume authority.
with patch.object(module, "replace_private_json", wraps=module.replace_private_json) as replace:
    try:
        module.check_native_final(argparse.Namespace(
            plan=late.plan, output_dir=str(output), final_output_dir=str(output),
            final_output_identity=f'{identity.st_dev}:{identity.st_ino}', mode='video',
            ownership=late.state))
    except module.DestinationExistsError:
        pass
    else:
        raise AssertionError('late foreign subtitle reached native yt-dlp')
    assert replace.call_count == 1 and json.loads(Path(late.state).read_bytes())["binding"] is None
assert snapshot(late_subtitle) == before
state(late, 'save')
refused(plan('Late été.mkv'), late_subtitle)

# A resumed audio input can change while the final output is still absent.
voice = {'policy': 'ordinary-tracks-v2', 'source_identity': 'ordinary'}
current = plan('Voice.m4a', voice, audio=True)
state(current, 'admit')
partial = output / 'Voice.m4a.part'
partial.write_bytes(b'ordinary audio')
state(current, 'save')
refused(plan('Voice.m4a', {**voice, 'source_identity': 'other'}, audio=True), partial)
current = plan('Voice.m4a', voice, audio=True)
state(current, 'admit')
replacement = root / 'replacement'
replacement.write_bytes(b'foreign audio')
replacement.replace(partial)
before = snapshot(partial)
try:
    module.check_native_final(argparse.Namespace(
        plan=current.plan, output_dir=str(output), final_output_dir=str(output),
        final_output_identity=current.final_output_identity, mode='audio', ownership=current.state))
except module.DestinationExistsError as exc:
    assert 'Resource family changed after admission' in str(exc)
else:
    raise AssertionError('late audio replacement reached native yt-dlp')
assert json.loads(Path(current.state).read_bytes())['binding'] is None
state(current, 'save')
assert snapshot(partial) == before
refused(plan('Voice.m4a', voice, audio=True), partial)

source = Path(owner.plan)
result = subprocess.run([sys.executable, '-I', '-B', str(helper), 'progress-plan', '--plan', str(source)],
                        capture_output=True, check=False, timeout=10)
assert result.returncode == 0, result.stderr
assert result.stdout == ('YTDLP_PLAN_V2|4|' + '|'.join(ids) + '\n').encode('utf-8')
assert b'PRIVATE_ARTE_TOKEN' not in result.stdout + result.stderr
assert b'https://' not in result.stdout + result.stderr
with open('/dev/full', 'wb', buffering=0) as sink:
    failed = subprocess.run([sys.executable, '-I', '-B', str(helper), 'progress-plan', '--plan', str(source)],
                            stdout=sink, stderr=subprocess.PIPE, timeout=10)
assert failed.returncode == 70 and b'[IO_ERROR]' in failed.stderr and b'errno=28' in failed.stderr
assert b'standard output' in failed.stderr and b'Action: Check the result channel' in failed.stderr
assert b'PRIVATE_ARTE_TOKEN' not in failed.stderr and b'https://' not in failed.stderr
# The plan reader exposes the same controlled CLI refusal for syntactically
# invalid JSON and for a document the interpreter cannot represent.
json_command = [sys.executable, '-I', '-B', '-X', 'int_max_str_digits=640',
                str(helper), 'progress-plan', '--plan']
for label, value, status in (
        ('integer-limit', '7' * 640, 0),
        ('integer-over-limit', '7' * 641, 65),
        ('syntax', '?', 65),
):
    document = root / f'progress-json-{label}.json'
    payload = '{"requested_downloads":[{"format_id":"23"}],"unused":' + value + '}\n'
    document.write_text(payload, encoding='ascii')
    document.chmod(0o600)
    observed = subprocess.run([*json_command, str(document)], capture_output=True, timeout=5)
    assert observed.returncode == status, (label, observed.returncode, observed.stderr)
    assert document.read_text(encoding='ascii') == payload
    if status == 0:
        assert observed.stdout == b'YTDLP_PLAN_V2|1|23\n' and not observed.stderr
    else:
        assert not observed.stdout
        assert observed.stderr.splitlines()[:1] == [b'Error: [PLAN_INVALID] unable to read valid JSON from yt-dlp plan']
        assert b'Traceback' not in observed.stderr

valid = json.loads(source.read_text())
for index, selected in enumerate((
        [{'format_id': 'same'}, {'format_id': 'same'}],
        [{'format_id': 'unsafe|delimiter'}], [{'format_id': 'unsafe\nline'}],
        [{'format_id': 'x' * 129}], [{'format_id': 'é' * 129}],
        [{'format_id': str(n)} for n in range(17)], [None],
)):
    malformed = copy.deepcopy(valid)
    malformed['requested_formats'] = selected
    file = root / f'malformed-progress-{index}.json'
    file.write_text(json.dumps(malformed))
    file.chmod(0o600)
    failed = subprocess.run([sys.executable, '-I', '-B', str(helper), 'progress-plan', '--plan', str(file)],
                            capture_output=True, text=True, check=False)
    assert failed.returncode == 65 and not failed.stdout, (index, failed.returncode, failed.stdout, failed.stderr)
    assert 'PRIVATE_ARTE_TOKEN' not in failed.stderr and 'https://' not in failed.stderr
print('ARTE exact-selection resume, policy/default/source binding, Unicode subtitle collisions and four-component progress passed.')
PY_ARTE_RESOURCES
}

test_private_plan_late_commit_signal() {
    new_case 'late-commit-signal'
    python3 -I -B - "${HELPER}" "${CASE_ROOT}" <<'PY_LATE_COMMIT_SIGNAL'
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from unittest.mock import patch

helper, root = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location('late_commit_signal', helper)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
for number, restore_fault in ((0, False), (signal.SIGHUP, False), (signal.SIGINT, False),
                              (signal.SIGTERM, False), (signal.SIGHUP, True), (0, True)):
    output = root / f"{number}-{restore_fault}"
    output.mkdir(mode=0o700)
    staging = output / 'staging'
    staging.mkdir(mode=0o700)
    source = staging / 'item-000.download'
    source.write_bytes(b'synthetic committed component\n')
    identity = source.stat().st_dev, source.stat().st_ino
    destination = output / 'result.bin'
    manifest = output / 'manifest.json'
    manifest.write_text(json.dumps({
        'version': 2, 'output_dir': str(output), 'staging_dir': str(staging),
        'output_identity': list(module.directory_identity(output)),
        'staging_identity': list(module.directory_identity(staging)),
        'items': [{'staging_name': source.name, 'destination': str(destination)}],
    }))
    manifest.chmod(0o600)
    if not number and not restore_fault:
        original_manifest = manifest.read_text()
        invalid = [('version', 2.0, 'unsupported transfer manifest version')]
        for field in ('output_identity', 'staging_identity'):
            pair = json.loads(original_manifest)[field]
            pair[0] = float(pair[0])
            assert pair == json.loads(original_manifest)[field]
            invalid.append((field, pair, 'download output or staging directory identity changed'))
        for field in ('output_dir', 'staging_dir'):
            for suffix in ('\x00', '\ud800'):
                invalid.append((field, str(output) + '/PRIVATE_MARKER' + suffix,
                                'invalid transfer manifest directory'))
        for field, value, reason in invalid:
            changed = json.loads(original_manifest)
            changed[field] = value
            manifest.write_text(json.dumps(changed))
            stderr = io.StringIO()
            with tempfile.TemporaryFile() as stdout, \
                    patch.object(sys, 'argv', [str(helper), 'commit', '--manifest', str(manifest)]), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                status = module.main()
                stdout.seek(0)
                if status != 65 or stdout.read() or f'[PLAN_INVALID] {reason}' not in stderr.getvalue():
                    raise AssertionError(f'wrong refusal for manifest {field}')
            if ('PRIVATE_MARKER' in stderr.getvalue() or os.path.lexists(destination) or source.is_symlink()
                    or source.read_bytes() != b'synthetic committed component\n'
                    or (source.stat().st_dev, source.stat().st_ino) != identity):
                raise AssertionError(f'invalid manifest {field} leaked data or changed a component')
        manifest.write_text(original_manifest)

        # A failed restore of the first handler must not hide the second registration failure.
        changes = [signal.SIG_DFL, OSError(errno.EIO, "PRIVATE_REGISTER"), OSError(errno.ENOSPC, "PRIVATE_RESTORE")]
        stderr = io.StringIO()
        with tempfile.TemporaryFile() as stdout, patch.object(signal, 'signal', side_effect=changes) as change, \
                patch.object(module, 'publish_without_overwrite') as publish, \
                patch.object(sys, 'argv', [str(helper), 'commit', '--manifest', str(manifest)]), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = module.main()
            stdout.seek(0)
            assert status == 70 and not stdout.read()
        publish.assert_not_called()
        assert [item.args[0] for item in change.call_args_list] == [signal.SIGHUP, signal.SIGINT, signal.SIGHUP]
        change.assert_called_with(signal.SIGHUP, signal.SIG_DFL)
        diagnostic = stderr.getvalue()
        assert '[IO_ERROR] signal handler registration failed before component publication' in diagnostic
        assert 'code=EIO' in diagnostic and 'could not change a signal handler' in diagnostic
        assert 'Report the signal handler error code' in diagnostic and 'already published' not in diagnostic
        assert 'PRIVATE_' not in diagnostic and 'ENOSPC' not in diagnostic and 'storage' not in diagnostic
        assert not os.path.lexists(destination) and (source.stat().st_dev, source.stat().st_ino) == identity
    original = signal.signal
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
    delivered = []
    attempts = []

    def restore(sig, handler):
        if handler is handlers[sig]:
            attempts.append(sig)
            if restore_fault and not number and sig == signal.SIGHUP:
                raise OSError(errno.EIO, "PRIVATE_RESTORE")
            if sig == number and not delivered:
                if signal.getsignal(sig) is handler:
                    raise AssertionError("commit signal handler was not installed")
                delivered.append(sig)
                os.kill(os.getpid(), number)
                if restore_fault:
                    raise OSError(errno.EIO, "PRIVATE_RESTORE")
        return original(sig, handler)

    stderr = io.StringIO()
    with contextlib.ExitStack() as cleanup, tempfile.TemporaryFile('w+', encoding='cp037') as stdout, \
            patch.object(module.signal, 'signal', side_effect=restore), \
            patch.object(sys, 'argv', [str(helper), 'commit', '--manifest', str(manifest)]), \
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        for sig, handler in handlers.items():
            cleanup.callback(original, sig, handler)
        status = module.main()
        unrestored = {sig for sig in handlers if signal.getsignal(sig) is not handlers[sig]}
        stdout.seek(0)
        summary = stdout.buffer.read()
    expected = 128 + number if number else 70 if restore_fault else 0
    if status != expected:
        raise AssertionError(f'late signal {number} returned {status}, expected {expected}: {stderr.getvalue()}')
    if summary != (b'' if expected else b'published_count=1\n'):
        raise AssertionError('unexpected commit summary for late signal case')
    if destination.read_bytes() != b'synthetic committed component\n' or source.exists():
        raise AssertionError('late cancellation rolled back committed content')
    if (destination.stat().st_dev, destination.stat().st_ino) != identity:
        raise AssertionError('late cancellation replaced the committed inode')
    if len(attempts) != 3 or set(attempts) != set(handlers) or unrestored != ({signal.SIGHUP} if restore_fault else set()):
        raise AssertionError(f'incomplete commit handler cleanup: {attempts}, {unrestored}')
    diagnostic = stderr.getvalue()
    if restore_fault and not number:
        assert '[IO_ERROR] components already published, signal handler restoration failed' in diagnostic
        assert 'code=EIO' in diagnostic and 'could not change a signal handler' in diagnostic
        assert 'Inspect the published components' in diagnostic and 'PRIVATE_RESTORE' not in diagnostic
    elif restore_fault and ('[PUB_INTERRUPTED]' not in diagnostic or 'PRIVATE_RESTORE' in diagnostic):
        raise AssertionError('restoration failure masked an earlier commit signal')
    if number and delivered != [number]:
        raise AssertionError('late-signal boundary was not exercised')
print('Late commit signals preserve publication and return interrupted status.')
PY_LATE_COMMIT_SIGNAL
}

main() {
    local step='' selected=''
    local -a steps=(
        test_resource_directory_incarnation
        test_frozen_replay_contract
        test_resource_activation_signal_handoff
        test_resource_reservations_and_resume
        test_arte_resource_selection_and_progress
        coordination
        test_workspace_mount_oracle_ignores_optimization
        test_workspace_mount_boundaries
        test_network_media_permissions
        test_space_admission_before_transfer
        test_private_roots_and_media_faults
        test_private_hls_live_admission
        test_private_plan_classification
        test_private_plan_protocol_metadata
        test_private_plan_duplicate_headers
        test_private_plan_input_validation
        test_private_plan_existing_destinations
        test_private_plan_final_destination_preflight
        test_native_final_destination_preflight
        test_native_audio_final_destination_preflight
        test_private_plan_duplicate_staging_names
        test_private_plan_publication_safety
        test_private_plan_rollback_safety
        test_private_plan_signal_rollback
        test_private_plan_late_commit_signal
        test_private_plan_ownership
        test_https_direct_requires_explicit_opt_in
    )

    if (($# == 1)) && builtin test "$1" = --list; then
        for step in "${steps[@]}"; do
            [[ ${step} == test_* ]] || continue
            printf '%s\n' "${step}"
        done
        return 0
    fi
    if (($# == 2)) && builtin test "$1" = --case; then
        for step in "${steps[@]}"; do
            if [[ ${step} == test_* ]] && builtin test "$2" = "${step}"; then
                selected=${step}
                break
            fi
        done
    fi
    if (($#)) && [[ -z ${selected} ]]; then
        printf 'Usage: private-aria2-plan-integration.sh [--list | --case NAME]\n' >&2
        return 64
    fi

    require_test_command cmp
    require_test_command python3
    require_test_command stat

    [[ -f ${HELPER} && ! -L ${HELPER} && ! -x ${HELPER} ]] \
        || fail 'Private aria2 helper must be a non-executable regular file.'

    TEST_ROOT=$(mktemp -d)
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    # Keep each test outside conditional command lists so errexit stays active.
    if [[ -n ${selected} ]]; then
        "${selected}"
        printf 'Private aria2 plan scenario passed: %s\n' "${selected}"
        return 0
    fi
    for step in "${steps[@]}"; do
        if [[ ${step} == coordination ]]; then
            python3 -I -B "${PROJECT_DIR}/tests/coordination-integration.py"
        else
            "${step}"
        fi
    done
    printf '%s\n' 'Private aria2 plan integration tests passed.'
}

main "$@"
