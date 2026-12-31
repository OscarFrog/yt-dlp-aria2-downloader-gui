#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/runtime-manager-integration.sh
# Purpose     : Exercise normal runtime-manager installation and rollback behavior.
# ==============================================================================

set -Eeuo pipefail
umask 077

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
readonly PROJECT_DIR
RUNTIME_MANAGER=${RUNTIME_MANAGER_UNDER_TEST:-${PROJECT_DIR}/src/runtime-manager.sh}
readonly RUNTIME_MANAGER
# shellcheck disable=SC1090 # Resolve the shared library from the repository root.
source "${PROJECT_DIR}/tests/lib/assert.sh"
# shellcheck disable=SC1090 # Use the same activity-log witnesses as the other mock suites.
source "${PROJECT_DIR}/tests/lib/mock-common.sh"

TEST_ROOT=''
HOME_DIR=''
DATA_HOME=''
MOCK_BIN=''
CURL_LOG=''
PROBE_LOG=''
LOCK_LEAK_MARKER=''
HOST_YTDLP_ASSET=''
runtime_root=''
ytdlp_root=''
deno_root=''
runtime_env=()

cleanup() {
    rm -rf -- "${TEST_ROOT}" || true
}

make_ytdlp() {
    local path=$1
    local version=$2
    mkdir -p -- "${path%/*}"
    cat >"${path}" <<EOF_YTDLP
#!/usr/bin/env bash
set -euo pipefail
[[ \$# == 4 && \$1 == --ignore-config && \$2 == --no-plugin-dirs &&
    \$3 == --no-update && \${YTDLP_NO_PLUGINS:-} == 1 ]] || exit 68
case \$4 in
--version)
    [[ -z \${MOCK_RUNTIME_PROBE_LOG:-} ]] \
        || printf '%s\n' 'yt-dlp:--version' >>"\${MOCK_RUNTIME_PROBE_LOG}"
    printf '%s\\n' '${version}'
    ;;
--help)
    [[ -z \${MOCK_RUNTIME_PROBE_LOG:-} ]] \
        || printf '%s\n' 'yt-dlp:--help' >>"\${MOCK_RUNTIME_PROBE_LOG}"
    printf '%s\\n' \\
        '--abort-on-unavailable-fragments' '--audio-multistreams' '--write-subs' \\
        '--no-write-subs' '--no-write-auto-subs' '--keep-fragments' \\
        '--sub-format' '--sub-langs' '--convert-subs' '--postprocessor-args' \\
        '--no-embed-metadata' '--no-embed-subs' '--keep-video' \\
        '--audio-format FORMAT' \\
        '--audio-quality QUALITY' \\
        '--batch-file FILE' \\
        '--break-match-filters FILTER' \\
        '--color POLICY' \\
        '--concurrent-fragments N' \\
        '--continue' \\
        '--cookies FILE' \\
        '--cookies-from-browser BROWSER' \\
        '--downloader PROTOCOL:NAME' \\
        '--dump-single-json' \\
        '--embed-metadata' \\
        '--extract-audio' \\
        '--extractor-args KEY:ARGS' \\
        '--extractor-retries RETRIES' \\
        '--fixup POLICY' \\
        '--format FORMAT' \\
        '--fragment-retries RETRIES' \\
        '--ignore-config' \\
        '--js-runtimes RUNTIME' \\
        '--list-impersonate-targets' \\
        '--load-info-json FILE' \\
        '--merge-output-format FORMAT' \\
        '--no-clean-info-json' \\
        '--no-overwrites' \\
        '--no-playlist' \\
        '--no-plugin-dirs' \\
        '--no-post-overwrites' \\
        '--no-warnings' '--ffmpeg-location PATH' \\
        '--no-update' \\
        '--newline' \\
        '--output TEMPLATE' \\
        '--parse-metadata FROM:TO' \\
        '--print TEMPLATE' \\
        '--print-to-file TEMPLATE FILE' \\
        '--progress' \\
        '--progress-delta SECONDS' \\
        '--progress-template TEMPLATE' \\
        '--remux-video FORMAT' \\
        '--retries RETRIES' \\
        '--retry-sleep EXPR' \\
        '--skip-download' \\
        '--socket-timeout SECONDS'
    ;;
--list-impersonate-targets)
    [[ -z \${MOCK_RUNTIME_PROBE_LOG:-} ]] \
        || printf '%s\n' 'yt-dlp:--list-impersonate-targets' >>"\${MOCK_RUNTIME_PROBE_LOG}"
    targets="\${MOCK_RUNTIME_SOURCE-Chrome-140 Linux curl_cffi}"
    if [[ -n \${MOCK_RUNTIME_PROBE_LOG:-} && -v MOCK_RUNTIME_SOURCE ]]; then
        printf '%s\\n' "\${targets}" >>"\${MOCK_RUNTIME_PROBE_LOG}.targets"
    fi
    if [[ \${targets} == 'WARNING missing curl_cffi' ]]; then
        printf '%s\\n' "\${targets}" >&2
    else
        printf '%s\\n' "\${targets}"
    fi
    ;;
*)
    exit 64
    ;;
esac
EOF_YTDLP
    chmod 0755 -- "${path}"
}

make_deno() {
    local path=$1
    local version=$2
    mkdir -p -- "${path%/*}"
    cat >"${path}" <<EOF_DENO
#!/usr/bin/env bash
set -euo pipefail
case \${1:-} in
--version)
    [[ \$# == 1 ]] || exit 68
    [[ -z \${MOCK_RUNTIME_PROBE_LOG:-} ]] \
        || printf '%s\n' 'deno:--version' >>"\${MOCK_RUNTIME_PROBE_LOG}"
    printf '%s\\n' 'deno ${version} (stable, release, x86_64-unknown-linux-gnu)'
    printf '%s\\n' 'v8 0.0.0' 'typescript 0.0.0'
    ;;
upgrade)
    exit 7
    ;;
*)
    exit 64
    ;;
esac
EOF_DENO
    chmod 0755 -- "${path}"
}

prepare_runtime_manager_fixture() {
    local command_name machine_arch

    for command_name in bash chmod cmp env flock grep ln mkdir mktemp python3 readlink rm stat timeout uname; do
        command -v "${command_name}" >/dev/null 2>&1 || {
            printf 'Error: required test command is absent: %s\n' "${command_name}" >&2
            exit 127
        }
    done
    [[ -x ${RUNTIME_MANAGER} ]] || fail "runtime manager is not executable: ${RUNTIME_MANAGER}"
    machine_arch=$(uname -m) || fail 'unable to determine architecture'
    [[ ${machine_arch} == x86_64 ]] || fail 'runtime-manager tests require x86_64'
    HOST_YTDLP_ASSET='yt-dlp_linux'

    TEST_ROOT=$(mktemp -d)
    readonly TEST_ROOT

    readonly HOME_DIR="${TEST_ROOT}/home"
    readonly DATA_HOME="${TEST_ROOT}/data"
    readonly MOCK_BIN="${TEST_ROOT}/bin"
    readonly CURL_LOG="${TEST_ROOT}/curl.args"
    readonly PROBE_LOG="${TEST_ROOT}/runtime-probes.log"
    readonly LOCK_LEAK_MARKER="${TEST_ROOT}/lock-leaked"
    mkdir -p -- "${HOME_DIR}" "${DATA_HOME}" "${MOCK_BIN}"

    cat >"${MOCK_BIN}/curl" <<'EOF_CURL'
#!/usr/bin/env bash
set -euo pipefail
: "${MOCK_CURL_LOG:?}"
printf '%s\n' "$@" >>"${MOCK_CURL_LOG}"
# Record the actual exit status and final URL argument for each invocation.
trap 'printf "%s\n" "$?" "${@: -1}" >>"${MOCK_CURL_LOG}.result"' EXIT
for fd_path in /proc/$$/fd/*; do
    target=$(readlink -- "${fd_path}" 2>/dev/null || true)
    if [[ ${target} == */yt-dlp-aria2-downloader/runtime/update.lock ]]; then
        : >"${MOCK_LOCK_LEAK_MARKER:?}"
    fi
done
exit 7
EOF_CURL
    chmod 0755 -- "${MOCK_BIN}/curl"

    runtime_root="${DATA_HOME}/yt-dlp-aria2-downloader/runtime"
    ytdlp_root="${runtime_root}/yt-dlp"
    deno_root="${runtime_root}/deno"
    mkdir -p -- "${ytdlp_root}" "${deno_root}"
    make_ytdlp "${ytdlp_root}/2026.07.04/${HOST_YTDLP_ASSET}" '2026.07.04'
    make_ytdlp "${ytdlp_root}/2026.06.09/${HOST_YTDLP_ASSET}" '2026.06.09'
    make_deno "${deno_root}/2.9.5/deno" '2.9.5'
    make_deno "${deno_root}/2.8.0/deno" '2.8.0'
    ln -s -- '2026.07.04' "${ytdlp_root}/current"
    ln -s -- '2026.06.09' "${ytdlp_root}/previous"
    ln -s -- '2.9.5' "${deno_root}/current"
    ln -s -- '2.8.0' "${deno_root}/previous"

    runtime_env=(
        env -u MOCK_RUNTIME_SOURCE
        HOME="${HOME_DIR}"
        XDG_DATA_HOME="${DATA_HOME}"
        PATH="${MOCK_BIN}:${PATH}"
        MOCK_CURL_LOG="${CURL_LOG}"
        MOCK_RUNTIME_PROBE_LOG="${PROBE_LOG}"
        MOCK_LOCK_LEAK_MARKER="${LOCK_LEAK_MARKER}"
        YTDLP_ARIA2_RUNTIME_LOCK_WAIT_SECONDS=1
        YTDLP_ARIA2_RUNTIME_CONNECT_TIMEOUT_SECONDS=2
        YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS=10
        YTDLP_ARIA2_RUNTIME_RETRY_MAX_TIME_SECONDS=10
        YTDLP_ARIA2_DENO_CHECK_TIMEOUT_SECONDS=5
        YTDLP_ARIA2_DENO_UPDATE_TIMEOUT_SECONDS=10
    )
}

test_runtime_registry_path_safety() {
    local registry_home="${TEST_ROOT}/registry-home"
    local physical_home="${TEST_ROOT}/registry-home-physical"
    local safe_registry="${TEST_ROOT}/safe-registry"
    local unsafe_registry="${TEST_ROOT}/unsafe-registry"
    local unsafe_registry_root="${unsafe_registry}/yt-dlp-aria2-downloader"
    local registry_marker='.package-runtime-data-home-v1'
    local owner_mode='' owner_record="${DATA_HOME}/yt-dlp-aria2-downloader/.package-runtime-owner-v1"
    local curl_reference='' status=0
    local registry_mode=''

    mkdir -p -- "${physical_home}/.local" "${safe_registry}" \
        "${unsafe_registry_root}"
    ln -s -- "${physical_home}" "${registry_home}"
    ln -s -- "${safe_registry}" "${physical_home}/.local/share"
    : >"${CURL_LOG}"
    curl_reference=$(capture_empty_mock_logs "${CURL_LOG}")
    "${runtime_env[@]}" HOME="${registry_home}/" "${RUNTIME_MANAGER}" prepare require \
        >"${TEST_ROOT}/safe-registry.stdout" || status=$?
    ((status == 0)) || fail "Safe registry preparation failed (status=${status})."
    assert_runtime_attestation "${TEST_ROOT}/safe-registry.stdout" 'safe registry preparation'
    assert_mock_receipt "${safe_registry}/yt-dlp-aria2-downloader/${registry_marker}" \
        "${DATA_HOME}" 'safe registry marker'
    [[ -f ${owner_record} && ! -L ${owner_record} && -O ${owner_record} ]] \
        || fail 'runtime ownership record is not an owned regular file'
    owner_mode=$(LC_ALL=C stat -c '%a' -- "${owner_record}") || fail 'cannot stat runtime ownership record'
    [[ ${owner_mode} == 600 ]] \
        || fail 'runtime ownership record is not private'
    assert_file_text_lf "${owner_record}" \
        "app=yt-dlp-aria2-downloader
uid=${EUID}
home=${registry_home}
data=${DATA_HOME}" 'registry ownership records differ' 'cannot read registry ownership records'
    assert_mock_logs_stayed_empty "${curl_reference}" 'safe registry validation invoked the network' "${CURL_LOG}"

    # A custom runtime root must not authorize writes through an independently
    # unsafe default registry parent, even if its final directory is user-owned.
    chmod 0777 -- "${unsafe_registry}"
    chmod 0750 -- "${unsafe_registry_root}"
    printf '%s\n' 'preserve unrelated registry contents' \
        >"${unsafe_registry_root}/keep.txt"
    rm -- "${physical_home}/.local/share"
    ln -s -- "${unsafe_registry}" "${physical_home}/.local/share"
    status=0
    "${runtime_env[@]}" HOME="${registry_home}" "${RUNTIME_MANAGER}" prepare require \
        >"${TEST_ROOT}/unsafe-registry.stdout" 2>"${TEST_ROOT}/unsafe-registry.stderr" || status=$?
    ((status == 0)) || fail "Unsafe optional registry blocked offline require (status=${status})."
    assert_runtime_attestation "${TEST_ROOT}/unsafe-registry.stdout" 'unsafe registry preparation'
    assert_file_contains "${TEST_ROOT}/unsafe-registry.stderr" \
        'unsafe runtime-location registry parent' \
        'unsafe runtime registry is diagnosed'
    [[ ! -e ${unsafe_registry_root}/${registry_marker} && ! -L ${unsafe_registry_root}/${registry_marker} ]] \
        || fail 'unsafe registry parent received runtime metadata'
    registry_mode=$(stat -c '%a' -- "${unsafe_registry_root}") \
        || fail 'unable to inspect the preserved registry directory'
    assert_equals 750 "${registry_mode}" \
        'unsafe registry rejection preserves directory permissions'
    assert_file_has_line "${unsafe_registry_root}/keep.txt" \
        'preserve unrelated registry contents' \
        'unsafe registry rejection preserves unrelated data'
    assert_mock_logs_stayed_empty "${curl_reference}" 'registry validation invoked the network' "${CURL_LOG}"
}

check_runtime_realpath_failure() {
    local label=$1 target=$2 option=$3 warning=${4:-}
    local work="${TEST_ROOT}/realpath" status=0
    local receipt="${work}/${label}.hit" diagnostic="${work}/${label}.stderr"
    local -a probe=(
        "${runtime_env[@]}" HOME="${work}/home" PATH="${work}/bin:${MOCK_BIN}:${PATH}"
        MOCK_REALPATH_TARGET="${target}" MOCK_REALPATH_OPTION="${option}"
        MOCK_REALPATH_RECEIPT="${receipt}" "${RUNTIME_MANAGER}"
    )

    if [[ -z ${warning} ]]; then
        "${probe[@]}" path deno >>"${work}/refused" 2>"${diagnostic}" || status=$?
        assert_mock_receipt "${receipt}" "${option}" "${label} realpath refusal"
        assert_equals 73 "${status}" "${label} storage validation"
        assert_mock_receipt "${diagnostic}" 'Error: unable to verify the managed-runtime directory path.' \
            "${label} storage diagnostic"
    else
        "${probe[@]}" prepare require >"${work}/${label}.stdout" 2>"${diagnostic}" || status=$?
        assert_mock_receipt "${receipt}" "${option}" "${label} realpath refusal"
        assert_equals 0 "${status}" "${label} offline preparation"
        assert_runtime_attestation "${work}/${label}.stdout" "${label} offline preparation"
        assert_mock_receipt "${diagnostic}" "${warning}" "${label} registry warning"
    fi
}

test_runtime_realpath_failures() {
    local work="${TEST_ROOT}/realpath" quiet=''
    local parent="${work}/home/.local/share"
    local registry="${parent}/yt-dlp-aria2-downloader"
    local marker="${registry}/.package-runtime-data-home-v1"

    mkdir -p -- "${parent}" "${work}/bin"
    cat >"${work}/bin/realpath" <<'EOF_REALPATH'
#!/usr/bin/env bash
set -euo pipefail
: "${MOCK_REALPATH_OPTION:?}" "${MOCK_REALPATH_TARGET:?}" "${MOCK_REALPATH_RECEIPT:?}"
if [[ $# == 3 && $1 == "${MOCK_REALPATH_OPTION}" && $2 == -- && $3 == "${MOCK_REALPATH_TARGET}" ]]; then
    # Exercise both a failure without stdout and a failed producer with valid stdout.
    if [[ $1 == -m ]]; then
        /usr/bin/realpath "$@"
    fi
    printf '%s\n' "$1" >>"${MOCK_REALPATH_RECEIPT}"
    printf 'private path: %s\n' "$3" >&2
    exit 68
fi
exec /usr/bin/realpath "$@"
EOF_REALPATH
    chmod 0755 -- "${work}/bin/realpath"
    : >"${CURL_LOG}"
    : >"${work}/refused"
    quiet=$(capture_empty_mock_logs "${CURL_LOG}" "${work}/refused")
    check_runtime_realpath_failure xdg "${DATA_HOME}" -ms
    check_runtime_realpath_failure runtime "${runtime_root}" -m
    check_runtime_realpath_failure resolution "${parent}" -m \
        'Warning: unsafe runtime-location registry parent; RPM final-erase cleanup may not discover a custom XDG_DATA_HOME.'
    check_runtime_realpath_failure parent "${parent}" -ms \
        'Warning: unsafe runtime-location registry parent; RPM final-erase cleanup may not discover a custom XDG_DATA_HOME.'
    [[ ! -e ${registry} && ! -L ${registry} ]] || fail 'unverified parent received a registry directory'
    check_runtime_realpath_failure registry "${registry}" -m \
        'Warning: runtime-location registry parent changed; preserving the unverified registry.'
    [[ ! -e ${marker} && ! -L ${marker} ]] || fail 'unverified registry received runtime metadata'
    assert_mock_logs_stayed_empty "${quiet}" 'unexpected request or refused path output' "${CURL_LOG}" "${work}/refused"
}

test_runtime_signal_cleanup() {
    # Real signals exercise the manager while a bounded foreground writer owns
    # its files. DEBUG injection covers the smaller allocation/identity window.
    python3 -I -B - "${RUNTIME_MANAGER}" "${TEST_ROOT}" <<'EOF_RUNTIME_SIGNAL_TEST'
from pathlib import Path
import errno
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

runtime_manager = Path(sys.argv[1])
root = Path(tempfile.mkdtemp(prefix='runtime-signals.', dir=sys.argv[2]))
body = r'''#!/usr/bin/env bash
# shellcheck disable=SC1090 # The fixture passes a function-only runtime copy.
source "${1}"
case_root=${2}
requested_signal=${3}
slot=${4}
phase=${5}
component=${6}
SCRIPT_DIR=${7}
RUNTIME_ROOT="${case_root}/runtime"
LOCK_FILE="${RUNTIME_ROOT}/update.lock"
RUNTIME_LOCK_WAIT_SECONDS=1
RUNTIME_VALIDATE_TIMEOUT_SECONDS=5
YTDLP_ROOT="${RUNTIME_ROOT}/yt-dlp"
DENO_ROOT="${RUNTIME_ROOT}/deno"
YTDLP_ASSET='yt-dlp_linux'
DENO_ASSET='deno-x86_64-unknown-linux-gnu.zip'
YTDLP_CHANNEL_VERSION_PATTERN='^[0-9]{4}\.[0-9]{2}\.[0-9]{2}$'
YTDLP_RELEASE_REPOSITORY='yt-dlp/yt-dlp'
mkdir -m 0700 -- "${RUNTIME_ROOT}" "${YTDLP_ROOT}" "${DENO_ROOT}"
trap cleanup_runtime_manager EXIT
trap 'request_runtime_shutdown 129' HUP
trap 'request_runtime_shutdown 130' INT
trap 'request_runtime_shutdown 143' TERM
acquire_runtime_lock || exit 73
reuse_installed_ytdlp_version() { return 1; }
reuse_installed_deno_version() { return 1; }
save_paths() {
    printf '%s\n' "${work:-}" "${gpg_home:-}" "${staged:-}" >"${case_root}/paths"
}
run_curl() {
    save_paths
    if [[ ${phase} == foreground ]]; then
        run_child bash "${case_root}/writer.sh" "${case_root}" "${2}"
    fi
    return 7
}
inject_runtime_signal() {
    local target=''
    local kind=''
    [[ ${BASHPID} == "${RUNTIME_CLEANUP_OWNER_BASHPID}" ]] || return 0
    if [[ ${phase} == creation || ${phase} == repeat ]]; then
        [[ ${BASH_COMMAND} == "register_runtime_temporary ${slot} "* ]] || return 0
    elif [[ ${phase} == replacement ]]; then
        [[ ${BASH_COMMAND} == finish_runtime_temp_registration &&
            -n ${RUNTIME_TEMP_PATHS[${slot}]:-} ]] || return 0
    else
        return 0
    fi
    trap - DEBUG
    save_paths
    if [[ ${phase} == replacement ]]; then
        target=${RUNTIME_TEMP_PATHS[${slot}]}
        kind=${RUNTIME_TEMP_KINDS[${slot}]}
        mv -- "${target}" "${case_root}/original-${slot}"
        if [[ ${kind} == directory ]]; then
            mkdir -m 0700 -- "${target}"
            printf 'foreign replacement\n' >"${target}/foreign.txt"
        else
            printf 'foreign replacement\n' >"${target}"
        fi
        printf '%s\n' "${target}" >"${case_root}/replacement"
    fi
    if [[ ${phase} == repeat ]]; then
        kill -HUP -- "${BASHPID}"
        kill -TERM -- "${BASHPID}"
    else
        kill -s "${requested_signal}" -- "${BASHPID}"
    fi
}
if [[ ${phase} != foreground && ${phase} != retirement ]]; then
    set -T
    trap inject_runtime_signal DEBUG
fi
if [[ ${slot} == staged ]]; then
    staged="${RUNTIME_ROOT}/.deno.$$.new"
    printf 'synthetic verified candidate\n' >"${case_root}/candidate"
    install_runtime_staged_file "${case_root}/candidate" "${staged}"
elif [[ ${component} == deno ]]; then
    bootstrap_deno_version '2.9.5'
else
    bootstrap_ytdlp_version '2026.07.04'
fi
printf 'FAIL: signal was not delivered\n' >&2
exit 99
'''

def lock_is_available(path):
    with path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

try:
    source = root/'runtime-functions.sh'
    source.write_text('\n'.join(runtime_manager.read_text().splitlines()[:-1])+'\n')
    harness = root/'harness.sh'
    harness.write_text(body)
    cases = []
    targets = [('yt-dlp', 'work'), ('deno', 'work'), ('yt-dlp', 'gpg'), ('deno', 'staged')]
    for component, slot in targets:
        cases.extend((component,slot,'creation',name) for name in ('HUP','INT','TERM'))
        cases.extend((component,slot,phase,'TERM') for phase in ('repeat','replacement'))
    cases.extend((component,'work','foreground',name) for component in ('yt-dlp','deno') for name in ('HUP','INT','TERM'))
    cases.extend(('yt-dlp','gpg','retirement',name) for name in ('HUP','INT','TERM'))
    for number,(component,slot,phase,name) in enumerate(cases):
        case = root/f'{number}-{component}-{slot}-{phase}-{name}'
        case.mkdir(mode=0o700)
        identity = None
        bin_dir=case/'bin';bin_dir.mkdir(mode=0o700)
        gpgconf=bin_dir/'gpgconf'
        gpgconf.write_text(r'''#!/usr/bin/env bash
printf 'gpg-start\n' >>"${MOCK_SIGNAL_CASE}/events"
if [[ -f ${MOCK_SIGNAL_CASE}/interrupt-shutdown && ! -f ${MOCK_SIGNAL_CASE}/ack ]]; then
    : >"${MOCK_SIGNAL_CASE}/ready"
    while [[ ! -f ${MOCK_SIGNAL_CASE}/ack ]]; do sleep 0.01; done
    printf 'gpg-failed\n' >>"${MOCK_SIGNAL_CASE}/events"
    exit 37
fi
sleep 0.15
printf 'gpg-done\n' >>"${MOCK_SIGNAL_CASE}/events"
''')
        gpgconf.chmod(0o755)
        if phase == 'retirement':
            (case/'interrupt-shutdown').touch()
        (case/'writer.sh').write_text(r'''#!/usr/bin/env bash
trap '' HUP INT TERM
printf 'ready\n' >"${1}/ready"
sleep 0.4
printf 'late write\n' >"${2}"
printf 'write-complete\n' >>"${1}/events"
exit 7
''')
        env=dict(os.environ,PATH=str(bin_dir)+os.pathsep+os.environ['PATH'],MOCK_SIGNAL_CASE=str(case))
        process=subprocess.Popen(['bash',str(harness),str(source),str(case),name,slot,phase,component,str(runtime_manager.parent)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
        try:
            if phase in ('foreground', 'retirement'):
                deadline=time.monotonic()+3
                while not (case/'ready').exists():
                    assert process.poll() is None, (component,slot,phase,name,'exited before readiness')
                    assert time.monotonic()<deadline, 'foreground readiness timeout'
                    time.sleep(.005)
                assert not lock_is_available(case/'runtime/update.lock'), 'runtime lock not held before signal'
                if phase == 'retirement':
                    work, home = map(Path, (case/'paths').read_text().splitlines()[:2])
                    assert work.is_dir() and home.is_dir() and not home.is_symlink()
                    identity = home.lstat()
                process.send_signal(getattr(signal,'SIG'+name))
                if phase == 'retirement':
                    (case/'ack').touch()
            if phase == 'foreground':
                time.sleep(.05)
                assert not lock_is_available(case/'runtime/update.lock'), 'runtime lock released while child was writing'
                if component == 'yt-dlp':
                    deadline=time.monotonic()+3
                    while not (case/'events').exists() or 'gpg-start' not in (case/'events').read_text():
                        assert time.monotonic()<deadline, 'cleanup readiness timeout'
                        time.sleep(.005)
                    assert not lock_is_available(case/'runtime/update.lock'), 'runtime lock released before cleanup finished'
            stdout,stderr=process.communicate(timeout=5)
            expected=129 if phase=='repeat' else 128+getattr(signal,'SIG'+name)
            assert process.returncode==expected, (component,slot,phase,name,process.returncode,stdout,stderr)
            assert lock_is_available(case/'runtime/update.lock'), 'runtime lock was not released after cleanup'
            paths=[Path(line) for line in (case/'paths').read_text().splitlines() if line]
            if phase == 'retirement':
                # A second shutdown would succeed and hide the original refusal.
                events = (case/'events').read_text().splitlines()
                assert events == ['gpg-start', 'gpg-failed'], events
                assert 'preserving the temporary GnuPG home because agent shutdown failed' in stderr
                assert not stdout and paths == [work, home]
                assert not home.is_symlink() and os.path.samestat(identity, home.stat())
                paths = [work]
            replacement=Path((case/'replacement').read_text().strip()) if phase=='replacement' else None
            for path in paths:
                if path==replacement:
                    content=path/'foreign.txt' if path.is_dir() else path
                    assert content.read_text()=='foreign replacement\n'
                    assert 'preserving an identity-changed runtime temporary path' in stderr
                else:
                    assert not path.exists() and not path.is_symlink(), (component,slot,phase,name,'orphan',str(path),stderr)
            if phase=='foreground':
                events=(case/'events').read_text().splitlines()
                assert events[0]=='write-complete', events
                if component=='yt-dlp':
                    assert events==['write-complete','gpg-start','gpg-done'],events
            print(f'PASS: {component} {slot} {phase} {name}, status {expected}')
        finally:
            if process.poll() is None:
                process.kill();process.communicate(timeout=5)
            if (case/'paths').exists():
                for line in (case/'paths').read_text().splitlines():
                    if line.startswith('/tmp/.yt-dlp-gpg.'):
                        path=Path(line)
                        if phase == 'retirement':
                            # The mock agent leaves an empty home. Never sweep a replacement.
                            primary = sys.exception()
                            try:
                                if identity is not None and os.path.samestat(identity, path.lstat()):
                                    path.rmdir()
                            except FileNotFoundError:
                                pass
                            except OSError as exc:
                                if primary is None:
                                    raise
                                primary.add_note(f'GnuPG fixture cleanup failed: {exc}')
                        elif path.is_dir() and not path.is_symlink():
                            shutil.rmtree(path)
    partial_case = root/'partial-install'
    partial_case.mkdir(mode=0o700)
    occupied = partial_case/'.occupied.new'
    occupied.write_bytes(b'old staged file\n')
    directory = partial_case/'.directory.new'
    directory.mkdir()
    dangling = partial_case/'.dangling.new'
    dangling.symlink_to('absent')
    linked = partial_case/'linked'
    linked.symlink_to('candidate')
    fifo = partial_case/'fifo'
    os.mkfifo(fifo, 0o600)
    loop = partial_case/'loop'
    loop.symlink_to('loop')
    entries = (occupied, directory, dangling, linked, fifo, loop)
    identities = [path.lstat() for path in entries]
    lookup = r'''source "$1" || exit 78
# Bash can drop a pending HUP at a loop-ending continue. Watch the two
# lookup functions on real paths, without depending on source line numbers.
declare -ft validate_runtime_path_chain publish_activation_previous || exit 79
trap '[[ $BASH_COMMAND != continue ]] || exit 80' DEBUG
resolved_home=untouched active_target=untouched
chain_status=0 home_status=0 current_status=0 previous_status=0 recovery_status=0
validate_runtime_path_chain "$2/child" || chain_status=$?
canonicalize_runtime_data_home "$2/child" resolved_home || home_status=$?
read_runtime_link "$2" current active_target || current_status=$?
# Inspect previous itself without an earlier failure on a candidate directory.
publish_activation_previous "$2" '' '' || previous_status=$?
recover_activation_transaction "$2" || recovery_status=$?
printf '%s\0' "${chain_status}" "${home_status}" "${current_status}" \
    "${previous_status}" "${recovery_status}" "${resolved_home}" "${active_target}"
'''

    temporary_lookup = r'''source "$1" || exit 78
register_runtime_temporary work "$PWD/parent/work" directory || exit 79
fd=${RUNTIME_TEMP_FDS[work]}
if [[ $2 == absent ]]; then
    rmdir -- parent/work || exit 80
else
    mv -- parent saved && ln -s parent parent || exit 81
fi
status=0
remove_runtime_temporary work || status=$?
[[ ! -L /proc/$$/fd/$fd && -z ${RUNTIME_TEMP_PATHS[work]+x} &&
    -z ${RUNTIME_TEMP_IDENTITIES[work]+x} && -z ${RUNTIME_TEMP_FDS[work]+x} &&
    -z ${RUNTIME_TEMP_KINDS[work]+x} ]] || exit 82
exit "$status"
'''
    for condition, code, fault in (('absent', 0, errno.ENOENT), ('loop', 1, errno.ELOOP)):
        case = partial_case / ('temporary-' + condition)
        work = case / 'parent' / 'work'
        work.mkdir(parents=True, mode=0o700)
        original = work.lstat()
        result = subprocess.run(['bash', '-c', temporary_lookup, 'bash', str(source), condition],
                                cwd=case, capture_output=True, timeout=5)
        try:
            work.lstat()
        except OSError as error:
            if error.errno != fault:
                raise
        else:
            raise AssertionError('temporary lookup fault was not reached')
        message = b'Warning: unable to confirm removal of a runtime temporary path.\n' if code else b''
        if (result.returncode, result.stdout, result.stderr) != (code, b'', message):
            raise AssertionError(('temporary cleanup verdict', condition, result.returncode, result.stderr))
        if code and not os.path.samestat(original, (case / 'saved' / 'work').lstat()):
            raise AssertionError('temporary lookup error changed the registered directory')

    # Reenter just before the status write. The inner handler must not exit
    # or store a transient second status during registration.
    nested_shutdown = r'''source "$1" || exit 78
RUNTIME_TEMP_REGISTRATION_ACTIVE=$2
declare -ft request_runtime_shutdown
trap 'if [[ ${FUNCNAME[0]-} == request_runtime_shutdown &&
            $BASH_COMMAND == RUNTIME_REQUESTED_EXIT_STATUS=* ]]; then
    trap - DEBUG
    request_runtime_shutdown 129
    printf "nested <%s>\n" "$RUNTIME_REQUESTED_EXIT_STATUS"
fi' DEBUG
request_runtime_shutdown 143
printf "deferred\n"
finish_runtime_temp_registration
exit 82
'''
    for deferred in ('true', 'false'):
        result = subprocess.run(['bash', '-c', nested_shutdown, 'bash', str(source), deferred],
                                cwd=partial_case, capture_output=True, timeout=5)
        expected = b'nested <>\n' + (b'deferred\n' if deferred == 'true' else b'')
        if (result.returncode, result.stdout, result.stderr) != (143, expected, b''):
            raise AssertionError(('nested shutdown', deferred, result.returncode, result.stdout, result.stderr))

    shutdown_handoff = r'''source "$1" || exit 78
record_status() { return "$1"; }
on_exit() {
    # Inject a different signal before the first cleanup command. Restore
    # the original exit status exactly as the production EXIT trap sees it.
    [[ $BASHPID == "$RUNTIME_CLEANUP_OWNER_BASHPID" ]] || exit 79
    printf 'handoff %s\n' "$1"
    builtin kill -s HUP -- "$BASHPID" || exit 80
    record_status "$1"
    cleanup_runtime_manager
}
remove_runtime_temporary() { printf '%s\n' "$1"; }
release_runtime_lock() { printf 'unlock\n'; }
trap 'on_exit "$?"' EXIT
trap 'request_runtime_shutdown 143' TERM
trap 'request_runtime_shutdown 129' HUP
RUNTIME_TEMP_REGISTRATION_ACTIVE=$2
builtin kill -s TERM -- "$BASHPID" || exit 81
finish_runtime_temp_registration
exit 82
'''
    for deferred in ('true', 'false'):
        result = subprocess.run(['bash', '-c', shutdown_handoff, 'bash', str(source), deferred],
                                cwd=partial_case, capture_output=True, timeout=5)
        if (result.returncode, result.stdout, result.stderr) != (143, b'handoff 143\nstaged\ngpg\nwork\nunlock\n', b''):
            raise AssertionError(('shutdown handoff', deferred, result.returncode, result.stdout, result.stderr))

    # A first shutdown request after saving an ordinary EXIT status must
    # not skip any slot. Inject just before the ownership test.
    entry = root / 'exit-interruption.sh'
    guard = '    [[ ${BASHPID} == "${RUNTIME_CLEANUP_OWNER_BASHPID}" ]] || return 0'
    fixture = source.read_text()
    if fixture.count(guard) != 1:
        raise AssertionError('missing or ambiguous owner guard')
    entry.write_text(fixture.replace(guard, r'''
    printf 'entered\n'
    builtin kill -s HUP -- "$BASHPID" || exit 80
''' + guard))
    ordinary_exit = r'''source "$1" || exit 78
remove_runtime_temporary() {
    printf '%s\n' "$1"
    finish_runtime_temp_registration
}
release_runtime_lock() { printf 'unlock\n'; }
trap cleanup_runtime_manager EXIT
trap 'request_runtime_shutdown 129' HUP
exit "$2"
'''
    for status in (0, 42):
        result = subprocess.run(['bash', '-c', ordinary_exit, 'bash', str(entry), str(status)],
                                cwd=partial_case, capture_output=True, timeout=5)
        if (result.returncode, result.stdout, result.stderr) != (status, b'entered\nstaged\ngpg\nwork\nunlock\n', b''):
            raise AssertionError(('ordinary exit', status, result.returncode, result.stdout, result.stderr))

    # Use main's EXIT trap and deliver HUP before the first local.
    early_exit = r'''source "$1" || exit 78
requested_status=$2
initialize_runtime_layout() { return 0; }
initialize_runtime_policy() { return 0; }
initialize_runtime_platform() { return 0; }
prepare_runtime_storage() { return 0; }
interrupt_entry() {
    [[ ${FUNCNAME[1]:-} == cleanup_runtime_manager ]] || return 0
    trap - DEBUG
    printf 'entered\n'
    builtin kill -s HUP -- "$BASHPID" || exit 80
}
dispatch_runtime_command() {
    [[ $1 == require ]] || exit 82
    set -T
    trap interrupt_entry DEBUG
    exit "$requested_status"
}
remove_runtime_temporary() {
    bash -c '[[ ! -v RUNTIME_TEMP_REGISTRATION_ACTIVE ]]' || exit 81
    printf '%s\n' "$1"
}
release_runtime_lock() { printf 'unlock\n'; }
main require
'''
    for status in (0, 42):
        result = subprocess.run(['bash', '-c', early_exit, 'bash', str(source), str(status)],
                                cwd=partial_case, capture_output=True, timeout=5)
        if (result.returncode, result.stdout, result.stderr) != (status, b'entered\nstaged\ngpg\nwork\nunlock\n', b''):
            raise AssertionError(('early exit', status, result.returncode, result.stdout, result.stderr))

    diagnostic_probe = r'''source "$1" || exit 78
case $2 in
    registry)
        export HOME="$PWD"
        record_runtime_data_home "$HOME/custom"
        ;;
    path-*)
        fault=$2
        stat() {
            if [[ $4 == "$PWD/work" && $2 != '%u:%a' ]]; then
                printf 'unexpected format\n' >>hit
                return 90
            fi
            case "$fault:$2:$4" in
                path-empty:%u:/)
                    printf 'refused\n' >>hit
                    return 0
                    ;;
                path-root:%u:/|path-inspect:%u:%a:"$PWD/work"|path-optional:%u:%a:"$PWD/work")
                    # Plausible output must not hide a failure or expose raw stderr.
                    command stat "$@" || exit 90
                    printf 'refused\n' >>hit
                    printf 'private stat diagnostic\n' >&2
                    return 91
                    ;;
                path-*:%u:%a:"$PWD/work")
                    printf 'refused\n' >>hit
                    case $fault in
                        path-unpaired) printf '755\n' ;;
                        path-owner) printf ':700\n' ;;
                        path-mode) printf '%s:\n' "$EUID" ;;
                        path-extra) printf '%s:700:700\n' "$EUID" ;;
                        *) exit 92 ;;
                    esac
                    return 0
                    ;;
            esac
            command stat "$@"
        }
        requirement=required
        [[ $fault != path-optional ]] || requirement=optional
        validate_runtime_path_chain "$PWD/work" "$requirement"
        ;;
    ensure|rollback)
        YTDLP_ROOT="$PWD"
        DENO_ROOT="$PWD"
        acquire_runtime_lock_or_use_active() { printf -v "$1" true; }
        acquire_runtime_lock() { return 0; }
        run_child() { printf 'refused\n' >hit; return 91; }
        recover_invalid_active_runtimes() { exit 94; }
        rollback_component() { exit 95; }
        if [[ $2 == ensure ]]; then ensure_runtime_locked; else rollback_runtime_locked deno; fi
        ;;
    type)
        register_runtime_temporary staged "$PWD/link" regular-file
        ;;
    *)
        register_runtime_temporary work "$PWD/work" directory || exit 79
        export PATH="$PWD:$PATH"
        status=0
        remove_runtime_temporary work || status=$?
        remove_runtime_temporary work || exit 80
        exit "$status"
        ;;
esac
'''
    recovery_error = 'Error: unable to recover an interrupted runtime activation.\n'
    root_error = 'Error: unable to verify filesystem root ownership for the managed runtime.\n'
    component_error = 'Error: unable to inspect managed-runtime directory ownership or permissions.\n'
    for fault, status, message in (
            ('path-root', 73, root_error), ('path-empty', 73, root_error),
            ('path-inspect', 73, component_error), ('path-optional', 73, ''),
            ('path-unpaired', 73, component_error),
            ('path-owner', 73, 'Error: managed-runtime path component has an unexpected owner: {work}\n'),
            ('path-mode', 73, 'Error: unable to validate managed-runtime path permissions: {work}\n'),
            ('path-extra', 73, 'Error: unable to validate managed-runtime path permissions: {work}\n'),
            ('registry', 0, 'Error: runtime-location registry parent did not resolve to a safe absolute non-root path.\n'
                            'Warning: unsafe runtime-location registry parent; RPM final-erase cleanup may not discover a custom XDG_DATA_HOME.\n'),
            ('ensure', 1, recovery_error), ('rollback', 1, recovery_error),
            ('type', 73, 'Warning: preserving an unauthenticated runtime temporary path.\n'),
            ('stat', 1, 'Warning: unable to verify runtime temporary identity; preserving the entry.\n'),
            ('rm', 1, 'Warning: unable to remove a runtime temporary path.\n')):
        case = partial_case / ('diagnostic-' + fault)
        case.mkdir(mode=0o700)
        work = case / 'work'
        work.mkdir()
        original = work.lstat()
        (case / 'link').symlink_to('work')
        (case / '.local').mkdir()
        (case / '.local/share').symlink_to('unsafe\n')
        if fault in ('stat', 'rm'):
            tool = case / fault
            tool.write_text('#!/usr/bin/env bash\nprintf "refused\\n" >>hit\nexit 91\n')
            tool.chmod(0o700)
        result = subprocess.run(['bash', '-c', diagnostic_probe, 'bash', str(source), fault],
                                cwd=case, capture_output=True, text=True, timeout=5)
        must_refuse = fault.startswith('path-') or fault in ('ensure', 'rollback', 'stat', 'rm')
        if must_refuse and (case / 'hit').read_bytes() != b'refused\n':
            raise AssertionError(('expected exactly one refusal', fault))
        message = message.format(work=work.resolve())
        if (result.returncode, result.stdout, result.stderr) != (status, '', message):
            raise AssertionError(('runtime diagnostic', fault, result.returncode, result.stderr))
        if not os.path.samestat(original, work.lstat()) or os.readlink(case / 'link') != 'work':
            raise AssertionError(('runtime diagnostic changed the entry', fault))

    capture_probe = r'''source "$1" || exit 78
RUNTIME_ROOT="$PWD"
exec_timed() { printf 'ok'; }
capture_bounded_timed_output reply witness 2 true
'''
    for tool, status, message in (
            ('mktemp', 73, 'unable to create a private capture for witness.'),
            ('rm', 70, 'unable to remove the private capture for witness.')):
        case = partial_case / ('capture-' + tool)
        case.mkdir(mode=0o700)
        shim = case / tool
        shim.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "${!#}" >hit\nprintf "%s\\n" "${!#}" >&2\nexit 91\n')
        shim.chmod(0o700)
        result = subprocess.run(['bash', '-c', 'export PATH="$PWD:$PATH"\n' + capture_probe, 'bash', str(source)],
                                cwd=case, capture_output=True, timeout=5)
        if not (case / 'hit').read_bytes().split(b'/')[-1].startswith(b'.runtime-probe.'):
            raise AssertionError(('capture fault not reached', tool))
        if (result.returncode, result.stdout, result.stderr) != (status, b'', f'Error: {message}\n'.encode()):
            raise AssertionError(('private capture diagnostic', tool, result.returncode))

    # A failed read of the active link must not roll back a healthy update.
    recovery_probe = r'''source "$1" || exit 78
YTDLP_ROOT="$PWD"
YTDLP_ASSET=asset
failures=$2
readlink() {
    if [[ ! -e attempted || $failures == 2 ]]; then
        : >attempted
        printf 'partial'
        return 1
    fi
    command readlink "$@"
}
validate_installed_runtime() { [[ $2 == "$PWD/new/asset" ]]; }
reuse_installed_ytdlp_version() { exit 91; }
bootstrap_ytdlp() { exit 92; }
recover_invalid_active_runtime yt-dlp
'''
    for link, count, status in (('current', 1, 0), ('current', 2, 1), ('previous', 2, 1)):
        case = partial_case / f'read-{link}-{count}'
        (case / 'new').mkdir(parents=True)
        asset = case / 'new/asset'
        asset.touch(mode=0o700)
        (case / link).symlink_to('new')
        result = subprocess.run(['bash', '-c', recovery_probe, 'bash', str(source), str(count)],
                                cwd=case, capture_output=True, timeout=5)
        if not (case / 'attempted').is_file() or result.returncode != status or result.stdout:
            raise AssertionError(('automatic recovery after a failed link read', link, count, result.returncode))
        if result.stderr.count(b'unable to read runtime link:') != status:
            raise AssertionError(('runtime link diagnostic', link, count))

    preflight = r'''source "$1" || exit 78
DENO_ROOT="$PWD"
RUNTIME_ROOT="$PWD"
reuse_installed_deno_version() { return 1; }
fault=${2:-create}
DENO_ASSET=fixture
create_runtime_temporary() {
    printf 'create %s\n' "$RUNTIME_TEMP_REGISTRATION_ACTIVE" >>started || exit 91
    printf '%s\n' "$PWD/work"
    [[ $fault != create ]] || return 93
}
register_runtime_temporary() {
    [[ $1 == work && $2 == "$PWD/work" && $3 == directory ]] || exit 92
    [[ $fault != pending ]] || request_runtime_shutdown 143
    printf 'register %s\n' "$RUNTIME_TEMP_REGISTRATION_ACTIVE" >>started || exit 93
    return 73
}
run_curl() { exit 94; }
status=0
bootstrap_deno_version 2.8.0 || status=$?
[[ $RUNTIME_TEMP_REGISTRATION_ACTIVE == false ]] || exit 95
exit "$status"
'''
    for leaf, diagnostic in (('previous', b'not a symbolic link'), ('2.8.0/deno', b'unsupported installed')):
        case = partial_case / ('blocked-' + Path(leaf).name)
        (case / leaf).mkdir(parents=True)
        result = subprocess.run(['bash', '-c', preflight, 'bash', str(source)], cwd=case,
                                capture_output=True, timeout=5)
        if result.returncode != 1 or diagnostic not in result.stderr or (case / 'started').exists():
            raise AssertionError(('unusable runtime destination', leaf, result.returncode))

    # A plausible directory name cannot override the allocator's failure.
    for fault, status in (('create', 1), ('register', 1), ('pending', 143)):
        case = partial_case / ('allocation-' + fault)
        (case / 'work').mkdir(parents=True, mode=0o700)
        result = subprocess.run(['bash', '-c', preflight, 'bash', str(source), fault],
                                cwd=case, capture_output=True, timeout=5)
        events = b'create true\n' + (b'' if fault == 'create' else b'register true\n')
        if ((result.returncode, result.stdout, result.stderr) != (status, b'', b'')
                or (case / 'started').read_bytes() != events):
            raise AssertionError(('bootstrap registration', fault, result.returncode, result.stderr))

    repair = r'''source "$1" || exit 78
check_runtime_download_paths "$PWD" 2.8.0 Deno || exit 81
activate_version "$PWD" 2.8.0 || exit 82
'''
    case = partial_case / 'same-version'
    (case / '2.8.0').mkdir(parents=True)
    (case / 'current').symlink_to('2.8.0')
    (case / 'previous').symlink_to('../unusable')
    original_links = [(case / name).lstat() for name in ('current', 'previous')]
    result = subprocess.run(['bash', '-c', repair, 'bash', str(source)], cwd=case, capture_output=True, timeout=5)
    if result.returncode or result.stdout or result.stderr or (case / '.activation-journal').exists():
        raise AssertionError(('same-version repair', result.returncode, result.stderr))
    for name, old_link in zip(('current', 'previous'), original_links, strict=True):
        if not os.path.samestat(old_link, (case / name).lstat()):
            raise AssertionError(('repair replaced a runtime link', name))

    unavailable = r'''source "$1" || exit 78
DENO_ROOT="$PWD"
runtime_entry_is_absent() { return 1; }
reuse_installed_deno_version() { exit 91; }
bootstrap_deno() { exit 92; }
if [[ $2 == rollback ]]; then
    rollback_component deno remember
else
    recover_invalid_active_runtime deno
fi
'''
    case = partial_case / 'unknown-current'
    case.mkdir()
    (case / 'previous').symlink_to('2.8.0')
    for action in ('rollback', 'recover'):
        result = subprocess.run(['bash', '-c', unavailable, 'bash', str(source), action],
                                cwd=case, capture_output=True, timeout=5)
        if (result.returncode, result.stdout, result.stderr) != (
                1, b'', b'Error: unable to inspect the current runtime link.\n'):
            raise AssertionError(('inconclusive link inspection', action, result.returncode, result.stderr))

    # A missing active version requires looking up previous. An inconclusive
    # lookup must stop automatic recovery before a fresh installation.
    case = partial_case / 'unknown-previous'
    case.mkdir()
    (case / 'current').symlink_to('2.8.1')
    result = subprocess.run(['bash', '-c', unavailable, 'bash', str(source), 'recover'],
                            cwd=case, capture_output=True, timeout=5)
    if (result.returncode != 1 or result.stdout
            or b'Error: unable to inspect the previous runtime link.' not in result.stderr.splitlines()
            or b'installing a fresh' in result.stderr):
        raise AssertionError(('inconclusive previous lookup', result.returncode, result.stderr))

    def check_runtime_lookup(parent, expected_errno):
        for leaf in ('child', 'current', 'previous', '.activation-journal'):
            try:
                (parent / leaf).lstat()
            except OSError as error:
                if error.errno != expected_errno:
                    raise
            else:
                raise AssertionError('runtime lookup fault was not reached')
        if expected_errno == errno.ENOENT:
            expected = ('0', '0', '0', '0', '0', str(parent / 'child'), '')
        else:
            expected = ('73', '73', '1', '1', '1', 'untouched', 'untouched')
        result = subprocess.run(['bash', '-c', lookup, 'bash', str(source), str(parent)],
                                capture_output=True, timeout=5)
        if result.returncode == 80:
            raise AssertionError('runtime lookup reached a continue that can drop HUP')
        if result.returncode or result.stdout != b''.join(os.fsencode(value) + b'\0' for value in expected):
            raise AssertionError(f'unexpected runtime lookup result for {errno.errorcode[expected_errno]}')

    parent = partial_case.resolve(strict=True) / 'lookup'
    parent.mkdir(mode=0o700)
    check_runtime_lookup(parent, errno.ENOENT)
    # A looping parent forces a lookup error even with permission to bypass mode bits.
    check_runtime_lookup(parent.parent / 'loop', errno.ELOOP)
    (parent / 'child').mkdir(mode=0o700)
    links = (parent / 'current', parent / 'previous')
    for link in links:
        link.symlink_to('child')
    saved = [link.lstat() for link in links]
    journal = parent / '.activation-journal'
    payload = b'old=-\nprevious=child\nnew=child\n'
    journal.write_bytes(payload)
    original_journal = journal.lstat()
    parent.chmod(0o600)
    try:
        if os.geteuid() != 0 or not os.access(parent, os.X_OK):
            check_runtime_lookup(parent, errno.EACCES)
    finally:
        parent.chmod(0o700)
    for link, before in zip(links, saved, strict=True):
        if not os.path.samestat(before, link.lstat()) or os.readlink(link) != 'child':
            raise AssertionError('runtime lookup changed an activation link')
    if not os.path.samestat(original_journal, journal.lstat()) or journal.read_bytes() != payload:
        raise AssertionError('runtime lookup changed the activation journal')
    # The component directory and the two links remain searchable. Only
    # the complete path of the existing rollback target exceeds PATH_MAX.
    deep = parent.parent / 'long'
    deep.mkdir(mode=0o700)
    remaining = os.pathconf(deep, 'PC_PATH_MAX') - 100 - len(os.fsencode(deep))
    while remaining > 0:
        step = min(180, remaining)
        if remaining - step == 1:
            step -= 1
        deep /= 'd' * (step - 1)
        deep.mkdir(mode=0o700)
        remaining -= step
    target = 'v' * 146
    descriptor = os.open(deep, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.mkdir(target, 0o700, dir_fd=descriptor)
        version = os.stat(target, dir_fd=descriptor, follow_symlinks=False)
        try:
            (deep / target).lstat()
        except OSError as error:
            if error.errno != errno.ENAMETOOLONG:
                raise
        else:
            raise AssertionError('rollback target inspection fault was not reached')
        (deep / 'active').mkdir(mode=0o700)
        pointers = (deep / 'current', deep / 'previous')
        for link, value in zip(pointers, ('active', target), strict=True):
            link.symlink_to(value)
        journal_path = deep / '.activation-journal'
        records = f'old=-\nprevious={target}\nnew=active\n'.encode('ascii')
        journal_path.write_bytes(records)
        receipts = [path.lstat() for path in (*pointers, journal_path)]
        probe = 'source "$1" || exit 78; recover_activation_transaction "$2"'
        result = subprocess.run(['bash', '-c', probe, 'bash', source, deep], capture_output=True, timeout=5)
        diagnostic = b'Error: unable to confirm that the previous runtime target is unusable.\n'
        if result.returncode != 1 or result.stdout or result.stderr != diagnostic:
            raise AssertionError('unexpected rollback inspection verdict')
        for path, receipt in zip((*pointers, journal_path), receipts, strict=True):
            if not os.path.samestat(receipt, path.lstat()):
                raise AssertionError('rollback inspection replaced an activation entry')
        if (journal_path.read_bytes() != records or tuple(map(os.readlink, pointers)) != ('active', target)
                or not os.path.samestat(version, os.stat(target, dir_fd=descriptor, follow_symlinks=False))):
            raise AssertionError('rollback inspection changed the recorded state')
    finally:
        os.close(descriptor)
    # Keep the root searchable while even the shortest reserved name
    # exceeds PATH_MAX. Relative access independently proves it exists.
    tight = deep / ('e' * 93)
    tight.mkdir(mode=0o700)
    descriptor = os.open(tight, os.O_DIRECTORY | os.O_RDONLY)
    try:
        for name in ('current', 'previous'):
            os.symlink('existing', name, dir_fd=descriptor)
        with os.fdopen(os.open('.activation-journal', os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                               0o600, dir_fd=descriptor), 'wb') as stream:
            stream.write(payload)
        saved = {}
        for name in ('current', 'previous', '.activation-journal'):
            saved[name] = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            try:
                (tight / name).lstat()
            except OSError as error:
                if error.errno != errno.ENAMETOOLONG:
                    raise
            else:
                raise AssertionError(f'lookup fault missed for {name}')
        reserved = r'''source "$1" || exit 78
[[ -d $2 && ! -L $2 && -x $2 ]] || exit 82
active_target=untouched
read_runtime_link "$2" current active_target
[[ $? == 1 && ${active_target} == untouched ]] || exit 83
publish_activation_previous "$2" '' ''
[[ $? == 1 ]] || exit 84
recover_activation_transaction "$2"
[[ $? == 1 ]] || exit 85
'''
        result = subprocess.run(['bash', '-c', reserved, 'bash', source, tight], capture_output=True, timeout=5)
        if result.returncode or result.stdout or result.stderr != b'Error: unable to inspect the current runtime link.\n':
            raise AssertionError(('uninspectable runtime entry', result.returncode, result.stderr))
        for name, receipt in saved.items():
            if not os.path.samestat(receipt, os.stat(name, dir_fd=descriptor, follow_symlinks=False)):
                raise AssertionError(f'lookup fault replaced {name}')
        with os.fdopen(os.open('.activation-journal', os.O_RDONLY, dir_fd=descriptor), 'rb') as stream:
            if stream.read() != payload:
                raise AssertionError('lookup fault changed journal bytes')
    finally:
        os.close(descriptor)
    # A symlink to a real directory is inspectable but never eligible.
    fallback = parent.parent / 'fallback'
    fallback.mkdir(mode=0o700)
    for name in ('active', 'usable'):
        (fallback / name).mkdir(mode=0o700)
    (fallback / 'indirect').symlink_to('active')
    (fallback / 'current').symlink_to('active')
    (fallback / 'previous').symlink_to('indirect')
    record = fallback / '.activation-journal'
    record.write_bytes(b'old=indirect\nprevious=usable\nnew=active\n')
    result = subprocess.run(['bash', '-c', probe, 'bash', source, fallback], capture_output=True, timeout=5)
    if (result.returncode or result.stdout or result.stderr or os.path.lexists(record)
            or os.readlink(fallback / 'previous') != 'usable' or os.readlink(fallback / 'current') != 'active'):
        raise AssertionError('rollback recovery lost the eligible direct target')
    partial_install = r'''source "${1}"
RUNTIME_ROOT=${2}
trap cleanup_runtime_manager EXIT
# Compare real values first. A successful stat with missing or malformed
# output must never make two unverified identities look equal.
export LC_ALL=C.UTF-8
probe_fault=none
stat() {
    local target=''
    [[ ${LC_ALL} == C ]] || return 90
    case "$1:$2:$3:$4" in
        -c:%u:--:/) target=root ;;
        -Lc:%u:%a:%d:%i:--:"/proc/${RUNTIME_CLEANUP_OWNER_BASHPID}/fd/${LOCK_FD}") target=fd ;;
        -Lc:%d:%i:--:"${LOCK_FILE}") target=name ;;
    esac
    case "${probe_fault}:${target}" in
        owner:root|empty-fd:fd|empty-name:name|malformed:fd|malformed:name)
            printf '%s\n' "${target}" >>"${RUNTIME_ROOT}/hits" || exit 91
            if [[ ${probe_fault} == malformed ]]; then
                [[ ${target} != fd ]] || printf '%s:600:' "${EUID}"
                printf '12,3:45\n'
            fi
            return 0
            ;;
    esac
    command stat "$@"
}
LOCK_FILE="${RUNTIME_ROOT}/update.lock"
RUNTIME_LOCK_WAIT_SECONDS=1
ensure_private_directory "${RUNTIME_ROOT}/probes" || exit 92
validate_runtime_path_chain "${RUNTIME_ROOT}/probes" || exit 99
# A failed split must not authorize an unchecked directory chain.
split_calls=0
read() {
    [[ $# == 3 && $1 == -r && $2 == -a && $3 == components &&
        ${IFS} == / ]] || exit 100
    ((split_calls += 1))
    return 1
}
status=0
validate_runtime_path_chain "${RUNTIME_ROOT}/probes" || status=$?
[[ ${split_calls} == 1 && ${status} == 73 ]] || exit 101
unset -f read
validate_runtime_path_chain "${RUNTIME_ROOT}/probes" || exit 102
: >"${LOCK_FILE}" && chmod 0640 -- "${LOCK_FILE}" || exit 103
acquire_runtime_lock || exit 93
[[ $(command stat -c '%a' -- "${LOCK_FILE}") == 600 ]] || exit 104
for probe_fault in owner empty-fd empty-name malformed; do
    : >"${RUNTIME_ROOT}/hits" || exit 94
    status=0
    if [[ ${probe_fault} == owner ]]; then
        validate_runtime_path_chain "${RUNTIME_ROOT}/probes" || status=$?
        [[ ${status} == 73 ]] || exit 95
    else
        runtime_lock_identity_is_safe true || status=$?
        [[ ${status} == 1 ]] || exit 96
    fi
    [[ -s ${RUNTIME_ROOT}/hits && ${LC_ALL} == C.UTF-8 ]] || exit 97
done
probe_fault=none
runtime_lock_identity_is_safe true || exit 98
release_runtime_lock
install_calls=0
install() {
    ((install_calls += 1))
    # Only a completed copy may trigger the simulated partial-install error.
    command install "$@" || exit 86
    [[ -f ${!#} && ! -L ${!#} ]] || exit 87
    cmp -s -- "${RUNTIME_ROOT}/candidate" "${!#}" || exit 88
    ((install_calls != 1))
}
printf 'candidate bytes\n' >"${RUNTIME_ROOT}/candidate" || exit 80
# A loop in a parent component forces a real lookup error even as root.
# A link at the final name, including one to identical bytes, is replaceable.
# Fail immediately if a regression would let cmp block on the FIFO.
cmp() { exit 106; }
for entry in absent linked .dangling.new fifo loop/asset .directory.new; do
    status=0
    retain_identical_runtime_file "${RUNTIME_ROOT}/candidate" \
        "${RUNTIME_ROOT}/${entry}" || status=$?
    case ${entry} in
        loop/asset | .directory.new) [[ ${status} == 2 ]] || exit 103 ;;
        *) [[ ${status} == 1 ]] || exit 104 ;;
    esac
done 2>"${RUNTIME_ROOT}/inspection-errors" || exit 105
unset -f cmp
for entry in .occupied.new .directory.new .dangling.new; do
    status=0
    install_runtime_staged_file "${RUNTIME_ROOT}/candidate" \
        "${RUNTIME_ROOT}/${entry}" || status=$?
    [[ ${status} == 73 && ${install_calls} == 0 &&
        -z ${RUNTIME_TEMP_PATHS[staged]:-} ]] || exit 85
done
status=0
install_runtime_staged_file "${RUNTIME_ROOT}/candidate" \
    "${RUNTIME_ROOT}/.first.new" || status=$?
[[ ${status} == 1 && -z ${RUNTIME_TEMP_PATHS[staged]:-} &&
    ! -e ${RUNTIME_ROOT}/.first.new ]] || exit 81
install_runtime_staged_file "${RUNTIME_ROOT}/candidate" \
    "${RUNTIME_ROOT}/.second.new" || exit 82
remove_runtime_temporary staged || exit 83
[[ ! -e ${RUNTIME_ROOT}/.second.new && ${install_calls} == 2 ]] || exit 84
# EXIT would otherwise hide a stale registration after the last component.
DENO_ROOT=${RUNTIME_ROOT}
validate_deno() {
    VALIDATED_DENO_VERSION=2.9.5
    [[ $1 == *.new ]] || return 0
    staged_copy=$1
    case ${failure} in
        probe) return 1 ;;
        version) VALIDATED_DENO_VERSION=2.9.4 ;;
    esac
}
mv() { [[ ${failure} != move ]] && command mv "$@"; }
activate_version() { :; }
for failure in probe version move success; do
    staged_copy='' status=0
    install_deno_candidate "${RUNTIME_ROOT}/candidate" 2.9.5 || status=$?
    [[ -n ${staged_copy} && ! -e ${staged_copy} && ! -L ${staged_copy} &&
        -z ${RUNTIME_TEMP_PATHS[staged]+x} ]] || exit 107
    if [[ ${failure} == success ]]; then
        [[ ${status} == 0 && -x ${DENO_ROOT}/2.9.5/deno ]] || exit 108
    else
        [[ ${status} == 1 && ! -e ${DENO_ROOT}/2.9.5/deno ]] || exit 109
    fi
done
printf 'staging cleanup complete\n' || exit 100
'''
    completed = subprocess.run(['bash','-c',partial_install,'bash',str(source),str(partial_case.resolve(strict=True))],
                               capture_output=True,text=True,timeout=5)
    if completed.returncode:
        raise AssertionError(('staging admission and cleanup',completed.returncode,completed.stderr))
    if completed.stdout != 'staging cleanup complete\n':
        raise AssertionError('missing or invalid final staging cleanup marker')
    if (partial_case/'inspection-errors').read_bytes() != (
            b'Error: unable to inspect the installed runtime entry.\n'
            b'Error: refusing to replace an unsupported installed runtime entry.\n'):
        raise AssertionError('unexpected runtime inspection diagnostics')
    for path, before in zip(entries, identities, strict=True):
        if not os.path.samestat(before, path.lstat()):
            raise AssertionError('existing runtime entry was replaced')
    if occupied.read_bytes() != b'old staged file\n' or list(directory.iterdir()) or os.readlink(dangling) != 'absent':
        raise AssertionError('staging collision changed an existing entry')
    print(f'{len(cases)} runtime temporary-lifecycle cases and partial-install cleanup passed')
finally:
    shutil.rmtree(root)
EOF_RUNTIME_SIGNAL_TEST
}

# Compare all five records as bytes. The here-string appends the single final LF.
assert_runtime_attestation() {
    (($# == 2)) || test_error 'assert_runtime_attestation requires a capture and label.'
    local capture=$1 label=$2 compare_status=0 expected=''

    printf -v expected \
        'runtime-contract=1\nyt-dlp-path=%s\nyt-dlp-version=2026.07.04\ndeno-path=%s\ndeno-version=2.9.5' \
        "${ytdlp_root}/2026.07.04/${HOST_YTDLP_ASSET}" "${deno_root}/2.9.5/deno"

    [[ -f ${capture} && ! -L ${capture} ]] || test_error "Cannot inspect ${label}."
    {
        cmp -s -- "${capture}" - || compare_status=$?
    } <<<"${expected}" || test_error "Cannot prepare the expected records for ${label}."
    case ${compare_status} in
        0) ;;
        1) fail "${label} differs from the five expected records" ;;
        *) test_error "Cannot compare ${label} (status=${compare_status})." ;;
    esac
}

test_runtime_admission() {
    local missing='' no_timeout="${TEST_ROOT}/no-timeout"
    local empty_home="${TEST_ROOT}/admission-home"
    local refused="${TEST_ROOT}/refused.stdout" diagnostic="${TEST_ROOT}/admission.stderr"
    local attestation="${TEST_ROOT}/admission.stdout"
    local required='Error: verified managed yt-dlp and Deno runtimes are required but are missing or invalid.'
    local unavailable='Error: yt-dlp runtime validation failed: no usable curl_cffi impersonation target.'
    local targets="${PROBE_LOG}.targets"
    local probes=$'yt-dlp:--version\nyt-dlp:--help\nyt-dlp:--list-impersonate-targets'
    local command_name command_path row quiet status=0
    local -a isolated=(
        env -i
        TMPDIR="${TEST_ROOT}"
        MOCK_CURL_LOG="${CURL_LOG}"
        MOCK_LOCK_LEAK_MARKER="${LOCK_LEAK_MARKER}"
        MOCK_RUNTIME_PROBE_LOG="${PROBE_LOG}"
    )

    # Restrict only the manager's PATH. The test driver still uses timeout
    # to bound the independent path lookup under a held lock.
    mkdir -- "${TEST_ROOT}/no-chmod" "${TEST_ROOT}/no-env" "${no_timeout}" "${empty_home}"
    for command_name in \
        bash chmod cmp curl env flock gpg gpgconf grep head install ln mkdir mktemp mv readlink realpath rm \
        python3 rpm sha256sum stat timeout uname unzip; do
        if [[ ${command_name} == curl ]]; then
            command_path="${MOCK_BIN}/curl"
        else
            command_path=$(type -P "${command_name}") || test_error "Cannot resolve ${command_name}."
        fi
        [[ ${command_path} == /* && -f ${command_path} && -x ${command_path} ]] \
            || test_error "Invalid command fixture for ${command_name}."
        for missing in chmod env; do
            if [[ ${command_name} != "${missing}" ]]; then
                ln -s -- "${command_path}" "${TEST_ROOT}/no-${missing}/${command_name}"
            fi
        done
        if [[ ${command_name} != timeout ]]; then
            ln -s -- "${command_path}" "${no_timeout}/${command_name}"
        fi
    done
    : >"${CURL_LOG}"
    : >"${PROBE_LOG}"
    : >"${refused}"
    quiet=$(capture_empty_mock_logs "${CURL_LOG}" "${PROBE_LOG}" "${refused}")
    for missing in chmod env; do
        status=0
        "${isolated[@]}" PATH="${TEST_ROOT}/no-${missing}" HOME="${empty_home}" XDG_DATA_HOME="${empty_home}/data" \
            "${RUNTIME_MANAGER}" require >>"${refused}" 2>"${diagnostic}" || status=$?
        assert_equals 127 "${status}" "missing ${missing} must fail before storage setup"
        assert_mock_receipt "${diagnostic}" "Error: required runtime-manager command is absent: ${missing}" \
            "missing ${missing} diagnostic"
        [[ ! -e ${empty_home}/data && ! -L ${empty_home}/data &&
            ! -e ${empty_home}/.local && ! -L ${empty_home}/.local ]] \
            || fail "missing ${missing} allowed runtime storage or registry creation"
    done

    status=0
    "${isolated[@]}" PATH="${no_timeout}" HOME="${empty_home}" XDG_DATA_HOME="${empty_home}/data" \
        "${RUNTIME_MANAGER}" require >>"${refused}" 2>"${diagnostic}" || status=$?
    assert_equals 69 "${status}" 'require without timeout reaches the empty runtime store'
    assert_mock_receipt "${diagnostic}" "${required}" 'empty runtime store diagnostic'
    [[ -d ${empty_home}/data/yt-dlp-aria2-downloader/runtime ]] \
        || fail 'require without timeout did not initialize runtime storage'
    assert_mock_logs_stayed_empty "${quiet}" 'unexpected network, probe or stdout before runtime discovery' \
        "${CURL_LOG}" "${PROBE_LOG}" "${refused}"

    # A usable row can follow an unavailable target in a padded table.
    # Require the complete attestation and every supervised probe without timeout.
    quiet=$(capture_empty_mock_logs "${CURL_LOG}" "${refused}")
    : >"${targets}"
    row=$'Client  OS  Source\nChrome-140 Linux curl_cffi (unavailable)\n  Safari-18.0\tMacos-15  curl_cffi\t'
    "${isolated[@]}" PATH="${no_timeout}" HOME="${HOME_DIR}" XDG_DATA_HOME="${DATA_HOME}" \
        MOCK_RUNTIME_SOURCE="${row}" "${RUNTIME_MANAGER}" prepare require >"${attestation}" 2>"${diagnostic}" \
        || fail 'usable impersonation target rejected without timeout'
    [[ -f ${diagnostic} && ! -s ${diagnostic} ]] || fail 'unexpected usable target diagnostic'
    assert_runtime_attestation "${attestation}" 'mixed impersonation targets'
    assert_mock_receipt "${targets}" "${row}" 'mixed target table emitted by the selected mock'
    assert_mock_receipt "${PROBE_LOG}" "${probes}"$'\ndeno:--version' 'successful runtime probe order'

    for row in \
        'WARNING: missing curl_cffi' \
        'WARNING missing curl_cffi' \
        'Chrome-140 Linux: curl_cffi' \
        'Chrome-140 Linux other_curl_cffi' \
        'Chrome-140 Linux curl_cffi_other' \
        'Chrome-140 Linux curl_cffi>=0.11' \
        'Chrome-140 Linux curl_cffi (unavailable)' \
        'Chrome-140 Linux curl_cffi (not available)' \
        'Chrome-140 Linux curl_cffi>=0.11 (unavailable)' \
        'Chrome-140 Linux curl_cffi extra'; do
        : >"${PROBE_LOG}"
        : >"${targets}"
        status=0
        "${runtime_env[@]}" MOCK_RUNTIME_SOURCE="${row}" "${RUNTIME_MANAGER}" prepare require \
            >>"${refused}" 2>"${diagnostic}" || status=$?
        assert_equals 69 "${status}" "reject invalid impersonation target: ${row}"
        assert_mock_receipt "${targets}" "${row}" "selected impersonation target for ${row}"
        assert_mock_receipt "${diagnostic}" "${unavailable}"$'\n'"${row}"$'\n'"${required}" \
            "target validation diagnostic for ${row}"
        assert_mock_receipt "${PROBE_LOG}" "${probes}" "rejection before Deno for ${row}"
    done
    assert_mock_logs_stayed_empty "${quiet}" 'network request or stdout on target refusal' \
        "${CURL_LOG}" "${refused}"
}

test_runtime_paths_and_locking() {
    local attested_version=''
    local curl_reference=''
    local actual_deno actual_ytdlp expected_ytdlp
    local fallback_status=0 lock_status=0
    local probe_count=0
    local path_status=0

    expected_ytdlp="${ytdlp_root}/2026.07.04/${HOST_YTDLP_ASSET}"
    actual_ytdlp=$("${runtime_env[@]}" "${RUNTIME_MANAGER}" path yt-dlp)
    [[ ${actual_ytdlp} == "${expected_ytdlp}" ]] || fail 'managed yt-dlp path is incorrect'
    actual_deno=$("${runtime_env[@]}" "${RUNTIME_MANAGER}" path deno)
    [[ ${actual_deno} == "${deno_root}/2.9.5/deno" ]] || fail 'managed Deno path is incorrect'

    : >"${CURL_LOG}"
    : >"${PROBE_LOG}"
    curl_reference=$(capture_empty_mock_logs "${CURL_LOG}")
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" prepare require >"${TEST_ROOT}/prepare-require.stdout"
    assert_runtime_attestation "${TEST_ROOT}/prepare-require.stdout" \
        'strict runtime preparation attestation'
    assert_mock_logs_stayed_empty "${curl_reference}" 'prepare require invoked the network' "${CURL_LOG}"
    probe_count=$(grep -Fxc -- 'yt-dlp:--version' "${PROBE_LOG}") \
        || probe_count=0
    assert_equals 1 "${probe_count}" \
        'prepare require yt-dlp version probe count'
    probe_count=$(grep -Fxc -- 'yt-dlp:--help' "${PROBE_LOG}") \
        || probe_count=0
    assert_equals 1 "${probe_count}" \
        'prepare require yt-dlp help probe count'
    probe_count=$(grep -Fxc -- 'yt-dlp:--list-impersonate-targets' "${PROBE_LOG}") \
        || probe_count=0
    assert_equals 1 "${probe_count}" \
        'prepare require yt-dlp impersonation probe count'
    probe_count=$(grep -Fxc -- 'deno:--version' "${PROBE_LOG}") \
        || probe_count=0
    assert_equals 1 "${probe_count}" \
        'prepare require Deno version probe count'

    # An attested path names the validated immutable version, not the mutable
    # activation link. A later rollback must not change what an existing engine
    # process will execute.
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null
    attested_version=$(YTDLP_NO_PLUGINS=1 "${expected_ytdlp}" \
        --ignore-config --no-plugin-dirs --no-update --version) \
        || fail 'attested yt-dlp path could not execute after rollback'
    assert_equals '2026.07.04' "${attested_version}" \
        'attested yt-dlp path changed after rollback'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null

    # Read-only lookups must not wait behind an updater because current is an
    # atomically published symlink.
    [[ -f ${runtime_root}/update.lock && ! -L ${runtime_root}/update.lock ]] \
        || test_error 'Cannot open the fixture runtime update lock.'
    # This shell owns the lock until both calls finish. Each managed process closes its copy.
    (
        [[ ${runtime_root}/update.lock -ef /proc/self/fd/9 && ! -L ${runtime_root}/update.lock ]] \
            || test_error 'The fixture runtime update lock changed before acquisition.'
        flock --exclusive --wait 5 --conflict-exit-code 75 9 || lock_status=$?
        case ${lock_status} in
            0) ;;
            75) fail 'lock holder did not acquire the update lock within 5 seconds' ;;
            *) test_error "Cannot acquire the fixture runtime update lock (status=${lock_status})." ;;
        esac
        actual_ytdlp=$(timeout 2s "${runtime_env[@]}" "${RUNTIME_MANAGER}" path yt-dlp 9>&-) \
            || path_status=$?
        ((path_status == 0)) \
            || fail "runtime path lookup failed under the 2s deadline (status=${path_status})"
        [[ ${actual_ytdlp} == "${expected_ytdlp}" ]] || fail 'runtime path lookup under lock returned an unexpected path'

        # A contended update must use the active validated pair without starting an update.
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" prepare update 9>&- \
            >"${TEST_ROOT}/prepare-update.stdout" 2>"${TEST_ROOT}/lock-fallback.err" || fallback_status=$?
        ((fallback_status == 0)) || fail "prepare update failed during lock contention (status=${fallback_status})"
        assert_runtime_attestation "${TEST_ROOT}/prepare-update.stdout" \
            'lock-contention runtime preparation attestation' 9>&-
        assert_mock_logs_stayed_empty "${curl_reference}" \
            'runtime rollback, path lookup or lock-contention fallback invoked the network' "${CURL_LOG}" 9>&-
        grep -Fq -- 'another runtime update is in progress' "${TEST_ROOT}/lock-fallback.err" 9>&- \
            || fail 'lock-contention fallback diagnostic is missing'
        [[ ${runtime_root}/update.lock -ef /proc/self/fd/9 && ! -L ${runtime_root}/update.lock ]] \
            || test_error 'The fixture runtime update lock changed during preparation.'
    ) 9<"${runtime_root}/update.lock"

    (
        flock --exclusive --nonblock --conflict-exit-code 75 9 || lock_status=$?
        case ${lock_status} in
            0) ;;
            75) fail 'runtime update lock remained held after the lock holder stopped' ;;
            *) test_error "Cannot verify release of the runtime update lock (status=${lock_status})." ;;
        esac
    ) 9<"${runtime_root}/update.lock"
}

test_runtime_offline_and_rollback() {
    local curl_first_argument=''
    local required_curl_option observed_probes expected_probes
    local changing_bin="${TEST_ROOT}/changing-bin"
    local incomplete_bin="${TEST_ROOT}/incomplete-bin"
    local -a complete_probe=(deno:--version yt-dlp:--help
        yt-dlp:--list-impersonate-targets yt-dlp:--version)

    # Network failure after bootstrap must preserve the verified active runtimes.
    : >"${CURL_LOG}"
    : >"${PROBE_LOG}"
    rm -f -- "${LOCK_LEAK_MARKER}"
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null 2>"${TEST_ROOT}/offline.err" \
        || fail 'offline update did not preserve verified active runtimes'
    assert_link_target "${ytdlp_root}/current" '2026.07.04' \
        'offline update changed the active yt-dlp runtime'
    assert_link_target "${deno_root}/current" '2.9.5' \
        'offline update changed the active Deno runtime'
    [[ ! -e ${LOCK_LEAK_MARKER} ]] \
        || fail 'runtime update lock leaked into the curl child process'
    observed_probes=$(LC_ALL=C sort -- "${PROBE_LOG}") || fail 'runtime probe log is unreadable'
    expected_probes=$(printf '%s\n' "${complete_probe[@]}")
    [[ ${observed_probes} == "${expected_probes}" ]] \
        || fail 'an unchanged runtime pair was validated more than once by one update'
    for required_curl_option in --connect-timeout --max-time --retry-max-time \
        --speed-limit --speed-time; do
        grep -Fqx -- "${required_curl_option}" "${CURL_LOG}" \
            || fail "curl runtime bound is missing: ${required_curl_option}"
    done
    IFS= read -r curl_first_argument <"${CURL_LOG}" \
        || fail 'curl invocation log is empty'
    [[ ${curl_first_argument} == --disable ]] \
        || fail 'curl did not disable personal configuration before every other option'

    # A file that changes while the update waits for the network loses its
    # earlier result. The last check must run every probe again.
    mkdir -p -- "${changing_bin}"
    cat >"${changing_bin}/curl" <<'EOF_CHANGING_CURL'
#!/usr/bin/env bash
printf '# changed\n' >>"${MOCK_CHANGED_RUNTIME:?}" || exit 73
exit 22
EOF_CHANGING_CURL
    chmod 0755 -- "${changing_bin}/curl"
    : >"${PROBE_LOG}"
    "${runtime_env[@]}" PATH="${changing_bin}:${MOCK_BIN}:${PATH}" \
        MOCK_CHANGED_RUNTIME="${ytdlp_root}/2026.07.04/${HOST_YTDLP_ASSET}" \
        "${RUNTIME_MANAGER}" update >/dev/null 2>"${TEST_ROOT}/changed.err" \
        || fail 'a changed but valid active runtime was refused'
    observed_probes=$(LC_ALL=C sort -- "${PROBE_LOG}") || fail 'runtime probe log is unreadable'
    # Only yt-dlp changed, so only its three probes run twice.
    printf -v expected_probes '%s\n' "${complete_probe[0]}" \
        "${complete_probe[1]}" "${complete_probe[1]}" \
        "${complete_probe[2]}" "${complete_probe[2]}" \
        "${complete_probe[3]}" "${complete_probe[3]}"
    [[ ${observed_probes} == "${expected_probes%$'\n'}" ]] \
        || fail 'a runtime changed during an update kept its earlier validation'

    # Two equal but incomplete identities prove nothing. They must not authorize
    # an update request or replace the last check.
    mkdir -p -- "${incomplete_bin}"
    cat >"${incomplete_bin}/stat" <<'EOF_INCOMPLETE_STAT'
#!/usr/bin/env bash
for argument in "$@"; do
    [[ ${argument} == *'%.9Z'* ]] || continue
    printf '%s\n' "${LC_ALL:-unset}" >>"${MOCK_IDENTITY_LOG:?}" || exit 73
    printf '65024:598167\n'
    exit 0
done
exec /usr/bin/stat "$@"
EOF_INCOMPLETE_STAT
    chmod 0755 -- "${incomplete_bin}/stat"
    : >"${PROBE_LOG}"
    : >"${CURL_LOG}"
    "${runtime_env[@]}" PATH="${incomplete_bin}:${MOCK_BIN}:${PATH}" \
        MOCK_IDENTITY_LOG="${TEST_ROOT}/identity.log" \
        "${RUNTIME_MANAGER}" update >/dev/null 2>"${TEST_ROOT}/identity.err" \
        || fail 'an unavailable runtime identity prevented local validation'
    observed_probes=$(LC_ALL=C sort -- "${PROBE_LOG}") || fail 'runtime probe log is unreadable'
    expected_probes=$(printf '%s\n' "${complete_probe[@]}" "${complete_probe[@]}" | LC_ALL=C sort)
    [[ ${observed_probes} == "${expected_probes}" ]] \
        || fail 'an incomplete runtime identity replaced a validation'
    [[ ! -s ${CURL_LOG} ]] || fail 'an incomplete runtime identity authorized an update request'
    [[ $(<"${TEST_ROOT}/identity.log") == $'C\nC\nC\nC' ]] \
        || fail 'runtime identity probes inherited the caller locale'

    # previous is a real rollback target. Rollback swaps current/previous only after
    # validating the target runtime.
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null
    assert_link_target "${ytdlp_root}/current" '2026.06.09' \
        'yt-dlp rollback did not activate the previous runtime'
    assert_link_target "${ytdlp_root}/previous" '2026.07.04' \
        'yt-dlp rollback did not preserve the replaced runtime'
    assert_link_target "${ytdlp_root}/rejected" '2026.07.04' \
        'yt-dlp rollback did not record the replaced runtime'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback deno >/dev/null
    assert_link_target "${deno_root}/current" '2.8.0' \
        'Deno rollback did not activate the previous runtime'

    # A corrupted current runtime is recovered from a verified previous runtime.
    rm -f -- "${ytdlp_root}/current"
    ln -s -- '2026.07.04' "${ytdlp_root}/current"
    rm -f -- "${ytdlp_root}/previous" "${ytdlp_root}/rejected"
    ln -s -- '2026.06.09' "${ytdlp_root}/previous"
    printf '#!/usr/bin/env bash\nexit 1\n' >"${ytdlp_root}/2026.07.04/${HOST_YTDLP_ASSET}"
    chmod 0755 -- "${ytdlp_root}/2026.07.04/${HOST_YTDLP_ASSET}"
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null 2>"${TEST_ROOT}/rollback.err" \
        || fail 'invalid active yt-dlp runtime was not recovered from previous'
    assert_link_target "${ytdlp_root}/current" '2026.06.09' \
        'automatic yt-dlp rollback selected the wrong runtime'
    [[ ! -e ${ytdlp_root}/rejected && ! -L ${ytdlp_root}/rejected ]] \
        || fail 'automatic recovery excluded a damaged version from later repair'
}

test_runtime_bootstrap_and_architecture() {
    local unsupported_bin empty_data bootstrap_root component
    local bootstrap_log="${TEST_ROOT}/bootstrap-curl.args"
    local status=0

    # First bootstrap without a network and without existing runtimes must fail
    # rather than creating or activating an unverified placeholder.
    empty_data="${TEST_ROOT}/empty-data"
    bootstrap_root="${empty_data}/yt-dlp-aria2-downloader/runtime"
    mkdir -- "${empty_data}"
    [[ ! -e ${bootstrap_log}.result && ! -L ${bootstrap_log}.result ]] \
        || test_error 'Stale initial bootstrap receipt.'
    : >"${bootstrap_log}.result"
    env HOME="${HOME_DIR}" XDG_DATA_HOME="${empty_data}" \
        PATH="${MOCK_BIN}:${PATH}" MOCK_CURL_LOG="${bootstrap_log}" \
        MOCK_LOCK_LEAK_MARKER="${LOCK_LEAK_MARKER}" \
        YTDLP_ARIA2_YTDLP_CHANNEL=stable \
        YTDLP_ARIA2_RUNTIME_CONNECT_TIMEOUT_SECONDS=2 \
        YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS=10 \
        YTDLP_ARIA2_RUNTIME_RETRY_MAX_TIME_SECONDS=10 \
        "${RUNTIME_MANAGER}" update >/dev/null 2>&1 || status=$?
    assert_equals 1 "${status}" 'initial offline bootstrap status'
    assert_mock_receipt "${bootstrap_log}.result" \
        $'7\nhttps://github.com/yt-dlp/yt-dlp/releases/latest' \
        'initial offline bootstrap must reach the failing stable yt-dlp lookup once'
    for component in yt-dlp deno; do
        [[ -d ${bootstrap_root}/${component} && ! -L ${bootstrap_root}/${component} &&
            -x ${bootstrap_root}/${component} ]] \
            || test_error "Cannot inspect the initial ${component} runtime directory."
    done
    [[ ! -e ${bootstrap_root}/yt-dlp/current && ! -L ${bootstrap_root}/yt-dlp/current ]] \
        || fail 'initial offline bootstrap published an unverified yt-dlp runtime'
    [[ ! -e ${bootstrap_root}/deno/current && ! -L ${bootstrap_root}/deno/current ]] \
        || fail 'initial offline bootstrap published an unverified Deno runtime'

    status=0
    unsupported_bin="${TEST_ROOT}/unsupported-bin"
    mkdir -- "${unsupported_bin}"
    cat >"${unsupported_bin}/uname" <<'EOF_UNAME'
#!/usr/bin/env bash
[[ ${1:-} == '-m' ]] || exit 64
printf '%s\n' unsupported
EOF_UNAME
    chmod 0755 -- "${unsupported_bin}/uname"
    : >"${CURL_LOG}"
    env HOME="${HOME_DIR}" XDG_DATA_HOME="${TEST_ROOT}/unsupported-data" \
        PATH="${unsupported_bin}:${MOCK_BIN}:${PATH}" MOCK_CURL_LOG="${CURL_LOG}" \
        "${RUNTIME_MANAGER}" update >"${TEST_ROOT}/unsupported.log" 2>&1 || status=$?
    [[ ${status} == 69 && ! -s ${CURL_LOG} && ! -e ${TEST_ROOT}/unsupported-data ]] \
        || fail 'unsupported platform reached runtime provisioning'
    grep -Fq 'require Fedora 45 x86_64' "${TEST_ROOT}/unsupported.log" \
        || fail 'unsupported runtime platform was not diagnosed'

}

main() {
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    prepare_runtime_manager_fixture
    test_runtime_registry_path_safety
    test_runtime_realpath_failures
    test_runtime_signal_cleanup
    test_runtime_admission
    test_runtime_paths_and_locking
    test_runtime_offline_and_rollback
    test_runtime_bootstrap_and_architecture
    printf 'Runtime-manager integration passed.\n'
}

main "$@"
