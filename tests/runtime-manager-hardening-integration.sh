#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/runtime-manager-hardening-integration.sh
# Purpose     : Stress runtime-manager locking, recovery and hardening behavior.
# ==============================================================================

set -Eeuo pipefail
umask 077

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
readonly PROJECT_DIR
readonly RUNTIME_MANAGER="${PROJECT_DIR}/src/runtime-manager.sh"
# shellcheck disable=SC1090 # Resolve the shared library from the repository root.
source "${PROJECT_DIR}/tests/lib/assert.sh"
# shellcheck disable=SC1090 # Compare registry records with the shared byte-exact receipt assertion.
source "${PROJECT_DIR}/tests/lib/mock-common.sh"

TEST_ROOT=''
HOLDER_PID=''
HOME_DIR=''
DATA_HOME=''
MOCK_BIN=''
URL_LOG=''
FD_LEAK_MARKER=''
NETWORK_MARKER=''
YTDLP_NETWORK_MARKER=''
GPGCONF_LOG=''
YTDLP_EXEC_PATH_LOG=''
YTDLP_ASSET=''
ROLLBACK_RUNS=${RUNTIME_HARDENING_ROLLBACK_RUNS:-3}
CONTENTION_RUNS=${RUNTIME_HARDENING_CONTENTION_RUNS:-3}
runtime_root=''
ytdlp_root=''
deno_root=''
runtime_env=()

cleanup() {
    trap - EXIT HUP INT TERM
    if [[ -n ${HOLDER_PID} ]]; then
        kill -TERM -- "${HOLDER_PID}" 2>/dev/null || true
        wait "${HOLDER_PID}" 2>/dev/null || true
    fi
    rm -rf -- "${TEST_ROOT}" || true
}

validate_hardening_run_count() {
    local variable_name=$1
    local environment_name=$2
    local value=${!variable_name}

    [[ ${value} =~ ^[0123456789]{1,3}$ ]] || {
        printf 'Error: %s must be an integer between 1 and 100.\n' \
            "${environment_name}" >&2
        exit 64
    }
    value=$((10#${value}))
    ((value >= 1 && value <= 100)) || {
        printf 'Error: %s must be between 1 and 100.\n' \
            "${environment_name}" >&2
        exit 64
    }
    printf -v "${variable_name}" '%d' "${value}"
    readonly "${variable_name}"
}

make_ytdlp() {
    local path=$1 version=$2
    mkdir -p -- "${path%/*}"
    cat >"${path}" <<EOF_YTDLP
#!/usr/bin/env bash
set -euo pipefail
if [[ -n \${MOCK_YTDLP_EXEC_PATH_LOG:-} ]]; then
    printf '%s\\n' "\$0" >>"\${MOCK_YTDLP_EXEC_PATH_LOG}"
fi
for fd_path in /proc/\$\$/fd/*; do
    target=\$(readlink -- "\${fd_path}" 2>/dev/null || true)
    [[ \${target} != */yt-dlp-aria2-downloader/runtime/update.lock ]] || : >"\${MOCK_FD_LEAK_MARKER:?}"
done
operation=''
seen_ignore_config=false
seen_no_plugin_dirs=false
seen_no_update=false
for argument in "\$@"; do
    case \${argument} in
    --ignore-config) seen_ignore_config=true ;;
    --no-plugin-dirs) seen_no_plugin_dirs=true ;;
    --no-update) seen_no_update=true ;;
    --version | --help | --list-impersonate-targets) operation=\${argument} ;;
    *) exit 64 ;;
    esac
done
if [[ -f \${HOME}/.config/yt-dlp/config &&
    \${seen_ignore_config} != true ]]; then
    : >"\${MOCK_YTDLP_NETWORK_MARKER:?}"
    exit 98
fi
if [[ \${MOCK_REQUIRE_YTDLP_ISOLATION:-0} == 1 ]]; then
    [[ \${seen_ignore_config} == true && \${seen_no_plugin_dirs} == true &&
        \${seen_no_update} == true && \${YTDLP_NO_PLUGINS:-} == 1 ]] || exit 68
fi
if [[ \${MOCK_YTDLP_OVERSIZED_HELP:-0} == 1 && \${operation} == --help ]]; then
    printf '%*s\n' 300000 oversized-help
    exit 0
fi
case \${operation} in
--version) printf '%s\\n' '${version}' ;;
--help)
    if [[ \${MOCK_YTDLP_LARGE_HELP:-0} == 1 ]]; then
        printf '%*s\\n' 140000 padding
    fi
    printf '%s\\n' \\
    '--audio-format FORMAT' \\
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
    if [[ \${MOCK_YTDLP_OMIT_AUDIO_QUALITY:-0} != 1 ]]; then
        printf '%s\\n' '--audio-quality QUALITY'
    fi
    for option in \\
        --abort-on-unavailable-fragments --audio-multistreams --write-subs \\
        --no-write-subs --no-write-auto-subs --keep-fragments \\
        --sub-format --sub-langs --convert-subs --postprocessor-args \\
        --no-embed-metadata --no-embed-subs --keep-video \\
        --ffmpeg-location --no-warnings; do
        if [[ \${MOCK_YTDLP_OMIT_OPTION:-} == "\${option}" ]]; then
            printf '%s\\n' "mentions \${option}" "\${option}-extension" "\${option^^}"
            printf '%s\\n' "                                    \${option} example"
        else
            printf '%s\\n' "\${option}"
        fi
    done
    ;;
--list-impersonate-targets) printf '%s\\n' 'Chrome-140 Linux curl_cffi' ;;
*) exit 64 ;;
esac
EOF_YTDLP
    chmod 0755 -- "${path}"
}

make_deno() {
    local path=$1 version=$2
    mkdir -p -- "${path%/*}"
    cat >"${path}" <<EOF_DENO
#!/usr/bin/env bash
set -euo pipefail
for fd_path in /proc/\$\$/fd/*; do
    target=\$(readlink -- "\${fd_path}" 2>/dev/null || true)
    [[ \${target} != */yt-dlp-aria2-downloader/runtime/update.lock ]] || : >"\${MOCK_FD_LEAK_MARKER:?}"
done
if [[ \${MOCK_DENO_PROBE_NUL:-0} == 1 ]]; then
    printf 'deno 2.8.\\x000\\n'
    exit 0
fi
if [[ \${MOCK_DENO_PROBE_FAILURE:-0} == 1 ]]; then
    printf '%s\n' 'mock Deno probe failure' >&2
    printf '%*s\n' 300000 oversized-deno-diagnostic >&2
    exit 93
fi
printf '%s\\n' 'deno ${version} (stable, release, test-target)' 'v8 0.0.0' 'typescript 0.0.0'
EOF_DENO
    chmod 0755 -- "${path}"
}

initialize_runtime_hardening_workspace() {
    local command_name='' machine_arch

    validate_hardening_run_count \
        ROLLBACK_RUNS RUNTIME_HARDENING_ROLLBACK_RUNS
    validate_hardening_run_count \
        CONTENTION_RUNS RUNTIME_HARDENING_CONTENTION_RUNS

    for command_name in bash chmod cmp env find flock grep ln mkdir mkfifo mktemp readlink rm rmdir sed sha256sum sleep stat timeout uname; do
        command -v "${command_name}" >/dev/null 2>&1 || {
            printf 'Error: required test command is absent: %s\n' "${command_name}" >&2
            exit 127
        }
    done

    machine_arch=$(uname -m) || fail 'unable to determine architecture'
    [[ ${machine_arch} == x86_64 ]] || fail 'runtime-manager hardening requires x86_64'

    TEST_ROOT=$(mktemp -d)
    readonly TEST_ROOT
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    readonly HOME_DIR="${TEST_ROOT}/home"
    readonly DATA_HOME="${TEST_ROOT}/data"
    readonly MOCK_BIN="${TEST_ROOT}/bin"
    readonly URL_LOG="${TEST_ROOT}/urls.log"
    readonly FD_LEAK_MARKER="${TEST_ROOT}/fd-leak"
    readonly NETWORK_MARKER="${TEST_ROOT}/network-called"
    readonly YTDLP_NETWORK_MARKER="${TEST_ROOT}/ytdlp-network-called"
    readonly GPGCONF_LOG="${TEST_ROOT}/gpgconf.log"
    readonly YTDLP_EXEC_PATH_LOG="${TEST_ROOT}/ytdlp-exec-paths.log"
    mkdir -p -- "${HOME_DIR}" "${DATA_HOME}" "${MOCK_BIN}"

    YTDLP_ASSET='yt-dlp_linux'
    readonly YTDLP_ASSET
}

write_runtime_hardening_mocks() {
    cat >"${MOCK_BIN}/gpg" <<'EOF_GPG'
#!/usr/bin/env bash
set -euo pipefail
for fd_path in /proc/$$/fd/*; do
    target=$(readlink -- "${fd_path}" 2>/dev/null || true)
    [[ ${target} != */yt-dlp-aria2-downloader/runtime/update.lock ]] || : >"${MOCK_FD_LEAK_MARKER:?}"
done
if [[ -n ${MOCK_GPG_OUTPUT:-} ]]; then
    for arg in "$@"; do
        case ${MOCK_GPG_OUTPUT}:${arg} in
            import:--import)
                printf '%262145s' x >&2
                exit 0
                ;;
            verify:--import) printf '%s\n' 'successful import diagnostic' >&2 ;;
            verify:--verify)
                printf 'bad\0output' >&2
                exit 0
                ;;
        esac
    done
fi
if [[ ${MOCK_GPG_VERIFY_FAIL:-0} == 1 ]]; then
    for arg in "$@"; do
        if [[ ${arg} == --verify ]]; then
            printf '%s\n' 'mock OpenPGP verification failure' >&2
            exit 91
        fi
    done
fi
exit 0
EOF_GPG
    chmod 0755 -- "${MOCK_BIN}/gpg"

    cat >"${MOCK_BIN}/gpgconf" <<'EOF_GPGCONF'
#!/usr/bin/env bash
set -euo pipefail
: "${MOCK_GPGCONF_LOG:?}"
printf '%s\n' "$*" >>"${MOCK_GPGCONF_LOG}"
EOF_GPGCONF
    chmod 0755 -- "${MOCK_BIN}/gpgconf"

    cat >"${MOCK_BIN}/unzip" <<'EOF_UNZIP'
#!/usr/bin/env bash
set -euo pipefail
for fd_path in /proc/$$/fd/*; do
    target=$(readlink -- "${fd_path}" 2>/dev/null || true)
    [[ ${target} != */yt-dlp-aria2-downloader/runtime/update.lock ]] || : >"${MOCK_FD_LEAK_MARKER:?}"
done
if [[ -n ${MOCK_DENO_EXTRACTION_MARKER:-} ]]; then
    : >"${MOCK_DENO_EXTRACTION_MARKER}"
fi
if [[ -n ${MOCK_DENO_REAL_ARCHIVE:-} ]]; then
    # Simulate an extractor prompt before processing a valid member.
    if IFS= read -r -t 1; then
        printf 'unexpected input\n' >"${MOCK_DENO_EXTRACTION_MARKER:?}"
    fi
    exec /usr/bin/unzip "$@"
fi
archive=''
requested_deno=false
for arg in "$@"; do
    [[ ${arg} == *.zip ]] && archive=${arg}
    [[ ${arg} == deno ]] && requested_deno=true
done
[[ -n ${archive} && ${requested_deno} == true ]]
version=${MOCK_DENO_ASSET_VERSION_OVERRIDE:-$(sed -n 's/^deno-archive=//p' "${archive}")}
[[ ${version} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
if [[ ${MOCK_DENO_SYMLINK_MEMBER:-0} == 1 ]]; then
    ln -s -- /bin/true deno
    exit 0
fi
cat >deno <<EOF_DENO
#!/usr/bin/env bash
set -euo pipefail
for fd_path in /proc/\$\$/fd/*; do
    target=\$(readlink -- "\${fd_path}" 2>/dev/null || true)
    [[ \${target} != */yt-dlp-aria2-downloader/runtime/update.lock ]] || : >"\${MOCK_FD_LEAK_MARKER:?}"
done
printf '%s\\n' 'deno ${version} (stable, release, test-target)' 'v8 0.0.0' 'typescript 0.0.0'
EOF_DENO
chmod 0755 deno
EOF_UNZIP
    chmod 0755 -- "${MOCK_BIN}/unzip"

    cat >"${MOCK_BIN}/curl" <<'EOF_CURL'
#!/usr/bin/env bash
set -euo pipefail
[[ ${1:-} == --disable ]] || exit 95
for fd_path in /proc/$$/fd/*; do
    target=$(readlink -- "${fd_path}" 2>/dev/null || true)
    [[ ${target} != */yt-dlp-aria2-downloader/runtime/update.lock ]] || : >"${MOCK_FD_LEAK_MARKER:?}"
done
: "${MOCK_URL_LOG:?}"
output=''
url=''
write_out=''
previous=''
seen_no_progress=false
for arg in "$@"; do
    if [[ ${previous} == output ]]; then output=${arg}; previous=''; continue; fi
    if [[ ${previous} == writeout ]]; then write_out=${arg}; previous=''; continue; fi
    case ${arg} in
    -o|--output) previous=output ;;
    --write-out) previous=writeout ;;
    --no-progress-meter) seen_no_progress=true ;;
    https://*) url=${arg} ;;
    esac
done
if [[ ${MOCK_REQUIRE_NO_PROGRESS:-0} == 1 && ${seen_no_progress} != true ]]; then
    exit 96
fi
printf '%s\n' "${url}" >>"${MOCK_URL_LOG}"
if [[ ${MOCK_YTDLP_NETWORK_FORBIDDEN:-0} == 1 &&
    (${url} == 'https://github.com/yt-dlp/yt-dlp/releases/latest' ||
        ${url} == 'https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest') ]]; then
    : >"${MOCK_YTDLP_NETWORK_MARKER:?}"
    exit 98
fi
if [[ ${MOCK_NETWORK_FORBIDDEN:-0} == 1 ]]; then
    : >"${MOCK_NETWORK_MARKER:?}"
    exit 97
fi
if [[ ${url} == 'https://github.com/yt-dlp/yt-dlp/releases/latest' ]]; then
    printf '%s' "${MOCK_YTDLP_EFFECTIVE_URL_OVERRIDE:-https://github.com/yt-dlp/yt-dlp/releases/tag/${MOCK_YTDLP_STABLE_VERSION:?}}"
    exit 0
fi
if [[ ${url} == 'https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest' ]]; then
    printf '%s' "${MOCK_YTDLP_EFFECTIVE_URL_OVERRIDE:-https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/tag/${MOCK_YTDLP_NIGHTLY_VERSION:?}}"
    exit 0
fi
if [[ ${url} == 'https://github.com/denoland/deno/releases/latest' ]]; then
    printf '%s' "${MOCK_DENO_EFFECTIVE_URL_OVERRIDE:-https://github.com/denoland/deno/releases/tag/v${MOCK_DENO_LATEST_VERSION:?}}"
    exit 0
fi
[[ -n ${output} ]] || exit 64
case ${url} in
*/yt-dlp/yt-dlp/releases/download/*/*|*/yt-dlp/yt-dlp-nightly-builds/releases/download/*/*)
    version=${url#*/releases/download/}; version=${version%%/*}; name=${url##*/}
    case ${name} in
    yt-dlp_linux)
        candidate_version=${MOCK_YTDLP_ASSET_VERSION_OVERRIDE:-${version}}
        cat >"${output}" <<EOF_YTDLP
#!/usr/bin/env bash
set -euo pipefail
if [[ -n \${MOCK_YTDLP_EXEC_PATH_LOG:-} ]]; then
    printf '%s\\n' "\$0" >>"\${MOCK_YTDLP_EXEC_PATH_LOG}"
fi
for fd_path in /proc/\$\$/fd/*; do
    target=\$(readlink -- "\${fd_path}" 2>/dev/null || true)
    [[ \${target} != */yt-dlp-aria2-downloader/runtime/update.lock ]] || : >"\${MOCK_FD_LEAK_MARKER:?}"
done
operation=''
seen_ignore_config=false
seen_no_plugin_dirs=false
seen_no_update=false
for argument in "\$@"; do
    case \${argument} in
    --ignore-config) seen_ignore_config=true ;;
    --no-plugin-dirs) seen_no_plugin_dirs=true ;;
    --no-update) seen_no_update=true ;;
    --version | --help | --list-impersonate-targets) operation=\${argument} ;;
    *) exit 64 ;;
    esac
done
if [[ -f \${HOME}/.config/yt-dlp/config &&
    \${seen_ignore_config} != true ]]; then
    : >"\${MOCK_YTDLP_NETWORK_MARKER:?}"
    exit 98
fi
if [[ \${MOCK_REQUIRE_YTDLP_ISOLATION:-0} == 1 ]]; then
    [[ \${seen_ignore_config} == true && \${seen_no_plugin_dirs} == true &&
        \${seen_no_update} == true && \${YTDLP_NO_PLUGINS:-} == 1 ]] || exit 68
fi
case \${operation} in
--version) printf '%s\\n' '${candidate_version}' ;;
--help) printf '%s\\n' \\
    '--abort-on-unavailable-fragments' '--audio-multistreams' '--write-subs' \\
    '--no-write-subs' '--no-write-auto-subs' '--keep-fragments' \\
    '--sub-format' '--sub-langs' '--convert-subs' '--postprocessor-args' \\
    '--no-embed-metadata' '--no-embed-subs' '--keep-video' \\
    '--ffmpeg-location PATH' '--no-warnings' \\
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
    '--socket-timeout SECONDS' ;;
--list-impersonate-targets) printf '%s\\n' 'Chrome-140 Linux curl_cffi' ;;
*) exit 64 ;;
esac
EOF_YTDLP
        ;;
    SHA2-256SUMS)
        dir=${output%/*}; asset=${MOCK_YTDLP_ASSET:?}
        hash=$(sha256sum -- "${dir}/${asset}"); hash=${hash%% *}
        if [[ ${MOCK_SUMS_CASE:-} == wrong-yt ]]; then
            hash=0000000000000000000000000000000000000000000000000000000000000000
        fi
        printf '%s *%s\n' "${hash}" "${asset}" >"${output}"
        if [[ ${MOCK_SUMS_CASE:-} == duplicate ]]; then
            printf '%s  %s\n' "${hash}" "${asset}" >>"${output}"
            printf 'yt-dlp\n' >>"${MOCK_SUMS_LOG:?}"
        fi
        ;;
    SHA2-256SUMS.sig) printf 'mock signature\n' >"${output}" ;;
    *) exit 64 ;;
    esac
    ;;
*/denoland/deno/releases/download/v*/*)
    version=${url#*/releases/download/v}; version=${version%%/*}; name=${url##*/}
    case ${name} in
    deno-*.zip)
        if [[ -n ${MOCK_DENO_REAL_ARCHIVE:-} ]]; then
            cp -- "${MOCK_DENO_REAL_ARCHIVE}" "${output}"
        else
            printf 'deno-archive=%s\n' "${version}" >"${output}"
        fi
        ;;
    *.sha256sum)
        dir=${output%/*}; archive=${name%.sha256sum}
        hash=$(sha256sum -- "${dir}/${archive}"); hash=${hash%% *}
        if [[ ${MOCK_DENO_WRONG_CHECKSUM:-0} == 1 ]]; then
            hash=0000000000000000000000000000000000000000000000000000000000000000
        fi
        printf '%s *%s\n' "${hash}" "${archive}" >"${output}"
        case ${MOCK_SUMS_CASE:-} in
            duplicate)
                printf '%s  %s\n' "${hash}" "${archive}" >>"${output}"
                printf 'deno\n' >>"${MOCK_SUMS_LOG:?}"
                ;;
            near-name)
                printf '%s *%sXzip\n' "${hash}" "${archive%.zip}" >"${output}"
                printf 'deno\n' >>"${MOCK_SUMS_LOG:?}"
                ;;
        esac
        ;;
    *) exit 64 ;;
    esac
    ;;
*) exit 64 ;;
esac
EOF_CURL
    chmod 0755 -- "${MOCK_BIN}/curl"
}

initialize_runtime_hardening_fixtures() {
    runtime_root="${DATA_HOME}/yt-dlp-aria2-downloader/runtime"
    ytdlp_root="${runtime_root}/yt-dlp"
    deno_root="${runtime_root}/deno"
    mkdir -p -- "${ytdlp_root}" "${deno_root}"
    make_ytdlp "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" 2026.06.09
    make_ytdlp "${ytdlp_root}/2026.03.17/${YTDLP_ASSET}" 2026.03.17
    make_deno "${deno_root}/2.8.0/deno" 2.8.0
    make_deno "${deno_root}/2.7.0/deno" 2.7.0
    ln -s 2026.06.09 "${ytdlp_root}/current"
    ln -s 2026.03.17 "${ytdlp_root}/previous"
    ln -s 2.8.0 "${deno_root}/current"
    ln -s 2.7.0 "${deno_root}/previous"

    runtime_env=(env HOME="${HOME_DIR}" XDG_DATA_HOME="${DATA_HOME}" PATH="${MOCK_BIN}:${PATH}"
        MOCK_URL_LOG="${URL_LOG}" MOCK_FD_LEAK_MARKER="${FD_LEAK_MARKER}"
        MOCK_NETWORK_MARKER="${NETWORK_MARKER}" MOCK_YTDLP_NETWORK_MARKER="${YTDLP_NETWORK_MARKER}"
        MOCK_GPGCONF_LOG="${GPGCONF_LOG}" MOCK_YTDLP_EXEC_PATH_LOG="${YTDLP_EXEC_PATH_LOG}"
        MOCK_REQUIRE_NO_PROGRESS=1 MOCK_REQUIRE_YTDLP_ISOLATION=1
        MOCK_YTDLP_ASSET="${YTDLP_ASSET}"
        MOCK_YTDLP_STABLE_VERSION=2026.07.04 MOCK_YTDLP_NIGHTLY_VERSION=2026.08.20.123456
        MOCK_DENO_LATEST_VERSION=2.9.5 YTDLP_ARIA2_RUNTIME_LOCK_WAIT_SECONDS=1
        YTDLP_ARIA2_RUNTIME_CONNECT_TIMEOUT_SECONDS=2 YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS=10
        YTDLP_ARIA2_RUNTIME_RETRY_MAX_TIME_SECONDS=10 YTDLP_ARIA2_RUNTIME_VALIDATE_TIMEOUT_SECONDS=5)
}

test_runtime_setting_bounds() {
    local validation_bin="${TEST_ROOT}/validation-bin"
    local validation_external_marker="${TEST_ROOT}/validation-external-called"
    local wrapped_command=''
    local setting_pair=''
    local environment_name=''
    local diagnostic_name=''
    local invalid_value=''
    local validation_error=''
    local validation_stdout="${TEST_ROOT}/validation-stdout"
    local status=0

    mkdir -p -- "${validation_bin}"
    for wrapped_command in curl flock timeout; do
        cat >"${validation_bin}/${wrapped_command}" <<'EOF_VALIDATION_EXTERNAL'
#!/usr/bin/env bash
set -euo pipefail
: "${MOCK_VALIDATION_EXTERNAL_MARKER:?}"
printf '%s\n' "${0##*/}" >>"${MOCK_VALIDATION_EXTERNAL_MARKER}"
exit 99
EOF_VALIDATION_EXTERNAL
        chmod 0755 -- "${validation_bin}/${wrapped_command}"
    done

    for setting_pair in \
        'YTDLP_ARIA2_RUNTIME_LOCK_WAIT_SECONDS:RUNTIME_LOCK_WAIT_SECONDS' \
        'YTDLP_ARIA2_RUNTIME_CONNECT_TIMEOUT_SECONDS:CURL_CONNECT_TIMEOUT_SECONDS' \
        'YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS:CURL_MAX_TIME_SECONDS' \
        'YTDLP_ARIA2_RUNTIME_RETRY_MAX_TIME_SECONDS:CURL_RETRY_MAX_TIME_SECONDS' \
        'YTDLP_ARIA2_RUNTIME_VALIDATE_TIMEOUT_SECONDS:RUNTIME_VALIDATE_TIMEOUT_SECONDS'; do
        IFS=: read -r environment_name diagnostic_name <<<"${setting_pair}"
        for invalid_value in \
            18446744073709551617 \
            99999999999999999999999999999999999999 \
            '300:1:1' '9999:0:99999' '15:1' $'15\nignored' \
            $'https://example.invalid/PRIVATE_RUNTIME_SETTING\nPRIVATE_RUNTIME_SECOND_LINE'; do
            rm -f -- "${validation_external_marker}"
            status=0
            validation_error=''
            validation_error=$(
                "${runtime_env[@]}" \
                    PATH="${validation_bin}:${MOCK_BIN}:/usr/bin:/bin" \
                    MOCK_VALIDATION_EXTERNAL_MARKER="${validation_external_marker}" \
                    "${environment_name}=${invalid_value}" \
                    "${RUNTIME_MANAGER}" versions 2>&1 >"${validation_stdout}"
            ) || status=$?
            [[ ${status} == 64 ]] \
                || fail "${environment_name} invalid value ${invalid_value} returned ${status}, expected 64"
            grep -Fq \
                "${diagnostic_name} must be an integer between" \
                <<<"${validation_error}" \
                || fail "${environment_name} invalid-value diagnostic is missing"
            assert_text_contains "${validation_error}" '[RUNTIME_SETTING]' \
                'runtime setting failure has a stable diagnostic ID'
            assert_text_contains "${validation_error}" "Correct or unset ${environment_name}" \
                'runtime setting failure explains the corrective action'
            [[ ! -s ${validation_stdout} ]] \
                || fail 'Runtime setting failure contaminated stdout.'
            [[ ${validation_error} != *"${invalid_value}"* &&
                ${validation_error} != *$'\n'* ]] \
                || fail 'Runtime setting diagnostic exposed a rejected value or injected line.'
            [[ ! -e ${validation_external_marker} ]] \
                || fail "${environment_name} invalid value reached an external timeout/lock command"
            if [[ ${validation_error} == *'arithmetic syntax error'* ]]; then
                fail "${environment_name} invalid value reached Bash arithmetic"
            fi
        done
    done

    rm -f -- "${validation_external_marker}"
    status=0
    validation_error=$(
        "${runtime_env[@]}" \
            PATH="${validation_bin}:${MOCK_BIN}:/usr/bin:/bin" \
            MOCK_VALIDATION_EXTERNAL_MARKER="${validation_external_marker}" \
            YTDLP_ARIA2_YTDLP_CHANNEL=$'https://example.invalid/PRIVATE_RUNTIME_CHANNEL\nPRIVATE_CHANNEL_LINE' \
            "${RUNTIME_MANAGER}" versions 2>&1 >"${validation_stdout}"
    ) || status=$?
    assert_equals 64 "${status}" 'invalid runtime channel preserves usage failure'
    assert_text_contains "${validation_error}" '[RUNTIME_CHANNEL]' \
        'runtime channel failure has a stable diagnostic ID'
    assert_text_contains "${validation_error}" 'stable or nightly' \
        'runtime channel failure gives the accepted choices'
    assert_text_not_contains "${validation_error}" 'PRIVATE_' \
        'runtime channel diagnostic excludes the rejected payload'
    [[ ${validation_error} != *$'\n'* && ! -s ${validation_stdout} ]] \
        || fail 'Runtime channel failure injected a line or contaminated stdout.'
    [[ ! -e ${validation_external_marker} ]] \
        || fail 'Invalid runtime channel reached an external command.'
}

test_runtime_command_and_lock_errors() {
    local chmod_race_bin="${TEST_ROOT}/chmod-race-bin"
    local chmod_race_data="${TEST_ROOT}/chmod-race-data"
    local chmod_race_lock="${chmod_race_data}/yt-dlp-aria2-downloader/runtime/update.lock"
    local chmod_race_marker="${TEST_ROOT}/chmod-race-triggered"
    local failure_bin="${TEST_ROOT}/flock-failure-bin"
    local invalid_data_home="${TEST_ROOT}/invalid-command-data"
    local command='' command_error='' command_status=0
    local lock_error=''
    local lock_status=0
    local rollback_error=''
    local rollback_status=0

    rollback_error=$(
        "${runtime_env[@]}" XDG_DATA_HOME="${invalid_data_home}" \
            "${RUNTIME_MANAGER}" rollback yt-dlp extra 2>&1
    ) || rollback_status=$?
    [[ ${rollback_status} == 2 ]] \
        || fail "invalid rollback arity returned ${rollback_status}, expected 2"
    grep -Fq 'rollback requires exactly one component' <<<"${rollback_error}" \
        || fail 'invalid rollback arity diagnostic is missing'
    [[ ! -e ${invalid_data_home} ]] \
        || fail 'invalid rollback invocation created runtime storage'

    for command in require ensure update versions; do
        command_status=0
        command_error=$(
            "${runtime_env[@]}" XDG_DATA_HOME="${invalid_data_home}" MOCK_NETWORK_FORBIDDEN=1 \
                "${RUNTIME_MANAGER}" "${command}" yt-dlp 2>&1
        ) || command_status=$?
        [[ ${command_status} == 2 && ${command_error} == *"${command} takes no arguments."* ]] \
            || fail "invalid ${command} invocation did not report a usage error"
        [[ ! -e ${invalid_data_home} ]] \
            || fail "invalid ${command} invocation created runtime storage"
    done

    mkdir -p -- "${failure_bin}"
    cat >"${failure_bin}/flock" <<'EOF_FLOCK_FAILURE'
#!/usr/bin/env bash
for argument in "$@"; do
    case ${argument} in
        --unlock | -u) exit 0 ;;
    esac
done
fd=${!#}
[[ ${fd} =~ ^[0123456789]+$ &&
    /proc/self/fd/${fd} -ef ${MOCK_RUNTIME_LOCK_PATH:?} ]] || exit 64
: >"${0%/*}/failed-acquire" || exit 73
exit 70
EOF_FLOCK_FAILURE
    chmod 0755 -- "${failure_bin}/flock"
    "${runtime_env[@]}" PATH="${failure_bin}:${MOCK_BIN}:${PATH}" \
        MOCK_RUNTIME_LOCK_PATH="${runtime_root}/update.lock" \
        "${RUNTIME_MANAGER}" ensure >"${failure_bin}/ensure.log" 2>&1 || lock_status=$?
    [[ ${lock_status} == 70 ]] \
        || fail "operational flock failure returned ${lock_status}, expected 70"
    [[ -f ${failure_bin}/failed-acquire ]] \
        || fail 'operational flock failure injection was not reached'
    assert_file_not_contains "${failure_bin}/ensure.log" 'another runtime update is in progress' \
        'operational flock failure diagnostic'

    mkdir -p -- "${chmod_race_bin}"
    cat >"${chmod_race_bin}/chmod" <<'EOF_CHMOD_RACE'
#!/usr/bin/env bash
set -euo pipefail
for argument in "$@"; do
    if [[ ${argument} == /proc/*/fd/* && ! -e ${MOCK_CHMOD_RACE_MARKER:?} ]]; then
        rm -f -- "${MOCK_RUNTIME_LOCK_PATH:?}"
        printf '%s\n' replacement >"${MOCK_RUNTIME_LOCK_PATH}"
        : >"${MOCK_CHMOD_RACE_MARKER}"
        break
    fi
done
exec /usr/bin/chmod "$@"
EOF_CHMOD_RACE
    chmod 0755 -- "${chmod_race_bin}/chmod"
    lock_status=0
    lock_error=$(
        "${runtime_env[@]}" \
            XDG_DATA_HOME="${chmod_race_data}" \
            PATH="${chmod_race_bin}:${MOCK_BIN}:${PATH}" \
            MOCK_RUNTIME_LOCK_PATH="${chmod_race_lock}" \
            MOCK_CHMOD_RACE_MARKER="${chmod_race_marker}" \
            "${RUNTIME_MANAGER}" ensure 2>&1
    ) || lock_status=$?
    [[ ${lock_status} == 73 ]] \
        || fail "replaced lock path returned ${lock_status}, expected 73"
    grep -Fq 'unable to verify the runtime update lock after setting permissions' \
        <<<"${lock_error}" || fail 'replaced lock path diagnostic is missing'
    assert_file_contains "${chmod_race_lock}" replacement \
        'replacement lock path content'
}

test_runtime_lock_verification() {
    local probe="${TEST_ROOT}/lock-check.sh" scenario='' status=0 original='' replacement='' phase=''
    sed '$d' "${RUNTIME_MANAGER}" >"${probe}"
    cat >>"${probe}" <<'EOF_LOCK_CHECK'
LOCK_FILE=${PWD}/update.lock RUNTIME_LOCK_WAIT_SECONDS=1 scenario=$1
exec 8<>update.lock 9<>next || exit 81
# The mode and an independent lock attempt distinguish the three checks.
stat() {
    local conflict=0 mode=''
    if [[ $# == 4 && $1 == -Lc && $2 == '%d:%i' && $4 == "${LOCK_FILE}" ]]; then
        mode=$(command stat -c '%a' -- "${LOCK_FILE}") || return 1
        flock -xn -E 75 "${LOCK_FILE}" true || conflict=$?
        case ${scenario}:${mode}:${conflict} in
            opened:640:0 | secured:600:0 | metadata:600:75)
                # A plausible identity cannot make a failed read successful.
                command stat "$@" || return 1
                printf '%s\n' "${LOCK_FD}" >checked || return 1
                return 23
                ;;
            replaced:600:75)
                printf '%s\n' "${LOCK_FD}" >checked || return 1
                mv -- update.lock original || return 1
                mv -- next update.lock || return 1
                ;;
            *) ;;
        esac
    fi
    command stat "$@"
}
recover_all_activation_transactions() { exit 82; }
status=0
ensure_runtime_locked || status=$?
IFS= read -r descriptor <checked || exit 83
# Probe the original inode before shell exit could release a leaked lock.
flock -xn 8 || exit 85
[[ -z ${LOCK_FD} && ${descriptor} =~ ^[0-9]+$ && ! -L /proc/${BASHPID}/fd/${descriptor} ]] || exit 84
[[ ! -L $2 && $2 -ef /proc/${BASHPID}/fd/8 && ! -L $3 && $3 -ef /proc/${BASHPID}/fd/9 ]] || exit 86
exit "${status}"
EOF_LOCK_CHECK
    for scenario in opened secured metadata replaced; do
        mkdir -- "${TEST_ROOT}/lock-${scenario}"
        (
            cd -- "${TEST_ROOT}/lock-${scenario}"
            printf 'original\n' >update.lock
            chmod 0640 -- update.lock
            printf 'replacement\n' >next
            original=update.lock replacement=next
            case ${scenario} in
                opened) phase=opening ;;
                secured) phase='setting permissions' ;;
                metadata) phase=acquisition ;;
                replaced) phase=acquisition original=original replacement=update.lock ;;
                *) fail "unexpected lock scenario: ${scenario}" ;;
            esac
            bash "${probe}" "${scenario}" "${original}" "${replacement}" >out 2>err || status=$?
            assert_equals 73 "${status}" "lock verification after ${phase} (${scenario})"
            [[ ! -s out ]] || fail "unexpected lock output (${scenario})"
            assert_file_text_lf err \
                "Error: unable to verify the runtime update lock after ${phase}."$'\nError: unable to acquire the runtime update lock.' \
                'lock diagnostic' 'cannot read diagnostic'
            assert_file_text_lf "${original}" original 'original changed' 'cannot read original'
            assert_file_text_lf "${replacement}" replacement 'replacement changed' 'cannot read replacement'
        )
    done
}

test_xdg_data_home_hardening() {
    local canonical_data_home="${TEST_ROOT}/canonical-data"
    local dotdot_parent="${TEST_ROOT}/dotdot-parent"
    local registry_marker="${HOME_DIR}/.local/share/yt-dlp-aria2-downloader/.package-runtime-data-home-v1"
    local shared_data_home="${TEST_ROOT}/shared-data"
    local symlink_data_home="${TEST_ROOT}/symlink-xdg"
    local symlink_target="${TEST_ROOT}/symlink-xdg-target"
    local neighbor="${TEST_ROOT}/xdg-neighbor"
    local line_target="${neighbor}"$'\n'
    local alias_home="${TEST_ROOT}/xdg-alias-home"
    local entry=''
    local status=0

    mkdir -p -- "${canonical_data_home}" "${dotdot_parent}"
    "${runtime_env[@]}" \
        XDG_DATA_HOME="${dotdot_parent}/../canonical-data" \
        "${RUNTIME_MANAGER}" path yt-dlp >/dev/null 2>&1 || status=$?
    [[ ${status} == 1 ]] || fail "canonical dotdot path returned ${status}, expected 1"
    assert_mock_receipt "${registry_marker}" "${canonical_data_home}" 'dotdot XDG registry marker'

    mkdir -p -- "${shared_data_home}"
    chmod 0777 -- "${shared_data_home}"
    status=0
    "${runtime_env[@]}" XDG_DATA_HOME="${shared_data_home}" \
        "${RUNTIME_MANAGER}" versions >/dev/null 2>&1 || status=$?
    [[ ${status} == 73 ]] \
        || fail "shared-writable XDG data home returned ${status}, expected 73"
    [[ ! -e ${shared_data_home}/yt-dlp-aria2-downloader ]] \
        || fail 'shared-writable XDG data home received managed state'

    mkdir -p -- "${symlink_target}"
    ln -s -- "${symlink_target}" "${symlink_data_home}"
    status=0
    "${runtime_env[@]}" XDG_DATA_HOME="${symlink_data_home}" \
        "${RUNTIME_MANAGER}" path yt-dlp >/dev/null 2>&1 || status=$?
    [[ ${status} == 1 ]] \
        || fail "canonical symlinked XDG data home returned ${status}, expected 1"
    [[ -d ${symlink_target}/yt-dlp-aria2-downloader/runtime ]] \
        || fail 'symlinked XDG data home was not anchored at its physical target'
    assert_mock_receipt "${registry_marker}" "${symlink_target}" 'symlinked XDG registry marker'

    # The spelling submitted to the manager contains no control character.
    # Only the physical target can reveal the final LF.
    mkdir -p -- "${neighbor}" "${line_target}" "${alias_home}/.local"
    ln -s -- "${line_target}" "${alias_home}/.local/share"
    status=0
    "${runtime_env[@]}" HOME="${alias_home}" XDG_DATA_HOME="${alias_home}/.local/share" \
        "${RUNTIME_MANAGER}" path yt-dlp >"${TEST_ROOT}/alias.stdout" \
        2>"${TEST_ROOT}/alias.stderr" || status=$?
    [[ ${status} == 73 && ! -s ${TEST_ROOT}/alias.stdout ]] \
        || fail "line-unsafe physical XDG root returned ${status} or published a path"
    assert_file_contains "${TEST_ROOT}/alias.stderr" \
        'XDG_DATA_HOME did not resolve to a safe absolute non-root path' 'physical XDG refusal'

    # The same spelling selected by default must identify its actual source.
    status=0
    "${runtime_env[@]}" HOME="${alias_home}" XDG_DATA_HOME='' \
        "${RUNTIME_MANAGER}" path yt-dlp >"${TEST_ROOT}/default.stdout" \
        2>"${TEST_ROOT}/default.stderr" || status=$?
    [[ ${status} == 73 && ! -s ${TEST_ROOT}/default.stdout ]] \
        || fail "line-unsafe default data home returned ${status} or published a path"
    assert_mock_receipt "${TEST_ROOT}/default.stderr" \
        'Error: the default data directory (~/.local/share) did not resolve to a safe absolute non-root path.' \
        'physical default data refusal'
    assert_mock_receipt "${registry_marker}" "${symlink_target}" 'refusal preserves prior registry'

    # An unsafe optional registry must not prevent use of a valid runtime.
    "${runtime_env[@]}" HOME="${alias_home}" "${RUNTIME_MANAGER}" path yt-dlp \
        >"${TEST_ROOT}/optional.stdout" 2>"${TEST_ROOT}/optional.stderr"
    assert_mock_receipt "${TEST_ROOT}/optional.stdout" \
        "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" 'runtime lookup despite registry refusal'
    assert_file_contains "${TEST_ROOT}/optional.stderr" \
        'unsafe runtime-location registry parent' 'physical registry refusal'
    for entry in "${neighbor}" "${line_target}"; do
        [[ ! -e ${entry}/yt-dlp-aria2-downloader && ! -L ${entry}/yt-dlp-aria2-downloader ]] \
            || fail 'a line-unsafe alias wrote into its target or its neighbor'
    done
}

# These fixtures emit ASCII. Count the complete stream, including its trailing newlines.
assert_runtime_diagnostic_size() {
    local file=$1 label=$2 size
    size=$(LC_ALL=C stat -c '%s' -- "${file}") \
        || test_error "Cannot measure ${label}."
    [[ ${size} =~ ^[0123456789]+$ ]] || test_error "Invalid byte count for ${label}."
    ((${#size} <= 5 && 10#${size} < 20000)) \
        || fail "${label} was not bounded: ${size} bytes"
}

test_probe_shell_options() {
    local options status
    local expected="${TEST_ROOT}/large-help.expected"
    local actual="${TEST_ROOT}/large-help.actual"
    local errors="${TEST_ROOT}/large-help.errors"

    # More than one Linux environment string can hold, within the probe cap.
    # Explicitly exported names retain their attribute even after set +a.
    printf 'runtime-contract=1\nyt-dlp-path=%s\nyt-dlp-version=2026.06.09\ndeno-path=%s\ndeno-version=2.8.0\n' \
        "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" "${deno_root}/2.8.0/deno" >"${expected}"
    for options in allexport noclobber; do
        status=0
        "${runtime_env[@]}" SHELLOPTS="${options}" captured_output='' probe_output='' help='' line='' \
            MOCK_NETWORK_FORBIDDEN=1 MOCK_YTDLP_LARGE_HELP=1 \
            "${RUNTIME_MANAGER}" prepare require >"${actual}" 2>"${errors}" || status=$?
        assert_equals 0 "${status}" "valid large help with inherited ${options}"
        cmp -s -- "${expected}" "${actual}" || fail "wrong attestation with inherited ${options}"
        cmp -s -- /dev/null "${errors}" || fail "unexpected probe diagnostic with inherited ${options}"
    done
}

test_bounded_runtime_probes() {
    local current_ytdlp_target=''
    local omitted_option
    local attestation="${TEST_ROOT}/probe-attestation"
    local diagnostic=''
    local diagnostic_file="${TEST_ROOT}/probe-diagnostic.log"
    local oversized_version=''
    local probe_entry=''
    local scan_status=0
    local status=0

    # Reuse the same complete fixture for both readers. A final option farther
    # left invalidates every earlier heading. A failed read must veto the prefix.
    "${runtime_env[@]}" YTDLP_NO_PLUGINS=1 python3 -I -B - \
        "${PROJECT_DIR}/src" "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" <<'PY_CAPABILITY_READ'
from pathlib import Path
import subprocess
import sys

project, asset = map(Path, sys.argv[1:])
reply = subprocess.check_output([asset, '--ignore-config', '--no-plugin-dirs', '--no-update', '--help'],
                                timeout=5)
prefix = b''.join(b'    ' + line for line in reply.splitlines(keepends=True))
actor = br'''
reader=$1 mode=$2 listing=$3
shift 3
YTDLP_BIN=fixture_help JS_RUNTIME_AVAILABLE=true ARTE_ENABLED=true
fixture_help() {
    [[ $# == 4 && $1 == --ignore-config && $2 == --no-plugin-dirs && $3 == --no-update && $4 == --help ]] || return 92
    printf '%s' "$listing"
}
run_ytdlp_probe() {
    local response=''
    if [[ $3 == --help ]]; then
        response=$(fixture_help --ignore-config --no-plugin-dirs --no-update "$3") || return $?
    else
        response=$("$2" --ignore-config --no-plugin-dirs --no-update "$3") || return $?
    fi
    printf -v "$1" '%s' "$response"
}
last_option=false
read() {
    local code=0
    builtin read "$@" || code=$?
    if [[ ${FUNCNAME[1]} == "$reader" && $# == 2 && $1 == -r && $2 == line && -z $IFS ]]; then
        if [[ $mode == late && $code == 0 && $line == --version ]]; then
            printf 'injected %s\n' "$line" || exit 81
            return 1
        fi
        if [[ $mode == terminal && $last_option == true && $code == 1 && -z $line ]]; then
            printf 'terminal fault\n' || exit 82
            return 74
        fi
        last_option=false
        if [[ $code == 0 && $line == '    --version' ]]; then last_option=true; fi
    fi
    return "$code"
}
"$reader" "$@"
'''
failures = []
for name, reader, args, missing, incomplete in (
        ('download-video.sh', 'check_ytdlp_capabilities', [],
         b'Error: this yt-dlp build does not support --cookies-from-browser.\n',
         b'Error: incomplete yt-dlp capability listing.\n'),
        ('runtime-manager.sh', 'validate_ytdlp', [asset],
         b'Error: yt-dlp runtime validation failed: required option is absent: --batch-file\n',
         b'Error: yt-dlp runtime validation failed: incomplete capability listing.\n')):
    source = (project / name).read_bytes()
    if not source.endswith(b'main "$@"\n'):
        raise AssertionError(name)
    for mode, status, marker, diagnostic in (('good', 0, b'', b''), ('invalid', 1, b'', missing),
                                             ('terminal', 1, b'terminal fault\n', incomplete),
                                             ('late', 1, b'injected --version\n', incomplete)):
        listing = prefix + (b'    --version\n' if mode in ('good', 'terminal') else b'--version\n')
        result = subprocess.run(['bash', '-s', '--', reader, mode, listing, *args], timeout=5,
                                input=source.removesuffix(b'main "$@"\n') + actor, capture_output=True)
        if (result.returncode, result.stdout, result.stderr) != (status, marker, diagnostic):
            failures.append((reader, mode, result.returncode, result.stdout, result.stderr))
if failures:
    raise AssertionError(failures)
PY_CAPABILITY_READ

    MOCK_DENO_PROBE_NUL=1 MOCK_NETWORK_FORBIDDEN=1 \
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" require >"${diagnostic_file}" 2>&1 || status=$?
    assert_equals 69 "${status}" 'Deno version containing a NUL is rejected'
    assert_file_contains "${diagnostic_file}" 'invalid NUL in Deno runtime probe output.' \
        'invalid Deno version reached bounded capture'
    assert_file_contains "${diagnostic_file}" 'Deno runtime validation failed: --version probe returned status 65.' \
        'invalid Deno capture reports the probe status'
    status=0
    MOCK_YTDLP_OVERSIZED_HELP=1 MOCK_NETWORK_FORBIDDEN=1 \
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" require >"${diagnostic_file}" 2>&1 || status=$?
    [[ ${status} == 69 ]] \
        || fail "oversized yt-dlp help returned ${status}, expected 69"
    assert_file_contains "${diagnostic_file}" 'exceeded the 262144-byte output limit' \
        'oversized yt-dlp help diagnostic'
    assert_file_contains "${diagnostic_file}" 'yt-dlp runtime validation failed: --help probe returned status 65.' \
        'oversized yt-dlp help reports the probe status'
    assert_runtime_diagnostic_size "${diagnostic_file}" 'oversized yt-dlp diagnostic'
    # Confirm that find visited the physical runtime directory before accepting an empty scan.
    probe_entry=$(find "${runtime_root}" -maxdepth 1 \
        \( -name '.runtime-probe.*' -printf ':present' -quit \) -o \
        \( -type d -samefile "${runtime_root}" -printf directory \) \
        2>/dev/null) || scan_status=$?
    if ((scan_status != 0)); then
        printf 'TEST ERROR: Cannot inspect runtime probe captures (find status %d).\n' "${scan_status}" >&2
    fi
    [[ ${probe_entry} != directory:present ]] || fail 'yt-dlp probe capture was not removed'
    ((scan_status == 0)) || return 2
    [[ ${probe_entry} == directory ]] || test_error 'Cannot inspect the runtime probe capture directory.'

    # Use valid directory names so admission reaches each malformed reply.
    # A successful probe can still return invalid data below the capture cap.
    # Its diagnostic must obey the smaller display bound while failing closed.
    current_ytdlp_target=$(readlink -- "${ytdlp_root}/current")
    printf -v oversized_version '%32768s' 'oversized-invalid-version'
    make_ytdlp "${ytdlp_root}/2026.01.23/${YTDLP_ASSET}" \
        "invalid-version-${oversized_version}"
    rm -f -- "${ytdlp_root}/current"
    ln -s 2026.01.23 "${ytdlp_root}/current"
    status=0
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" \
        "${RUNTIME_MANAGER}" require >"${diagnostic_file}" 2>&1 || status=$?
    assert_equals 69 "${status}" 'oversized invalid yt-dlp version is rejected'
    assert_file_contains "${diagnostic_file}" \
        'yt-dlp runtime validation failed: invalid version.' \
        'invalid yt-dlp version retains its error context'
    assert_file_contains "${diagnostic_file}" '[diagnostic truncated]' \
        'invalid yt-dlp version diagnostic reports truncation'
    assert_runtime_diagnostic_size "${diagnostic_file}" 'invalid yt-dlp version diagnostic'
    rm -f -- "${ytdlp_root}/current"
    ln -s -- "${current_ytdlp_target}" "${ytdlp_root}/current"
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" require \
        >/dev/null || fail 'valid exact yt-dlp version was rejected after diagnostic validation'

    status=0
    diagnostic=$(
        MOCK_YTDLP_OMIT_AUDIO_QUALITY=1 MOCK_NETWORK_FORBIDDEN=1 \
            "${runtime_env[@]}" "${RUNTIME_MANAGER}" require 2>&1
    ) || status=$?
    [[ ${status} == 69 ]] \
        || fail "incomplete managed yt-dlp capability set returned ${status}, expected 69"
    grep -Fq 'required option is absent: --audio-quality' <<<"${diagnostic}" \
        || fail 'managed yt-dlp capability contract omitted --audio-quality'

    # A description, a longer option or different case cannot supply the switch.
    for omitted_option in \
        --abort-on-unavailable-fragments --audio-multistreams --write-subs \
        --no-write-subs --no-write-auto-subs --keep-fragments \
        --sub-format --sub-langs --convert-subs --postprocessor-args \
        --no-embed-metadata --no-embed-subs --keep-video \
        --ffmpeg-location --no-warnings; do
        status=0
        MOCK_YTDLP_OMIT_OPTION="${omitted_option}" MOCK_NETWORK_FORBIDDEN=1 \
            "${runtime_env[@]}" "${RUNTIME_MANAGER}" prepare require \
            >"${attestation}" 2>"${diagnostic_file}" || status=$?
        [[ ${status} == 69 ]] \
            || fail "managed runtime without ${omitted_option} returned ${status}, expected 69"
        grep -Fx -- "Error: yt-dlp runtime validation failed: required option is absent: ${omitted_option}" \
            "${diagnostic_file}" >/dev/null || fail "missing diagnostic for ${omitted_option}"
        cmp -s -- /dev/null "${attestation}" || fail "unexpected attestation without ${omitted_option}"
    done

    status=0
    MOCK_DENO_PROBE_FAILURE=1 MOCK_NETWORK_FORBIDDEN=1 \
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" require >"${diagnostic_file}" 2>&1 || status=$?
    [[ ${status} == 69 ]] \
        || fail "failed Deno probe returned ${status}, expected 69"
    assert_file_contains "${diagnostic_file}" 'Deno runtime validation failed: --version probe returned status 65.' \
        'bounded Deno failure diagnostic'
    assert_runtime_diagnostic_size "${diagnostic_file}" 'Deno failure diagnostic'

    make_deno "${deno_root}/2.9.4/deno" '2.9.4+metadata'
    rm -f -- "${deno_root}/current"
    ln -s 2.9.4 "${deno_root}/current"
    status=0
    diagnostic=$(
        MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" \
            "${RUNTIME_MANAGER}" require 2>&1
    ) || status=$?
    [[ ${status} == 69 ]] \
        || fail "suffixed managed Deno version returned ${status}, expected 69"
    grep -Fq 'stable X.Y.Z version' <<<"${diagnostic}" \
        || fail 'suffixed managed Deno version diagnostic is missing'
    rm -f -- "${deno_root}/current"
    ln -s 2.8.0 "${deno_root}/current"
}

test_deno_version_bounds() {
    local version status
    local diagnostic_file="${TEST_ROOT}/deno-minimum.log"

    # Strip leading zeros only for the minimum check. The installed version
    # must still match its directory, even at the exact minimum.
    # The last two versions also exceed Bash's fixed-width arithmetic.
    for version in 0.9.9 01.9.9 2.0.0 2.2.9 2.02.9 02.02.9 2.3.0 02.03.0 \
        18446744073709551618.0.0 2.18446744073709551618.0; do
        make_deno "${deno_root}/${version}/deno" "${version}"
        rm -f -- "${deno_root}/current"
        ln -s -- "${version}" "${deno_root}/current"
        status=0
        MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" \
            "${RUNTIME_MANAGER}" require >"${diagnostic_file}" 2>&1 || status=$?
        case ${version} in
            0.9.9 | 01.9.9 | 2.0.0 | 2.2.9 | 2.02.9 | 02.02.9)
                assert_equals 69 "${status}" "obsolete Deno ${version} is rejected"
                assert_file_has_line "${diagnostic_file}" \
                    'Error: Deno runtime validation failed: Deno 2.3.0 or later is required.' \
                    "Deno ${version} reports the minimum"
                ;;
            *)
                assert_equals 0 "${status}" "supported Deno ${version} is accepted"
                ;;
        esac
    done
    rm -f -- "${deno_root}/current"
    ln -s 2.8.0 "${deno_root}/current"
}

test_invalid_runtime_path() {
    local path_status=0
    local path_error=''
    local prepare_status=0
    local prepare_error=''

    # Invalid path requests must fail with a precise usage diagnostic.
    path_error=$(
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" path invalid-component 2>&1
    ) || path_status=$?
    [[ ${path_status} == 2 ]] \
        || fail "invalid path component returned ${path_status}, expected 2"
    grep -Fq 'unknown runtime component for path:' <<<"${path_error}" \
        || fail 'invalid path component diagnostic is missing'

    prepare_error=$(
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" prepare invalid-action 2>&1
    ) || prepare_status=$?
    [[ ${prepare_status} == 2 ]] \
        || fail "invalid prepare action returned ${prepare_status}, expected 2"
    grep -Fq 'prepare requires an action: update or require.' <<<"${prepare_error}" \
        || fail 'invalid prepare action diagnostic is missing'
}

test_mismatched_ytdlp_candidate() {
    local mismatch_data_home="${TEST_ROOT}/version-mismatch-data"
    local mismatch_ytdlp_root="${mismatch_data_home}/yt-dlp-aria2-downloader/runtime/yt-dlp"
    local mismatch_status=0
    local mismatch_error=''

    # A downloaded executable whose own version does not match the immutable
    # release tag must never be activated.
    rm -rf -- "${mismatch_data_home}"
    mismatch_error=$(
        "${runtime_env[@]}" \
            XDG_DATA_HOME="${mismatch_data_home}" \
            MOCK_YTDLP_ASSET_VERSION_OVERRIDE=2026.07.05 \
            "${RUNTIME_MANAGER}" ensure 2>&1
    ) || mismatch_status=$?
    [[ ${mismatch_status} == 1 ]] \
        || fail "mismatched yt-dlp candidate returned ${mismatch_status}, expected 1"
    grep -Fq 'does not match resolved release' <<<"${mismatch_error}" \
        || fail 'mismatched yt-dlp candidate diagnostic is missing'
    [[ ! -L ${mismatch_ytdlp_root}/current ]] \
        || fail 'mismatched yt-dlp candidate was activated'
}

test_mismatched_deno_candidate() {
    local mismatch_data_home="${TEST_ROOT}/deno-version-mismatch-data"
    local mismatch_deno_root="${mismatch_data_home}/yt-dlp-aria2-downloader/runtime/deno"
    local mismatch_status=0
    local mismatch_error=''

    # A checksum-valid archive remains bound to the exact release tag used to
    # obtain it. The executable inside may not silently select another version.
    rm -rf -- "${mismatch_data_home}"
    mismatch_error=$(
        "${runtime_env[@]}" \
            XDG_DATA_HOME="${mismatch_data_home}" \
            MOCK_DENO_ASSET_VERSION_OVERRIDE=2.8.0 \
            "${RUNTIME_MANAGER}" ensure 2>&1
    ) || mismatch_status=$?
    [[ ${mismatch_status} == 1 ]] \
        || fail "mismatched Deno candidate returned ${mismatch_status}, expected 1"
    grep -Fq 'does not match resolved release' <<<"${mismatch_error}" \
        || fail 'mismatched Deno candidate diagnostic is missing'
    [[ ! -L ${mismatch_deno_root}/current ]] \
        || fail 'mismatched Deno candidate was activated'
}

assert_rejected_release_url() {
    local component=$1 repository=$2 location=$3 diagnostic=$4
    local data_home='' root='' status=0
    local override=MOCK_YTDLP_EFFECTIVE_URL_OVERRIDE

    data_home=$(mktemp -d -- "${TEST_ROOT}/release-url.XXXXXXXX")
    root="${data_home}/yt-dlp-aria2-downloader/runtime"
    if [[ ${component} == deno ]]; then
        override=MOCK_DENO_EFFECTIVE_URL_OVERRIDE
        make_ytdlp "${root}/yt-dlp/2026.06.09/${YTDLP_ASSET}" 2026.06.09
        ln -s 2026.06.09 "${root}/yt-dlp/current"
    fi
    : >"${URL_LOG}"
    "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" "${override}=${location}" \
        "${RUNTIME_MANAGER}" ensure >"${data_home}/out" 2>"${data_home}/err" || status=$?
    assert_equals 1 "${status}" "${component} rejected release URL"
    assert_equals "https://github.com/${repository}/releases/latest" "$(<"${URL_LOG}")" \
        "${component} rejection stops before any download"
    [[ ! -s ${data_home}/out && ! -L ${root}/${component}/current ]] \
        || fail "${component} rejection produced output or activated a runtime"
    assert_file_contains "${data_home}/err" "${diagnostic}" "${component} release diagnostic"
    assert_file_not_contains "${data_home}/err" "${location}" "${component} release URL disclosure"
}

test_release_location_and_archive_hardening() {
    local deno_redirect_data="${TEST_ROOT}/deno-redirect-data"
    local deno_redirect_root="${deno_redirect_data}/yt-dlp-aria2-downloader/runtime/deno"
    local symlink_member_data="${TEST_ROOT}/deno-symlink-member-data"
    local symlink_member_root="${symlink_member_data}/yt-dlp-aria2-downloader/runtime/deno"
    local ytdlp_redirect_data="${TEST_ROOT}/ytdlp-redirect-data"
    local ytdlp_redirect_root="${ytdlp_redirect_data}/yt-dlp-aria2-downloader/runtime/yt-dlp"
    local error_output=''
    local status=0

    error_output=$(
        "${runtime_env[@]}" \
            XDG_DATA_HOME="${ytdlp_redirect_data}" \
            MOCK_YTDLP_EFFECTIVE_URL_OVERRIDE='https://example.invalid/yt-dlp/releases/tag/2026.07.04' \
            "${RUNTIME_MANAGER}" ensure 2>&1
    ) || status=$?
    [[ ${status} == 1 ]] \
        || fail "cross-host yt-dlp redirect returned ${status}, expected 1"
    grep -Fq 'escaped the expected GitHub repository' <<<"${error_output}" \
        || fail 'cross-host yt-dlp redirect diagnostic is missing'
    [[ ! -L ${ytdlp_redirect_root}/current ]] \
        || fail 'cross-host yt-dlp redirect activated a runtime'

    status=0
    error_output=$(
        "${runtime_env[@]}" \
            XDG_DATA_HOME="${deno_redirect_data}" \
            MOCK_DENO_EFFECTIVE_URL_OVERRIDE='https://example.invalid/deno/releases/tag/v2.9.5' \
            "${RUNTIME_MANAGER}" ensure 2>&1
    ) || status=$?
    [[ ${status} == 1 ]] \
        || fail "cross-host Deno redirect returned ${status}, expected 1"
    grep -Fq 'Deno latest-release lookup escaped the expected GitHub repository' \
        <<<"${error_output}" || fail 'cross-host Deno redirect diagnostic is missing'
    [[ ! -L ${deno_redirect_root}/current ]] \
        || fail 'cross-host Deno redirect activated a runtime'

    assert_rejected_release_url yt-dlp yt-dlp/yt-dlp \
        'https://github.com/yt-dlp/yt-dlp/releases' \
        'yt-dlp latest-release lookup returned an invalid tag URL.'
    assert_rejected_release_url yt-dlp yt-dlp/yt-dlp \
        'https://github.com/yt-dlp/yt-dlp/releases/tag/2026.08.20.123456' \
        'yt-dlp latest-release lookup returned an invalid stable version tag.'
    assert_rejected_release_url deno denoland/deno \
        'https://github.com/denoland/deno/releases/tag/2.9.5' \
        'Deno latest-release lookup returned an invalid stable tag URL.'
    assert_rejected_release_url deno denoland/deno \
        'https://github.com/denoland/deno-other/releases/tag/v2.9.5' \
        'Deno latest-release lookup escaped the expected GitHub repository.'

    status=0
    error_output=$(
        "${runtime_env[@]}" \
            XDG_DATA_HOME="${symlink_member_data}" \
            MOCK_DENO_SYMLINK_MEMBER=1 \
            "${RUNTIME_MANAGER}" ensure 2>&1
    ) || status=$?
    [[ ${status} == 1 ]] \
        || fail "symlink Deno archive member returned ${status}, expected 1"
    grep -Fq 'extracted deno member is not a regular file' <<<"${error_output}" \
        || fail 'symlink Deno archive member diagnostic is missing'
    [[ ! -L ${symlink_member_root}/current ]] \
        || fail 'symlink Deno archive member was activated'
}

test_symlinked_managed_data_root() {
    local symlink_data_home="${TEST_ROOT}/symlink-data"
    local sentinel_root="${TEST_ROOT}/symlink-sentinel"
    local sentinel_mode=''
    local status=0

    # The application root must be rejected before mkdir -p can follow it and
    # create or chmod runtime paths in an unrelated target tree.
    mkdir -p -- "${symlink_data_home}" "${sentinel_root}"
    chmod 0750 -- "${sentinel_root}"
    printf 'unchanged\n' >"${sentinel_root}/sentinel"
    ln -s -- "${sentinel_root}" \
        "${symlink_data_home}/yt-dlp-aria2-downloader"

    "${runtime_env[@]}" XDG_DATA_HOME="${symlink_data_home}" \
        "${RUNTIME_MANAGER}" versions >/dev/null 2>&1 || status=$?
    [[ ${status} == 73 ]] \
        || fail "symlinked managed data root returned ${status}, expected 73"
    [[ ! -e ${sentinel_root}/runtime ]] \
        || fail 'symlinked managed data root created runtime state in its target'
    assert_file_contains "${sentinel_root}/sentinel" unchanged \
        'symlink target sentinel content'
    sentinel_mode=$(stat -c '%a' -- "${sentinel_root}")
    [[ ${sentinel_mode} == 750 ]] \
        || fail 'symlinked managed data root changed target permissions'
}

test_missing_empty_gpg_capture() {
    local data_home="${TEST_ROOT}/missing-empty-gpg"
    local root="${data_home}/yt-dlp-aria2-downloader/runtime"
    local shim="${TEST_ROOT}/capture-stat"
    local real_stat status=0

    # Make the measured empty file disappear before Bash opens it. An
    # ordinary read at EOF also returns 1 for a valid empty GnuPG reply.
    real_stat=$(command -v stat)
    mkdir -p -- "${shim}"
    cat >"${shim}/stat" <<'EOF_EMPTY_CAPTURE'
#!/usr/bin/env bash
set -euo pipefail
if [[ $# == 4 && $1 == -c && $2 == '%s' && $3 == -- &&
    $4 == "${MOCK_CAPTURE_ROOT:?}"/.runtime-probe.* && -f $4 && ! -s $4 ]]; then
    "${REAL_STAT:?}" "$@"
    rm -- "$4"
    : >"${MOCK_CAPTURE_REMOVED:?}"
    exit 0
fi
exec "${REAL_STAT:?}" "$@"
EOF_EMPTY_CAPTURE
    chmod 0700 -- "${shim}/stat"
    "${runtime_env[@]}" PATH="${shim}:${MOCK_BIN}:${PATH}" XDG_DATA_HOME="${data_home}" \
        REAL_STAT="${real_stat}" MOCK_CAPTURE_ROOT="${root}" MOCK_CAPTURE_REMOVED="${shim}/removed" \
        "${RUNTIME_MANAGER}" ensure >"${shim}/out" 2>"${shim}/err" || status=$?
    [[ -f ${shim}/removed ]] || test_error 'Empty GnuPG capture was not removed by the fixture.'
    assert_equals 1 "${status}" 'missing empty GnuPG capture must stop bootstrap'
    assert_file_contains "${shim}/err" 'unable to read the bounded output from GnuPG key import.' \
        'missing empty GnuPG capture diagnostic'
    assert_file_not_contains "${shim}/err" '.runtime-probe.' 'private capture path in diagnostics'
    [[ ! -L ${root}/yt-dlp/current && ! -s ${shim}/out ]] \
        || fail 'missing empty GnuPG output allowed activation or unexpected stdout'
}

test_signature_failure_bootstrap() {
    local verify_fail_data_home="${TEST_ROOT}/verify-fail-data"
    local verify_fail_runtime_root="${verify_fail_data_home}/yt-dlp-aria2-downloader/runtime"
    local verify_fail_ytdlp_root="${verify_fail_runtime_root}/yt-dlp"
    local verify_failure_status=0
    local verify_failure_error=''
    local unverified_candidates=''
    local operation='' output_error=''

    # A fresh bootstrap must refuse a yt-dlp candidate whose signed manifest
    # cannot be verified. Import remains successful; only --verify is mutated.
    rm -rf -- "${verify_fail_data_home}"
    verify_failure_error=$(
        "${runtime_env[@]}" \
            XDG_DATA_HOME="${verify_fail_data_home}" \
            MOCK_GPG_VERIFY_FAIL=1 \
            "${RUNTIME_MANAGER}" ensure 2>&1
    ) || verify_failure_status=$?

    [[ ${verify_failure_status} == 1 ]] \
        || fail "signature-failure bootstrap returned ${verify_failure_status}, expected 1"
    grep -Fq \
        'yt-dlp bootstrap failed: SHA-256 manifest signature verification failed.' \
        <<<"${verify_failure_error}" \
        || fail 'signature-failure bootstrap missed the canonical verification diagnostic'
    [[ ! -L ${verify_fail_ytdlp_root}/current ]] \
        || fail 'signature-failure bootstrap activated an unverified yt-dlp runtime'
    [[ ! -L ${verify_fail_runtime_root}/deno/current ]] \
        || fail 'signature-failure bootstrap unexpectedly reached Deno activation'
    if [[ -d ${verify_fail_ytdlp_root} ]]; then
        unverified_candidates=$(
            find "${verify_fail_ytdlp_root}" -type f -name "${YTDLP_ASSET}" -print
        ) || fail 'unable to inspect signature-failure yt-dlp artifacts'
        [[ -z ${unverified_candidates} ]] \
            || fail 'signature-failure bootstrap retained an unverified yt-dlp candidate'
    fi

    # A successful command cannot authorize installation with an invalid capture.
    for operation in import verify; do
        verify_failure_status=0
        "${runtime_env[@]}" XDG_DATA_HOME="${TEST_ROOT}/gpg-${operation}" \
            MOCK_GPG_OUTPUT="${operation}" "${RUNTIME_MANAGER}" ensure \
            >"${TEST_ROOT}/gpg.out" 2>"${TEST_ROOT}/gpg.err" || verify_failure_status=$?
        [[ ${verify_failure_status} == 1 && ! -s ${TEST_ROOT}/gpg.out ]] \
            || fail "invalid GnuPG ${operation} output did not stop bootstrap"
        [[ ! -L ${TEST_ROOT}/gpg-${operation}/yt-dlp-aria2-downloader/runtime/yt-dlp/current ]] \
            || fail "invalid GnuPG ${operation} output allowed activation"
        if [[ ${operation} == import ]]; then
            output_error='GnuPG key import exceeded the 262144-byte output limit.'
            assert_file_contains "${TEST_ROOT}/gpg.err" '[diagnostic truncated]' \
                'oversized GnuPG diagnostic was not truncated'
        else
            output_error='invalid NUL in GnuPG signature verification output.'
            if grep -Fq 'successful import diagnostic' "${TEST_ROOT}/gpg.err"; then
                fail 'verification repeated a stale import diagnostic'
            fi
        fi
        assert_file_contains "${TEST_ROOT}/gpg.err" "${output_error}" \
            "missing bounded GnuPG ${operation} diagnostic"
    done
}

test_fresh_runtime_bootstrap() {
    local parent="${TEST_ROOT}/inherited-mode"
    local fresh_data_home="${parent}/fresh-data"
    local directory mode
    local fresh_runtime_root="${fresh_data_home}/yt-dlp-aria2-downloader/runtime"
    local fresh_ytdlp_root="${fresh_runtime_root}/yt-dlp"
    local fresh_deno_root="${fresh_runtime_root}/deno"
    local attestation="${TEST_ROOT}/fresh-bootstrap.stdout"
    local diagnostics="${TEST_ROOT}/fresh-bootstrap.stderr"
    local expected_attestation="${TEST_ROOT}/fresh-bootstrap.expected"

    # A completely empty managed-runtime tree must bootstrap both components.
    # This exercises the bootstrap paths, not only already-installed updates.
    mkdir -p -- "${parent}"
    chmod -- 2700 "${parent}"
    rm -rf -- "${fresh_data_home}"
    : >"${URL_LOG}"
    : >"${GPGCONF_LOG}"
    : >"${YTDLP_EXEC_PATH_LOG}"
    rm -f -- "${FD_LEAK_MARKER}" "${NETWORK_MARKER}" "${YTDLP_NETWORK_MARKER}"

    "${runtime_env[@]}" XDG_DATA_HOME="${fresh_data_home}" \
        "${RUNTIME_MANAGER}" prepare update >"${attestation}" 2>"${diagnostics}" || {
        cat -- "${diagnostics}" >&2
        fail 'fresh runtime bootstrap failed'
    }
    assert_file_not_contains "${diagnostics}" 'Error: no previous' \
        'fresh installation must not report a failed explicit rollback'
    printf 'runtime-contract=1\nyt-dlp-path=%s\nyt-dlp-version=2026.07.04\ndeno-path=%s\ndeno-version=2.9.5\n' \
        "${fresh_ytdlp_root}/2026.07.04/${YTDLP_ASSET}" \
        "${fresh_deno_root}/2.9.5/deno" >"${expected_attestation}" \
        || test_error 'Cannot prepare the expected fresh bootstrap attestation.'
    cmp -s -- "${expected_attestation}" "${attestation}" || {
        case $? in
            1) fail 'fresh bootstrap runtime attestation differs from the five expected records' ;;
            *) test_error 'Cannot compare the fresh bootstrap runtime attestation.' ;;
        esac
    }

    assert_link_target \
        "${fresh_ytdlp_root}/current" \
        2026.07.04 \
        'fresh yt-dlp bootstrap failed'

    assert_link_target \
        "${fresh_deno_root}/current" \
        2.9.5 \
        'fresh Deno bootstrap failed'

    # Retention accepts private runtime directories with exactly mode 0700.
    mode=$(stat -c '%a' -- "${parent}") || test_error 'Cannot inspect the bootstrap directory mode.'
    assert_equals 2700 "${mode}" 'preserve the data parent mode'
    for directory in "${fresh_runtime_root}" "${fresh_ytdlp_root}" "${fresh_deno_root}" \
        "${fresh_ytdlp_root}/2026.07.04" "${fresh_deno_root}/2.9.5"; do
        mode=$(stat -c '%a' -- "${directory}") || test_error 'Cannot inspect the bootstrap directory mode.'
        assert_equals 700 "${mode}" 'clear inherited directory bits'
    done

    grep -Fq \
        '/yt-dlp/yt-dlp/releases/download/2026.07.04/' \
        "${URL_LOG}" \
        || fail 'fresh yt-dlp bootstrap did not use its exact release tag'

    grep -Fq \
        '/denoland/deno/releases/download/v2.9.5/' \
        "${URL_LOG}" \
        || fail 'fresh Deno bootstrap did not use its exact release tag'

    [[ ! -e ${FD_LEAK_MARKER} ]] \
        || fail 'fresh bootstrap leaked the runtime lock to a child process'

    grep -Fq -- "${fresh_runtime_root}/.yt-dlp-bootstrap." "${YTDLP_EXEC_PATH_LOG}" \
        || fail 'fresh yt-dlp bootstrap did not execute its candidate below RUNTIME_ROOT'
    assert_file_not_contains "${YTDLP_EXEC_PATH_LOG}" '/tmp/.yt-dlp-bootstrap.' \
        'fresh yt-dlp bootstrap execution log'
    grep -Fq -- '--kill gpg-agent' "${GPGCONF_LOG}" \
        || fail 'fresh yt-dlp bootstrap did not terminate its ephemeral gpg-agent'
    grep -Fq -- '--homedir /tmp/.yt-dlp-gpg.' "${GPGCONF_LOG}" \
        || fail 'gpg-agent cleanup did not target the short bootstrap homedir'
}

test_no_network_require() {
    local status=0

    # Strict no-network require mode: both success and missing-runtime failure must
    # happen without invoking curl or an updater requested by personal yt-dlp
    # configuration.
    mkdir -p -- "${HOME_DIR}/.config/yt-dlp"
    printf '%s\n' '--update' >"${HOME_DIR}/.config/yt-dlp/config"
    rm -f -- "${NETWORK_MARKER}" "${YTDLP_NETWORK_MARKER}" "${URL_LOG}"
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" require
    [[ ! -e ${NETWORK_MARKER} ]] || fail 'require mode invoked the network'
    [[ ! -e ${YTDLP_NETWORK_MARKER} ]] \
        || fail 'require mode honored personal yt-dlp update configuration'
    rm -f -- "${deno_root}/current"
    status=0
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" require >/dev/null 2>&1 || status=$?
    [[ ${status} == 69 ]] || fail "missing-runtime require returned ${status}, expected 69"
    [[ ! -e ${NETWORK_MARKER} ]] || fail 'failed require mode invoked the network'
    ln -s 2.8.0 "${deno_root}/current"
}

test_invalid_active_runtime_recovery() {
    local require_status=0

    # `ensure` must validate an executable active runtime and recover locally
    # instead of accepting a corrupted current target.
    make_ytdlp "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" malformed-version
    rm -f -- "${NETWORK_MARKER}" "${URL_LOG}"
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" ensure >/dev/null
    [[ ! -e ${NETWORK_MARKER} ]] || fail 'ensure consulted the network while recovering an invalid active yt-dlp'
    assert_link_target "${ytdlp_root}/current" 2026.03.17 'ensure did not roll back an invalid active yt-dlp runtime'

    # Restore the canonical state before independently qualifying update recovery.
    make_ytdlp "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" 2026.06.09
    rm -f -- "${ytdlp_root}/current" "${ytdlp_root}/previous"
    ln -s 2026.06.09 "${ytdlp_root}/current"
    ln -s 2026.03.17 "${ytdlp_root}/previous"

    # A malformed active yt-dlp version must be recovered locally before any
    # yt-dlp update lookup is attempted.
    make_ytdlp "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" malformed-version
    rm -f -- "${YTDLP_NETWORK_MARKER}" "${URL_LOG}"
    "${runtime_env[@]}" \
        MOCK_YTDLP_NETWORK_FORBIDDEN=1 \
        MOCK_DENO_LATEST_VERSION=2.8.0 \
        "${RUNTIME_MANAGER}" update >/dev/null
    [[ ! -e ${YTDLP_NETWORK_MARKER} ]] \
        || fail 'malformed active yt-dlp consulted the network before local recovery'
    assert_link_target "${ytdlp_root}/current" 2026.03.17 \
        'malformed active yt-dlp was not rolled back locally'

    # Restore the canonical state for the remaining update/rollback scenarios.
    make_ytdlp "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" 2026.06.09
    rm -f -- "${ytdlp_root}/current" "${ytdlp_root}/previous"
    ln -s 2026.06.09 "${ytdlp_root}/current"
    ln -s 2026.03.17 "${ytdlp_root}/previous"

    # With no usable previous target, mutating modes reinstall through the
    # authenticated bootstrap while strict require remains offline and read-only.
    make_ytdlp "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" malformed-version
    rm -f -- "${ytdlp_root}/previous" "${NETWORK_MARKER}" "${URL_LOG}"
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" \
        "${RUNTIME_MANAGER}" require >/dev/null 2>&1 || require_status=$?
    [[ ${require_status} == 69 ]] \
        || fail "invalid no-previous require returned ${require_status}, expected 69"
    [[ ! -e ${NETWORK_MARKER} ]] \
        || fail 'invalid no-previous require invoked the network'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" ensure >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.07.04 \
        'ensure did not reinstall an invalid yt-dlp runtime without previous'

    make_deno "${deno_root}/2.8.0/deno" malformed-version
    rm -f -- "${deno_root}/previous"
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" ensure >/dev/null
    assert_link_target "${deno_root}/current" 2.9.5 \
        'ensure did not reinstall an invalid Deno runtime without previous'

    # Restore the canonical pre-update state for the remaining scenarios.
    rm -f -- "${ytdlp_root}/current" "${ytdlp_root}/previous" \
        "${deno_root}/current" "${deno_root}/previous"
    rm -rf -- "${ytdlp_root}/2026.07.04" "${deno_root}/2.9.5"
    make_ytdlp "${ytdlp_root}/2026.06.09/${YTDLP_ASSET}" 2026.06.09
    make_deno "${deno_root}/2.8.0/deno" 2.8.0
    ln -s 2026.06.09 "${ytdlp_root}/current"
    ln -s 2026.03.17 "${ytdlp_root}/previous"
    ln -s 2.8.0 "${deno_root}/current"
    ln -s 2.7.0 "${deno_root}/previous"
}

make_recovery_fixture() {
    local data_home=$1
    local root="${data_home}/yt-dlp-aria2-downloader/runtime"

    make_ytdlp "${root}/yt-dlp/2026.06.09/${YTDLP_ASSET}" 2026.06.09
    make_ytdlp "${root}/yt-dlp/2026.03.17/${YTDLP_ASSET}" 2026.03.17
    make_deno "${root}/deno/2.8.0/deno" 2.8.0
    make_deno "${root}/deno/2.7.0/deno" 2.7.0
    ln -s 2026.06.09 "${root}/yt-dlp/current"
    ln -s 2026.03.17 "${root}/yt-dlp/previous"
    ln -s 2.8.0 "${root}/deno/current"
    ln -s 2.7.0 "${root}/deno/previous"
}

test_exact_active_runtime_admission() {
    local component action data_home root asset active previous mismatch status channel
    local -a operation=()
    for channel in stable nightly; do
        for component in yt-dlp deno; do
            for action in require prepare-require ensure prepare-update; do
                data_home="${TEST_ROOT}/exact-${channel}-${component}-${action}"
                make_recovery_fixture "${data_home}"
                root="${data_home}/yt-dlp-aria2-downloader/runtime/${component}"
                if [[ ${component} == yt-dlp ]]; then
                    asset=${YTDLP_ASSET}
                    active=2026.06.09
                    previous=2026.03.17
                    mismatch=2026.07.04
                    make_ytdlp "${root}/${active}/${asset}" "${mismatch}"
                else
                    asset=deno
                    active=2.8.0
                    previous=2.7.0
                    mismatch=2.9.5
                    make_deno "${root}/${active}/${asset}" "${mismatch}"
                fi
                case ${action} in
                    require) operation=(require) ;;
                    prepare-require) operation=(prepare require) ;;
                    ensure) operation=(ensure) ;;
                    prepare-update) operation=(prepare update) ;;
                    *) return 64 ;;
                esac
                rm -f -- "${NETWORK_MARKER}"
                status=0
                "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                    YTDLP_ARIA2_YTDLP_CHANNEL="${channel}" MOCK_NETWORK_FORBIDDEN=1 \
                    "${RUNTIME_MANAGER}" "${operation[@]}" >"${data_home}/result" 2>"${data_home}/error" || status=$?
                if [[ ${action} == *require ]]; then
                    assert_equals 69 "${status}" 'exact active version is required offline'
                    assert_link_target "${root}/current" "${active}" 'require never repairs activation'
                    [[ ! -e ${NETWORK_MARKER} ]] || fail 'require consulted network for incoherent runtime'
                else
                    assert_equals 0 "${status}" 'local exact-version recovery succeeds'
                    assert_link_target "${root}/current" "${previous}" 'local recovery selects exact previous'
                fi
            done
        done
    done
}

test_deno_checksum_before_extraction() {
    local data_home="${TEST_ROOT}/checksum-admission"
    local root archive extraction execution status
    make_recovery_fixture "${data_home}"
    root="${data_home}/yt-dlp-aria2-downloader/runtime"
    archive="${data_home}/valid.zip"
    extraction="${data_home}/extracted"
    execution="${data_home}/executed"
    python3 -I -B - "${archive}" <<'PY_VALID_ZIP'
import sys
import zipfile
with zipfile.ZipFile(sys.argv[1], 'w') as archive:
    info = zipfile.ZipInfo('deno')
    info.external_attr = 0o100755 << 16
    archive.writestr(info, '#!/bin/bash\nprintf executed >"${MOCK_DENO_EXEC_MARKER}"\nprintf "deno 2.9.5 (stable, release)\\n"\n')
PY_VALID_ZIP
    status=0
    "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
        MOCK_DENO_REAL_ARCHIVE="${archive}" MOCK_DENO_WRONG_CHECKSUM=1 \
        MOCK_DENO_EXTRACTION_MARKER="${extraction}" MOCK_DENO_EXEC_MARKER="${execution}" \
        MOCK_YTDLP_STABLE_VERSION=2026.06.09 \
        "${RUNTIME_MANAGER}" update >"${data_home}/result" 2>"${data_home}/error" || status=$?
    # Update may keep the healthy installed pair; rejection is proven at the
    # extraction/execution/activation boundaries, not by an incidental status.
    assert_equals 0 "${status}" 'checksum failure retains a usable runtime'
    [[ ! -e ${extraction} && ! -e ${execution} ]] || fail 'bad checksum reached extraction or execution'
    assert_file_contains "${data_home}/error" 'checksum verification or extraction failed' 'wrong checksum diagnostic'
    assert_link_target "${root}/deno/current" 2.8.0 'checksum rejection preserves active'
    assert_link_target "${root}/deno/previous" 2.7.0 'checksum rejection preserves previous'
    "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
        MOCK_DENO_REAL_ARCHIVE="${archive}" MOCK_DENO_WRONG_CHECKSUM=0 \
        MOCK_DENO_EXTRACTION_MARKER="${extraction}" MOCK_DENO_EXEC_MARKER="${execution}" \
        MOCK_YTDLP_STABLE_VERSION=2026.06.09 \
        "${RUNTIME_MANAGER}" update <<<'parent input' >/dev/null
    [[ -e ${extraction} && -e ${execution} ]] || fail 'valid archive control did not execute'
    [[ ! -s ${extraction} ]] || fail 'Deno extraction consumed input intended for the caller'
    assert_link_target "${root}/deno/current" 2.9.5 'valid checksum activates valid archive'
}

test_runtime_link_exact_targets() {
    local name scenario data_home root target status
    for name in current previous; do
        for scenario in terminal-lf multiple-lf internal-lf cr slash dot dangling; do
            data_home="${TEST_ROOT}/link-target-${name}-${scenario}"
            make_recovery_fixture "${data_home}"
            root="${data_home}/yt-dlp-aria2-downloader/runtime/yt-dlp"
            case ${scenario} in
                terminal-lf) target=$'2026.03.17\n' ;;
                multiple-lf) target=$'2026.03.17\n\n' ;;
                internal-lf) target=$'2026.03\n.17' ;;
                cr) target=$'2026.03.17\r' ;;
                slash) target='other/2026.03.17' ;;
                dot) target='.2026.03.17' ;;
                dangling) target='2026.01.01' ;;
                *) fail "unknown runtime link scenario: ${scenario}" ;;
            esac
            rm -- "${root}/${name}"
            ln -s -- "${target}" "${root}/${name}"
            status=0
            if [[ ${name} == current ]]; then
                MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                    "${RUNTIME_MANAGER}" require >/dev/null 2>&1 || status=$?
                assert_equals 69 "${status}" "${name} ${scenario} admission"
            else
                MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                    "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null 2>&1 || status=$?
                assert_equals 1 "${status}" "${name} ${scenario} admission"
                assert_link_target "${root}/current" 2026.06.09 'rejected rollback changed current'
            fi
        done
    done
}

test_rollback_candidate_admission() {
    local component scenario data_home root asset current previous candidate
    local status marker before after valid_previous

    for component in yt-dlp deno; do
        if [[ ${component} == yt-dlp ]]; then
            asset=${YTDLP_ASSET}
            current=2026.06.09
            previous=2026.03.17
        else
            asset=deno
            current=2.8.0
            previous=2.7.0
        fi
        valid_previous=${previous}
        for scenario in file-symlink directory-symlink directory fifo wrong-version invalid-name; do
            previous=${valid_previous}
            data_home="${TEST_ROOT}/rollback-admission-${component}-${scenario}"
            make_recovery_fixture "${data_home}"
            root="${data_home}/yt-dlp-aria2-downloader/runtime/${component}"
            candidate="${root}/${previous}/${asset}"
            marker="${data_home}/untrusted-probe"
            before=$(stat -c '%d:%i:%s:%Y' -- "${root}/${current}/${asset}")
            before+=" $(sha256sum -- "${root}/${current}/${asset}")"
            case ${scenario} in
                file-symlink | directory-symlink)
                    mkdir "${data_home}/external"
                    printf '#!/usr/bin/env bash\nprintf executed >"%s"\nexit 1\n' \
                        "${marker}" >"${data_home}/external/${asset}"
                    chmod 0755 "${data_home}/external/${asset}"
                    if [[ ${scenario} == file-symlink ]]; then
                        rm -- "${candidate}"
                        ln -s "${data_home}/external/${asset}" "${candidate}"
                    else
                        mv -- "${root}/${previous}" "${root}/${previous}.saved"
                        ln -s "${data_home}/external" "${root}/${previous}"
                    fi
                    ;;
                directory)
                    rm -- "${candidate}"
                    mkdir -- "${candidate}"
                    ;;
                fifo)
                    rm -- "${candidate}"
                    mkfifo -- "${candidate}"
                    chmod 0700 "${candidate}"
                    ;;
                invalid-name)
                    # A direct executable in an impossible version directory
                    # must not even be probed through current or previous.
                    previous="${valid_previous}.invalid"
                    candidate="${root}/${previous}/${asset}"
                    mkdir -- "${root}/${previous}"
                    printf '#!/usr/bin/env bash\nprintf "executed\\n" >%q\n' "${marker}" >"${candidate}"
                    chmod 0755 "${candidate}"
                    "${candidate}" --version
                    assert_file_text_lf "${marker}" executed 'wrong probe marker' 'cannot read probe marker'
                    rm -- "${marker}"
                    ln -sfn -- "${previous}" "${root}/current"
                    status=0
                    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                        "${RUNTIME_MANAGER}" require >/dev/null 2>&1 || status=$?
                    assert_equals 69 "${status}" "${component} invalid active version name"
                    assert_link_target "${root}/current" "${previous}" 'offline admission changed current'
                    [[ ! -e ${marker} ]] || fail "${component} probed an invalid active version name"
                    ln -sfn -- "${current}" "${root}/current"
                    ln -sfn -- "${previous}" "${root}/previous"
                    ;;
                wrong-version)
                    if [[ ${component} == yt-dlp ]]; then
                        make_ytdlp "${candidate}" "${current}"
                    else
                        make_deno "${candidate}" "${current}"
                    fi
                    ;;
                *) fail "unknown rollback admission scenario: ${scenario}" ;;
            esac
            status=0
            MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" \
                XDG_DATA_HOME="${data_home}" \
                "${RUNTIME_MANAGER}" rollback "${component}" >/dev/null 2>"${data_home}/rollback.err" || status=$?
            assert_equals 1 "${status}" "${component} ${scenario} rollback admission"
            assert_file_contains "${data_home}/rollback.err" "Run 'runtime-manager.sh versions' before retrying." \
                'explicit rollback must advise checking the active versions'
            [[ ! -e ${marker} ]] || fail "${component} executed a rejected ${scenario} rollback candidate"
            assert_link_target "${root}/current" "${current}" 'rejected rollback changed current'
            assert_link_target "${root}/previous" "${previous}" 'rejected rollback changed previous'
            after=$(stat -c '%d:%i:%s:%Y' -- "${root}/${current}/${asset}")
            after+=" $(sha256sum -- "${root}/${current}/${asset}")"
            assert_equals "${before}" "${after}" 'rejected rollback changed the active executable'

            # Recovery must not attest the same invalid previous that explicit
            # rollback rejected. It may only activate a verified bootstrap.
            rm -- "${root}/${current}/${asset}"
            printf 'runtime-contract=1\nyt-dlp-path=%s\nyt-dlp-version=2026.07.04\ndeno-path=%s\ndeno-version=2.9.5\n' \
                "${data_home}/yt-dlp-aria2-downloader/runtime/yt-dlp/2026.07.04/${YTDLP_ASSET}" \
                "${data_home}/yt-dlp-aria2-downloader/runtime/deno/2.9.5/deno" >"${data_home}/expected-attestation"
            "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" "${RUNTIME_MANAGER}" prepare update \
                >"${data_home}/actual-attestation" 2>"${data_home}/recovery.err"
            assert_file_contains "${data_home}/recovery.err" "no verified previous ${component} runtime is usable" \
                'recovery did not reach the fresh installation'
            assert_file_not_contains "${data_home}/recovery.err" 'before retrying' \
                'successful recovery must not request a retry'
            cmp -s -- "${data_home}/expected-attestation" "${data_home}/actual-attestation" || {
                case $? in
                    1) fail 'recovery did not emit the expected runtime attestation' ;;
                    *) test_error 'Cannot compare the recovery attestation with its expected content.' ;;
                esac
            }
            MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                "${RUNTIME_MANAGER}" require
            [[ ! -e ${marker} ]] || fail "${component} recovery executed a rejected ${scenario} previous runtime"
        done
    done
}

assert_activation_journal_cleared() {
    (($# == 2)) || test_error 'Expected a runtime component root and a journal assertion label.'
    local root=$1 label=$2
    [[ -d ${root} && ! -L ${root} && -x ${root} ]] \
        || test_error 'Cannot inspect the runtime component root for an activation journal.'
    [[ ! -e ${root}/.activation-journal && ! -L ${root}/.activation-journal ]] || fail "${label}"
}

test_structurally_missing_active_recovery() {
    local component scenario previous_state data_home root asset current previous
    local expected before after

    for component in yt-dlp deno; do
        if [[ ${component} == yt-dlp ]]; then
            asset=${YTDLP_ASSET}
            current=2026.06.09
            previous=2026.03.17
        else
            asset=deno
            current=2.8.0
            previous=2.7.0
        fi
        for scenario in absent-link missing-directory missing-binary nonexecutable; do
            for previous_state in valid absent; do
                data_home="${TEST_ROOT}/structural-${component}-${scenario}-${previous_state}"
                make_recovery_fixture "${data_home}"
                root="${data_home}/yt-dlp-aria2-downloader/runtime/${component}"
                before=$(sha256sum -- "${root}/${previous}/${asset}")
                case ${scenario} in
                    absent-link) rm -- "${root}/current" ;;
                    missing-directory) mv -- "${root}/${current}" "${root}/${current}.saved" ;;
                    missing-binary) rm -- "${root}/${current}/${asset}" ;;
                    nonexecutable) chmod 0600 "${root}/${current}/${asset}" ;;
                    *) fail "unknown structural recovery scenario: ${scenario}" ;;
                esac
                rm -f -- "${NETWORK_MARKER}"
                if [[ ${previous_state} == valid ]]; then
                    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                        "${RUNTIME_MANAGER}" ensure >/dev/null
                    [[ ! -e ${NETWORK_MARKER} ]] || fail 'local recovery tried the network'
                    expected=${previous}
                else
                    rm -- "${root}/previous"
                    "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                        "${RUNTIME_MANAGER}" ensure >/dev/null
                    if [[ ${component} == yt-dlp ]]; then
                        expected=2026.07.04
                    else
                        expected=2.9.5
                    fi
                fi
                assert_link_target "${root}/current" "${expected}" 'structural recovery did not activate a usable runtime'
                MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                    "${RUNTIME_MANAGER}" prepare require >/dev/null
                assert_activation_journal_cleared "${root}" 'structural recovery left an activation journal'
                if [[ ${scenario} == absent-link && ${previous_state} == valid ]]; then
                    assert_link_target "${root}/previous" "${previous}" 'recovery lost the previous version'
                    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                        "${RUNTIME_MANAGER}" rollback "${component}" >"${data_home}/output" 2>"${data_home}/report"
                    [[ -f ${data_home}/output && ! -s ${data_home}/output ]] \
                        || fail 'idempotent rollback must leave stdout empty'
                    assert_file_text_lf "${data_home}/report" "${component} rollback target is active: ${previous}." \
                        'rollback claimed a version switch' 'cannot read rollback result'
                    assert_link_target "${root}/current" "${previous}" 'idempotent rollback changed current'
                    assert_link_target "${root}/previous" "${previous}" 'idempotent rollback changed previous'
                    assert_activation_journal_cleared "${root}" 'idempotent rollback left a journal'
                fi
                after=$(sha256sum -- "${root}/${previous}/${asset}")
                assert_equals "${before}" "${after}" 'structural recovery changed the previous executable'
            done
        done
    done
}

test_missing_old_activation_journal() {
    local component phase previous_state data_home root previous new_version status
    local field target old invalid
    local source_copy="${TEST_ROOT}/runtime-activation-functions.sh"
    local -a phases=()

    sed '$d' "${RUNTIME_MANAGER}" >"${source_copy}"
    # A broken current or previous link can contain an ordinary single
    # component that is not a version. Replay before the current-link swap
    # must compare and restore exact names, even with a real shorter sibling.
    for field in old previous; do
        for target in '-' 'v='; do
            root="${TEST_ROOT}/journal-exact-${field}-${target}"
            mkdir -p -- "${root}/v" "${root}/${target}" "${root}/2.7.0" "${root}/2.8.0" "${root}/2.9.5"
            old=2.8.0
            previous=2.7.0
            if [[ ${field} == old ]]; then
                old=${target}
            else
                previous=${target}
            fi
            ln -s -- "${old}" "${root}/current"
            ln -s -- "${old}" "${root}/previous"
            bash -c 'source "$1"; write_activation_journal "$2" "$3" "$4" 2.9.5' \
                bash "${source_copy}" "${root}" "${old}" "${previous}"
            [[ -f ${root}/.activation-journal && ! -L ${root}/.activation-journal ]] \
                || fail 'missing exact-target activation journal'
            bash -c 'source "$1"; recover_activation_transaction "$2"' \
                bash "${source_copy}" "${root}"
            assert_link_target "${root}/current" "${old}" 'journal altered uncommitted current'
            assert_link_target "${root}/previous" "${previous}" 'journal changed the exact previous name'
            assert_activation_journal_cleared "${root}" 'exact-target replay retained its journal'
        done
    done
    root="${TEST_ROOT}/journal-invalid"
    mkdir -p -- "${root}/2.7.0" "${root}/2.8.0"
    ln -s 2.8.0 "${root}/current"
    ln -s 2.7.0 "${root}/previous"
    # The active name is a proper prefix of the recorded destination.
    # Losing the last digit would authorize removal of the rollback link.
    mkdir -- "${root}/2.8.01"
    printf 'old=-\nprevious=-\nnew=2.8.01\n' >"${root}/.activation-journal"
    status=0
    bash -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
        bash "${source_copy}" "${root}" 2>"${root}/conflict.log" || status=$?
    assert_equals 1 "${status}" 'activation target prefix matched current'
    assert_file_text_lf "${root}/conflict.log" \
        "Error: runtime activation journal does not match current state below ${root}." \
        'missing activation conflict diagnostic' 'cannot inspect activation conflict diagnostic'
    assert_file_text_lf "${root}/.activation-journal" $'old=-\nprevious=-\nnew=2.8.01' \
        'activation conflict changed the journal' 'cannot inspect the conflicting journal'
    assert_link_target "${root}/current" 2.8.0 'activation conflict changed current'
    assert_link_target "${root}/previous" 2.7.0 'activation conflict changed previous'

    # Identify the damaged journal without including the rejected field.
    for invalid in $'old=../x\nprevious=-\nnew=2.8.0' $'old=-\nprevious=.x\nnew=2.8.0' \
        $'old=-\nprevious=-\nnew=x/y'; do
        printf '%s\n' "${invalid}" >"${root}/.activation-journal"
        status=0
        bash -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
            bash "${source_copy}" "${root}" 2>"${root}/invalid.log" || status=$?
        assert_equals 1 "${status}" 'invalid journal target'
        assert_file_text_lf "${root}/invalid.log" "Error: invalid runtime activation journal: ${root}/.activation-journal" \
            'journal target diagnostic' 'cannot inspect journal target diagnostic'
        assert_file_text_lf "${root}/.activation-journal" "${invalid}" \
            'invalid journal replaced' 'cannot inspect invalid journal'
        assert_link_target "${root}/current" 2.8.0 'invalid target changed current'
        assert_link_target "${root}/previous" 2.7.0 'invalid target changed previous'
    done
    # The committed new target matches current even if a duplicate overrides
    # old. A missed rejection would therefore complete replay, not fail later.
    for invalid in $'old=\nprevious=-' $'old=-\nprevious=' \
        $'old=2.7.0\nold-literal=-\nprevious=-' \
        $'old=2.7.0\nprevious=-\nprevious-literal=-' \
        $'old-literal=2.7.0\nprevious=-' \
        $'old=2.7.0\nprevious-literal=2.8.0'; do
        printf '%s\nnew=2.8.0\n' "${invalid}" >"${root}/.activation-journal"
        status=0
        bash -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
            bash "${source_copy}" "${root}" || status=$?
        assert_equals 1 "${status}" 'invalid literal journal field'
        assert_file_text_lf "${root}/.activation-journal" "${invalid}"$'\nnew=2.8.0' \
            'invalid literal changed the journal' 'cannot inspect the rejected journal'
        assert_link_target "${root}/current" 2.8.0 'invalid literal changed current'
        assert_link_target "${root}/previous" 2.7.0 'invalid literal changed previous'
    done
    for invalid in 'old=2.7.\00000\nprevious=-\nnew=2.8.0\n' \
        'old=-\nprevious=-\nnew=2.8.0\n\000' 'old=-\nprevious=-\nnew=2.8.0' \
        'Old=-\nprevious=-\nnew=2.8.0\n'; do
        printf '%b' "${invalid}" >"${root}/expected"
        printf '%b' "${invalid}" >"${root}/.activation-journal"
        status=0
        bash -O nocasematch -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
            bash "${source_copy}" "${root}" || status=$?
        assert_equals 1 "${status}" 'damaged activation record'
        cmp -s -- "${root}/expected" "${root}/.activation-journal" \
            || fail 'rejected activation record was not preserved byte for byte'
        assert_link_target "${root}/current" 2.8.0 'damaged record changed current'
        assert_link_target "${root}/previous" 2.7.0 'damaged record changed previous'
    done
    printf 'keep\n' >"${root}/.Current.1.new"
    printf 'stale\n' >"${root}/.current.1.new"
    mkdir -- "${root}/.previous.2.new"
    printf 'keep\n' >"${root}/.previous.2.new/data"
    printf 'old=-\nprevious=2.7.0\nnew=2.8.0\n' >"${root}/.activation-journal"
    # Allow link publication but refuse to unlink the journal itself.
    status=0
    bash -c '
        source "$1" || exit 89
        rm() {
            local path
            for path in "$@"; do
                [[ ${path} != */.activation-journal ]] || return 1
            done
            command rm "$@"
        }
        recover_activation_transaction "$2"
    ' bash "${source_copy}" "${root}" || status=$?
    assert_equals 1 "${status}" 'recovery ignored a journal removal failure'
    assert_file_text_lf "${root}/.activation-journal" $'old=-\nprevious=2.7.0\nnew=2.8.0' \
        'failed removal changed the journal' 'missing journal after failed removal'
    # A directory matching a temporary name must survive both cleanup paths.
    bash -O nocaseglob -O failglob -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
        bash "${source_copy}" "${root}" || fail 'stale directory blocked journal replay'
    assert_activation_journal_cleared "${root}" 'valid recovery left the journal'
    assert_file_text_lf "${root}/.Current.1.new" keep 'wrong-case file changed' 'missing wrong-case file'
    [[ ! -e ${root}/.current.1.new && ! -L ${root}/.current.1.new ]] || fail 'stale activation file retained'
    bash -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
        bash "${source_copy}" "${root}" || fail 'stale directory blocked recovery without a journal'
    assert_file_text_lf "${root}/.previous.2.new/data" keep 'stale directory changed' 'missing stale directory'
    assert_link_target "${root}/current" 2.8.0 'valid recovery changed current'
    assert_link_target "${root}/previous" 2.7.0 'valid recovery changed previous'
    root="${TEST_ROOT}/journal-occupied"
    mkdir -- "${root}"
    printf 'old=-\nprevious=-\nnew=2.9.5\n' >"${root}/.activation-journal"
    printf 'keep\n' >"${root}/previous"
    status=0
    bash -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
        bash "${source_copy}" "${root}" || status=$?
    assert_equals 1 "${status}" 'journal recovery accepted an occupied previous path'
    [[ -f ${root}/previous && ! -L ${root}/previous ]] || fail 'journal removed an ordinary file'
    assert_file_text_lf "${root}/previous" keep 'journal modified previous' 'cannot inspect previous'
    assert_file_text_lf "${root}/.activation-journal" $'old=-\nprevious=-\nnew=2.9.5' \
        'occupied previous changed the journal' 'cannot inspect the blocked journal'
    rm -- "${root}/previous"
    ln -s 2.7.0 "${root}/previous"
    bash -c 'source "$1" || exit 89; recover_activation_transaction "$2"' \
        bash "${source_copy}" "${root}"
    [[ ! -e ${root}/previous && ! -L ${root}/previous ]] || fail 'dangling previous link retained'
    assert_activation_journal_cleared "${root}" 'unblocked replay retained its journal'
    for component in yt-dlp deno; do
        for previous_state in valid absent; do
            phases=(before-current after-current)
            if [[ ${previous_state} == valid ]]; then
                phases+=(before-previous after-previous)
            fi
            for phase in "${phases[@]}"; do
                data_home="${TEST_ROOT}/journal-missing-${component}-${previous_state}-${phase}"
                make_recovery_fixture "${data_home}"
                root="${data_home}/yt-dlp-aria2-downloader/runtime/${component}"
                if [[ ${component} == yt-dlp ]]; then
                    previous=2026.03.17
                    new_version=2026.07.04
                    mv -- "${root}/2026.06.09" "${root}/2026.06.09.saved"
                    make_ytdlp "${root}/${new_version}/${YTDLP_ASSET}" "${new_version}"
                else
                    previous=2.7.0
                    new_version=2.9.5
                    mv -- "${root}/2.8.0" "${root}/2.8.0.saved"
                    make_deno "${root}/${new_version}/deno" "${new_version}"
                fi
                if [[ ${previous_state} == absent ]]; then
                    rm -- "${root}/previous"
                fi
                status=0
                bash -s -- "${source_copy}" "${root}" "${new_version}" "${phase}" <<'SH_ACTIVATION_SIGNAL' || status=$?
source "$1"
root=$2
version=$3
phase=$4
trap cleanup_runtime_manager EXIT
trap 'request_runtime_shutdown 143' TERM
mv() {
    local destination=${*: -1}
    local leaf=${destination##*/}
    if [[ ${phase} == "before-${leaf}" ]]; then
        kill -TERM -- "${BASHPID}"
    fi
    command mv "$@" || return $?
    if [[ ${phase} == "after-${leaf}" ]]; then
        kill -TERM -- "${BASHPID}"
    fi
}
activate_version "${root}" "${version}" || exit 1
exit 99
SH_ACTIVATION_SIGNAL
                assert_equals 143 "${status}" "${component} activation interrupted ${phase}"
                [[ -f ${root}/.activation-journal && ! -L ${root}/.activation-journal ]] \
                    || fail 'interrupted activation did not retain its journal'
                # Replay the existing three-field journal without probing or
                # network access, then exercise the public recovery entrypoint.
                bash -c 'source "$1"; recover_activation_transaction "$2"' \
                    bash "${source_copy}" "${root}"
                assert_activation_journal_cleared "${root}" 'direct activation replay retained its journal'
                if [[ ${previous_state} == valid ]]; then
                    assert_link_target "${root}/previous" "${previous}" 'journal lost the usable previous target'
                    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                        "${RUNTIME_MANAGER}" ensure >/dev/null
                else
                    [[ ! -e ${root}/previous && ! -L ${root}/previous ]] \
                        || fail 'journal published a missing previous target'
                    "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                        "${RUNTIME_MANAGER}" ensure >/dev/null
                fi
                MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
                    "${RUNTIME_MANAGER}" prepare require >/dev/null
                assert_activation_journal_cleared "${root}" 'activation recovery retained its completed journal'
            done
        done
    done
}

check_installed_activation_failure() {
    local scenario data_home root action target status
    local log="${TEST_ROOT}/installed-activation.err"
    local requests="${TEST_ROOT}/installed-activation.urls"

    # Refuse journal removal after the real link swap. An installed version
    # that passed validation must never be downloaded again to repair a link.
    for scenario in update yt-dlp deno; do
        data_home="${TEST_ROOT}/installed-activation-${scenario}"
        make_recovery_fixture "${data_home}"
        root="${data_home}/yt-dlp-aria2-downloader/runtime"
        action=ensure
        case ${scenario} in
            update)
                action=update
                make_ytdlp "${root}/yt-dlp/2026.07.04/${YTDLP_ASSET}" 2026.07.04
                make_deno "${root}/deno/2.9.5/deno" 2.9.5
                ;;
            yt-dlp)
                chmod 0600 -- "${root}/yt-dlp/2026.06.09/${YTDLP_ASSET}"
                target=2026.03.17
                ;;
            deno)
                chmod 0600 -- "${root}/deno/2.8.0/deno"
                target=2.7.0
                ;;
            *) fail "unknown installed activation scenario: ${scenario}" ;;
        esac
        : >"${requests}"
        status=0
        "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" MOCK_URL_LOG="${requests}" \
            bash -s -- "${RUNTIME_MANAGER}" "${action}" >/dev/null 2>"${log}" <<'SH_INSTALLED_ACTIVATION' || status=$?
rm() {
    [[ ${3:-} != */.activation-journal ]] || return 73
    command rm "$@"
}
source "$1" "$2"
SH_INSTALLED_ACTIVATION
        if [[ ${scenario} == update ]]; then
            assert_equals 0 "${status}" 'optional update after a failed activation'
            assert_link_target "${root}/yt-dlp/current" 2026.07.04 'installed yt-dlp activation'
            assert_link_target "${root}/deno/current" 2.9.5 'installed Deno activation'
            [[ -f ${root}/yt-dlp/.activation-journal && -f ${root}/deno/.activation-journal ]] \
                || fail 'interrupted update lost an activation journal'
            cmp -s -- "${requests}" <(
                printf '%s\n' \
                    'https://github.com/yt-dlp/yt-dlp/releases/latest' \
                    'https://github.com/denoland/deno/releases/latest'
            ) || fail 'activation failure fetched assets for a verified local version'
            assert_file_contains "${log}" 'could not complete activation of installed yt-dlp 2026.07.04.' \
                'missing yt-dlp activation diagnostic'
            assert_file_contains "${log}" 'could not complete activation of installed Deno 2.9.5.' \
                'missing Deno activation diagnostic'
            assert_file_contains "${log}" 'yt-dlp update check failed. Rechecking the active runtime.' \
                'yt-dlp activation warning'
            assert_file_contains "${log}" 'Deno update check failed. Rechecking the active runtime.' \
                'Deno activation warning'
        else
            assert_equals 1 "${status}" "${scenario} interrupted automatic rollback"
            assert_link_target "${root}/${scenario}/current" "${target}" "${scenario} rollback target"
            [[ -f ${root}/${scenario}/.activation-journal ]] || fail 'rollback lost its journal'
            [[ ! -s ${requests} ]] || fail "${scenario} activation failure triggered bootstrap"
            assert_file_contains "${log}" "could not complete ${scenario} rollback" 'rollback diagnostic'
            assert_file_contains "${log}" "Run 'runtime-manager.sh versions' before retrying." \
                'failed automatic activation must advise checking the active versions'
        fi
        MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" XDG_DATA_HOME="${data_home}" \
            "${RUNTIME_MANAGER}" ensure >/dev/null
        assert_activation_journal_cleared "${root}/yt-dlp" 'yt-dlp retry retained its journal'
        assert_activation_journal_cleared "${root}/deno" 'Deno retry retained its journal'
    done
}

check_activation_recovery_downloads() {
    local component scenario data root asset old new pin files status inode
    local bin="${TEST_ROOT}/activation-recovery-bin"
    mkdir -- "${bin}"
    # After the first failed journal publication, refuse one version probe
    # per path. The files themselves stay unchanged and remain executable.
    cat >"${bin}/python3" <<'PYTHON_ACTIVATION_PROBE'
#!/usr/bin/env bash
set -euo pipefail
if [[ -f ${MOCK_CASE}/blocked && ${!#} == --version ]]; then
    for argument in "$@"; do
        if [[ ${argument} == "${MOCK_ACTIVE}" ]]; then
            marker="${MOCK_CASE}/old"
        elif [[ ${argument} == "${MOCK_CANDIDATE}" && ${MOCK_SCENARIO} != retry ]]; then
            marker="${MOCK_CASE}/new"
        else
            continue
        fi
        if [[ ! -e ${marker} ]]; then
            : >"${marker}"
            exit 124
        fi
    done
fi
exec /usr/bin/python3 "$@"
PYTHON_ACTIVATION_PROBE
    chmod 0755 -- "${bin}/python3"

    for component in yt-dlp deno; do
        if [[ ${component} == yt-dlp ]]; then
            asset=${YTDLP_ASSET} old=2026.06.09 new=2026.07.04
            pin=MOCK_DENO_LATEST_VERSION=2.8.0
        else
            asset=deno old=2.8.0 new=2.9.5
            pin=MOCK_YTDLP_STABLE_VERSION=2026.06.09
        fi
        for scenario in installed fresh retry; do
            data="${TEST_ROOT}/activation-recovery-${component}-${scenario}"
            make_recovery_fixture "${data}"
            root="${data}/yt-dlp-aria2-downloader/runtime/${component}"
            rm -- "${root}/previous"
            if [[ ${scenario} != fresh ]]; then
                if [[ ${component} == yt-dlp ]]; then
                    make_ytdlp "${root}/${new}/${asset}" "${new}"
                else
                    make_deno "${root}/${new}/${asset}" "${new}"
                fi
            fi
            status=0
            "${runtime_env[@]}" XDG_DATA_HOME="${data}" PATH="${bin}:${MOCK_BIN}:${PATH}" "${pin}" \
                MOCK_CASE="${data}" MOCK_ROOT="${root}" MOCK_SCENARIO="${scenario}" \
                MOCK_ACTIVE="${root}/${old}/${asset}" MOCK_CANDIDATE="${root}/${new}/${asset}" \
                MOCK_URL_LOG="${data}/urls" bash -s -- "${RUNTIME_MANAGER}" \
                >"${data}/receipt" 2>"${data}/log" <<'SH_ACTIVATION_RETRY' || status=$?
mv() {
    if [[ ${!#} == "${MOCK_ROOT}/.activation-journal" && ! -e ${MOCK_CASE}/blocked ]]; then
        stat -c '%d:%i' -- "${MOCK_CANDIDATE}" >"${MOCK_CASE}/inode" || exit 70
        sha256sum -- "${MOCK_CANDIDATE}" >"${MOCK_CASE}/hash" || exit 70
        : >"${MOCK_CASE}/blocked"
        return 73
    fi
    command mv "$@"
}
source "$1" prepare update
SH_ACTIVATION_RETRY
            [[ -f ${data}/blocked && -f ${data}/old ]] || fail "${component} missed activation or active probe failure"
            files=$(grep -c '/releases/download/' "${data}/urls") \
                || (($? == 1)) || test_error 'Cannot count activation downloads.'
            if [[ ${scenario} == fresh ]]; then
                if [[ ${component} == yt-dlp ]]; then
                    assert_equals 3 "${files}" 'one yt-dlp download set'
                else
                    assert_equals 2 "${files}" 'one Deno download set'
                fi
            else
                assert_equals 0 "${files}" "${component} repeated download after failed activation"
            fi
            inode=$(stat -c '%d:%i' -- "${root}/${new}/${asset}")
            assert_equals "$(<"${data}/inode")" "${inode}" 'candidate inode'
            sha256sum --check --status "${data}/hash" || fail 'activation retry changed candidate bytes'
            assert_activation_journal_cleared "${root}" 'journal after retry'
            if [[ ${scenario} == retry ]]; then
                assert_equals 0 "${status}" 'local activation retry'
                assert_link_target "${root}/current" "${new}" 'retry target'
                assert_file_contains "${data}/receipt" "${component}-version=${new}" 'retry receipt'
            else
                [[ -f ${data}/new && ! -s ${data}/receipt ]] || fail "${component} missing refusal or unexpected receipt"
                assert_equals 1 "${status}" 'activation retry with failed admission'
                assert_link_target "${root}/current" "${old}" 'failed retry target'
            fi
        done
    done
}

check_update_comparison_failure() {
    local comparison=$1 offered_ytdlp=$2 offered_deno=$3
    local split_field=''
    local split_log="${TEST_ROOT}/version-split.log"
    local split_error="${TEST_ROOT}/version-split.err"

    # Neither a failed candidate read nor a failed current read proves
    # that it is safe to replace the active version.
    for split_field in candidate_components current_components; do
        : >"${split_log}"
        : >"${URL_LOG}"
        "${runtime_env[@]}" \
            MOCK_YTDLP_STABLE_VERSION="${offered_ytdlp}" MOCK_DENO_LATEST_VERSION="${offered_deno}" \
            bash -s -- "${RUNTIME_MANAGER}" "${split_field}" "${split_log}" "${comparison}" \
            >/dev/null 2>"${split_error}" <<'SH_VERSION_READ'
fault_field=$2
fault_log=$3
comparison=$4
read() {
    if [[ ${FUNCNAME[1]:-} == version_is_older &&
        $# == 3 && $1 == -r && $2 == -a && $3 == "${fault_field}" && $IFS == . ]]; then
        # Return a failure with valid data so a length check cannot mask it.
        builtin read "$@" || exit 98
        local caller=${FUNCNAME[2]}
        if [[ ${comparison} == rejected ]]; then
            [[ ${caller} == release_was_rejected ]] || exit 97
            caller=${FUNCNAME[3]}
        fi
        printf '%s\n' "${caller}" >>"${fault_log}" || exit 99
        return 1
    fi
    builtin read "$@"
}
source "$1" update
SH_VERSION_READ
        cmp -s -- "${split_log}" <(printf '%s\n' update_ytdlp update_deno) \
            || fail "version read fault was not reached for both updates: ${comparison} ${split_field}"
        assert_file_contains "${split_error}" 'yt-dlp update check failed' 'yt-dlp comparison failed'
        assert_file_contains "${split_error}" 'Deno update check failed' 'Deno comparison failed'
        cmp -s -- "${URL_LOG}" <(
            printf '%s\n' \
                'https://github.com/yt-dlp/yt-dlp/releases/latest' \
                'https://github.com/denoland/deno/releases/latest'
        ) || fail 'comparison failure must permit only the two latest-version lookups'
        assert_link_target "${ytdlp_root}/current" 2026.07.04 'unverified yt-dlp comparison'
        assert_link_target "${deno_root}/current" 2.9.5 'unverified Deno comparison'
    done
}

test_runtime_updates() {
    local deno_inode_after=''
    local deno_inode_before=''
    local stable_inode_after=''
    local stable_inode_before=''
    local downgrade_error=''
    local status=0
    local split_error="${TEST_ROOT}/version-split.err"

    check_installed_activation_failure
    check_activation_recovery_downloads
    # Scenario group: exact-tag stable update, Deno update, nightly opt-in, then stable.
    : >"${URL_LOG}"
    rm -f -- "${FD_LEAK_MARKER}"
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.07.04 'stable update failed'
    assert_link_target "${deno_root}/current" 2.9.5 'Deno update failed'
    stable_inode_before=$(stat -c '%d:%i' -- \
        "${ytdlp_root}/2026.07.04/${YTDLP_ASSET}")
    deno_inode_before=$(stat -c '%d:%i' -- "${deno_root}/2.9.5/deno")
    grep -Fq '/releases/download/2026.07.04/' "${URL_LOG}" || fail 'yt-dlp exact tag URL missing'
    grep -Fq '/releases/download/v2.9.5/' "${URL_LOG}" || fail 'Deno exact tag URL missing'
    assert_file_not_contains "${URL_LOG}" '/releases/latest/download/' \
        'exact release asset URL log'
    [[ ! -e ${FD_LEAK_MARKER} ]] || fail 'runtime update lock leaked into a child process'

    downgrade_error=$(
        "${runtime_env[@]}" \
            MOCK_YTDLP_STABLE_VERSION=2026.06.09 \
            MOCK_DENO_LATEST_VERSION=2.8.0 \
            "${RUNTIME_MANAGER}" update 2>&1
    ) || fail 'same-channel downgrade refusal failed'
    assert_link_target "${ytdlp_root}/current" 2026.07.04 \
        'same-channel yt-dlp downgrade was activated'
    assert_link_target "${deno_root}/current" 2.9.5 \
        'Deno downgrade was activated'
    grep -Fq 'refusing to downgrade the active stable yt-dlp runtime' \
        <<<"${downgrade_error}" || fail 'yt-dlp downgrade refusal diagnostic is missing'
    grep -Fq 'refusing to downgrade the active Deno runtime' \
        <<<"${downgrade_error}" || fail 'Deno downgrade refusal diagnostic is missing'

    check_update_comparison_failure active 2026.06.09 2.8.0

    # A failed threshold check must stop even an otherwise eligible upgrade.
    ln -s -- 2026.07.05 "${ytdlp_root}/rejected"
    ln -s -- 2.9.6 "${deno_root}/rejected"
    check_update_comparison_failure rejected 2026.07.05 2.9.6
    assert_link_target "${ytdlp_root}/rejected" 2026.07.05 'yt-dlp threshold after failed comparison'
    assert_link_target "${deno_root}/rejected" 2.9.6 'Deno threshold after failed comparison'
    rm -- "${ytdlp_root}/rejected" "${deno_root}/rejected"

    # A stable rollback blocks intermediate stable offers, not a channel change.
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null
    : >"${URL_LOG}"
    "${runtime_env[@]}" MOCK_YTDLP_STABLE_VERSION=2026.07.01 \
        "${RUNTIME_MANAGER}" update >/dev/null 2>"${split_error}"
    assert_link_target "${ytdlp_root}/current" 2026.06.09 'intermediate stable release undid rollback'
    assert_link_target "${ytdlp_root}/rejected" 2026.07.04 'stable rollback record changed'
    assert_file_contains "${split_error}" 'keeping yt-dlp 2026.06.09' 'stable rollback threshold'
    assert_file_not_contains "${URL_LOG}" '/download/' 'intermediate stable asset requested'

    YTDLP_ARIA2_YTDLP_CHANNEL=nightly "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.08.20.123456 'stable -> nightly failed'
    # Replace the stable record by leaving the nightly build. Stable is eligible.
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.06.09 'nightly rollback target'
    assert_link_target "${ytdlp_root}/rejected" 2026.08.20.123456 'nightly rollback record'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.07.04 'nightly -> stable failed'
    assert_link_target "${ytdlp_root}/previous" 2026.06.09 'intermediate activation lost previous'
    YTDLP_ARIA2_YTDLP_CHANNEL=nightly "${runtime_env[@]}" "${RUNTIME_MANAGER}" update \
        >/dev/null 2>"${split_error}"
    assert_link_target "${ytdlp_root}/current" 2026.07.04 'nightly update undid rollback'
    assert_file_contains "${split_error}" 'keeping yt-dlp 2026.07.04' 'nightly rollback record ignored'
    assert_file_not_contains "${split_error}" 'Run rollback' 'incorrect automatic return advice'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.06.09 'rollback did not follow previous'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null

    YTDLP_ARIA2_YTDLP_CHANNEL=nightly "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.08.20.123456 'stable -> nightly failed'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null
    assert_link_target "${ytdlp_root}/current" 2026.07.04 'nightly -> stable failed'
    assert_link_target "${ytdlp_root}/previous" 2026.08.20.123456 'nightly rollback target missing'
    stable_inode_after=$(stat -c '%d:%i' -- \
        "${ytdlp_root}/2026.07.04/${YTDLP_ASSET}") \
        || fail 'unable to inspect reactivated yt-dlp identity'
    assert_equals "${stable_inode_before}" "${stable_inode_after}" \
        'reactivating stable yt-dlp replaced immutable runtime bytes'

    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback deno >/dev/null
    assert_link_target "${deno_root}/current" 2.8.0 \
        'Deno rollback did not select the prior runtime'
    # An explicit rollback protects the selected version until a newer offer.
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null 2>"${split_error}"
    assert_link_target "${deno_root}/current" 2.8.0 'Deno update undid an explicit rollback'
    assert_file_contains "${split_error}" \
        'keeping deno 2.8.0. Release 2.9.5 is not newer than the rollback threshold 2.9.5.' \
        'retained Deno rollback diagnostic'
    : >"${URL_LOG}"
    "${runtime_env[@]}" MOCK_DENO_LATEST_VERSION=2.9.0 \
        "${RUNTIME_MANAGER}" update >/dev/null 2>"${split_error}"
    assert_link_target "${deno_root}/current" 2.8.0 'intermediate Deno version undid rollback'
    assert_file_contains "${split_error}" 'keeping deno 2.8.0. Release 2.9.0 is not newer than the rollback threshold 2.9.5.' \
        'intermediate Deno version diagnostic'
    "${runtime_env[@]}" MOCK_DENO_LATEST_VERSION=02.009.005 \
        "${RUNTIME_MANAGER}" update >/dev/null 2>"${split_error}"
    assert_file_contains "${split_error}" 'keeping deno 2.8.0' 'numeric equality ignored rollback'
    assert_file_not_contains "${URL_LOG}" '/download/' 'blocked Deno asset requested'
    # An unreadable record is not permission to install that release.
    rm -f -- "${deno_root}/rejected"
    mkdir -- "${deno_root}/rejected"
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null 2>"${split_error}"
    assert_link_target "${deno_root}/current" 2.8.0 'Deno update ignored a damaged rollback record'
    assert_file_contains "${split_error}" 'Deno update check failed' 'damaged rollback record'
    status=0
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback deno >/dev/null 2>"${split_error}" || status=$?
    assert_equals 1 "${status}" 'unrecorded rollback status'
    assert_link_target "${deno_root}/current" 2.9.5 'unrecorded rollback was not activated'
    assert_file_contains "${split_error}" 'could not confirm the rollback record' \
        'unrecorded rollback diagnostic'
    rmdir -- "${deno_root}/rejected"
    # Another rollback returns to the newer release and records the older one.
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback deno >/dev/null
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback deno >/dev/null
    assert_link_target "${deno_root}/rejected" 2.8.0 'second rollback kept the first record'
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null
    assert_link_target "${deno_root}/current" 2.9.5 'second rollback did not restore updates'
    # Recovery can leave the recorded version active again.
    ln -sfn -- 2.9.5 "${deno_root}/rejected"
    "${runtime_env[@]}" MOCK_DENO_LATEST_VERSION=2.9.0 \
        "${RUNTIME_MANAGER}" update >/dev/null 2>"${split_error}"
    assert_file_contains "${split_error}" \
        'keeping deno 2.9.5. Release 2.9.0 is not newer than the rollback threshold 2.9.5.' \
        'recovered Deno version diagnostic'
    # An offer newer than the rejected version is eligible.
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback deno >/dev/null
    ln -sfn -- 2.9.4 "${deno_root}/rejected"
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null
    assert_link_target "${deno_root}/current" 2.9.5 \
        'Deno update did not reactivate the current release'
    deno_inode_after=$(stat -c '%d:%i' -- "${deno_root}/2.9.5/deno") \
        || fail 'unable to inspect reactivated Deno identity'
    assert_equals "${deno_inode_before}" "${deno_inode_after}" \
        'reactivating Deno replaced immutable runtime bytes'
    check_rollback_publication_status
}

check_rollback_publication_status() {
    local leaf=''
    local status=0
    local log="${TEST_ROOT}/rollback-publication.err"

    # Return failure after the real rename. The next rollback replays the
    # interrupted activation before it tries to record its own exclusion.
    for leaf in current rejected; do
        status=0
        "${runtime_env[@]}" bash -s -- "${RUNTIME_MANAGER}" "${deno_root}/${leaf}" \
            >/dev/null 2>"${log}" <<'SH_ROLLBACK_RENAME' || status=$?
fault_path=$2
mv() {
    command mv "$@" || return $?
    if [[ ${!#} == "${fault_path}" ]]; then
        return 73
    fi
    return 0
}
source "$1" rollback deno
SH_ROLLBACK_RENAME
        assert_equals 1 "${status}" "late ${leaf} publication failure"
        if [[ ${leaf} == current ]]; then
            assert_link_target "${deno_root}/current" 2.8.0 'late current failure lost activation'
            assert_link_target "${deno_root}/rejected" 2.9.4 'failed activation changed the record'
            [[ -f ${deno_root}/.activation-journal ]] || fail 'activation journal missing'
            assert_file_contains "${log}" "Run 'runtime-manager.sh versions' before retrying." \
                'late activation failure diagnostic'
        else
            assert_link_target "${deno_root}/current" 2.9.5 'late record failure lost activation'
            assert_link_target "${deno_root}/rejected" 2.8.0 'late record failure lost exclusion'
            assert_activation_journal_cleared "${deno_root}" 'rollback retained the activation journal'
            assert_file_contains "${log}" 'could not confirm the rollback record for 2.8.0' \
                'late record failure diagnostic'
        fi
    done
}

check_bootstrap_cleanup_status() {
    local probe_bin="${TEST_ROOT}/cleanup-bin"
    local scenario data_home root status signature_failure probe_path candidate
    mkdir -m 0700 -- "${probe_bin}" "${probe_bin}/staged"
    # Report an error after real removal. The fixture leaves no temporary
    # home behind even when checking the first cleanup failure.
    cat >"${probe_bin}/rm" <<'EOF_BOOTSTRAP_REMOVAL'
#!/usr/bin/env bash
set -euo pipefail
/usr/bin/rm "$@"
case ${!#} in
    /tmp/.yt-dlp-gpg.*) slot=gpg ;;
    "${XDG_DATA_HOME}"/yt-dlp-aria2-downloader/runtime/.yt-dlp-bootstrap.*) slot=work ;;
    "${XDG_DATA_HOME}"/yt-dlp-aria2-downloader/runtime/.deno-bootstrap.*) slot=deno ;;
    *) exit 0 ;;
esac
printf '%s\n' "${slot}" >>"${MOCK_REMOVAL_LOG:?}"
if [[ ${MOCK_REMOVAL_FAILURE:?} == "${slot}" ]]; then
    printf 'reported failure\n' >>"${MOCK_REMOVAL_LOG}"
    exit 1
fi
EOF_BOOTSTRAP_REMOVAL
    # Forward the real absence marker, then fail before activation. A
    # caller checking only the marker would accept this incomplete probe.
    cat >"${probe_bin}/staged/python3" <<'EOF_RUNTIME_STAGE_PROBE'
#!/usr/bin/env bash
set -euo pipefail
if [[ $# == 5 && $1 == -I && $2 == -S && $3 == -B && $4 == - ]]; then
    root="${XDG_DATA_HOME}/yt-dlp-aria2-downloader/runtime"
    case ${MOCK_REMOVAL_FAILURE}:$5 in
        yt-staged:"${root}"/yt-dlp/2026.07.04/."${MOCK_YTDLP_ASSET}".*.new | deno-staged:"${root}"/deno/2.9.5/.deno.*.new)
            marker=$(/usr/bin/python3 "$@")
            [[ ${marker} == absent ]] || exit 79
            printf '%s\n' "${marker}"
            printf 'staged lookup failed\n' >>"${MOCK_REMOVAL_LOG:?}"
            exit 1
            ;;
    esac
fi
exec /usr/bin/python3 "$@"
EOF_RUNTIME_STAGE_PROBE
    chmod 0755 -- "${probe_bin}/rm" "${probe_bin}/staged/python3"
    for scenario in gpg work primary deno yt-staged deno-staged; do
        data_home="${TEST_ROOT}/cleanup-${scenario}"
        root="${data_home}/yt-dlp-aria2-downloader/runtime"
        signature_failure=0
        [[ ${scenario} != primary ]] || signature_failure=1
        status=0
        probe_path="${probe_bin}:${MOCK_BIN}:${PATH}"
        [[ ${scenario} != *-staged ]] || probe_path="${probe_bin}/staged:${probe_path}"
        "${runtime_env[@]}" PATH="${probe_path}" XDG_DATA_HOME="${data_home}" \
            MOCK_REMOVAL_LOG="${data_home}.events" MOCK_REMOVAL_FAILURE="${scenario/primary/gpg}" \
            MOCK_GPG_VERIFY_FAIL="${signature_failure}" YTDLP_ARIA2_YTDLP_CHANNEL=stable \
            "${RUNTIME_MANAGER}" prepare update >"${data_home}.receipt" 2>"${data_home}.err" || status=$?
        if [[ ${scenario} == yt-staged ]]; then
            assert_file_text_lf "${data_home}.events" $'staged lookup failed\ngpg\nwork' \
                'yt-dlp staged probe missed' 'cannot read cleanup events'
        elif [[ ${scenario} == deno-staged ]]; then
            assert_file_text_lf "${data_home}.events" $'gpg\nwork\nstaged lookup failed\ndeno' \
                'Deno staged probe missed' 'cannot read cleanup events'
        elif [[ ${scenario} == deno ]]; then
            assert_file_text_lf "${data_home}.events" $'gpg\nwork\ndeno\nreported failure' \
                'Deno cleanup injection missed' 'cannot read cleanup events'
        elif [[ ${scenario} == work ]]; then
            assert_file_text_lf "${data_home}.events" $'gpg\nwork\nreported failure' \
                'work cleanup injection missed' 'cannot read cleanup events'
        else
            assert_file_text_lf "${data_home}.events" $'gpg\nreported failure\nwork' \
                'first cleanup failure skipped work removal' 'cannot read cleanup events'
        fi
        assert_equals 1 "${status}" "${scenario} bootstrap failure"
        [[ -f ${data_home}.receipt && ! -s ${data_home}.receipt ]] || fail 'failed bootstrap emitted a receipt'
        if [[ ${scenario} == *-staged ]]; then
            assert_file_contains "${data_home}.err" 'unable to confirm removal of a runtime temporary path.' \
                'staged cleanup failure was not reported'
            if [[ ${scenario} == deno-staged ]]; then
                assert_link_target "${root}/yt-dlp/current" 2026.07.04 'Deno probe disturbed yt-dlp'
                root+=/deno
                candidate="${root}/2.9.5/deno"
            else
                root+=/yt-dlp
                candidate="${root}/2026.07.04/${YTDLP_ASSET}"
            fi
            [[ -f ${candidate} && ! -L ${candidate} && -x ${candidate} ]] || fail 'missing renamed candidate'
            [[ ! -L ${root}/current && ! -e ${root}/current ]] || fail 'failed probe allowed activation'
        elif [[ ${scenario} == primary ]]; then
            assert_file_contains "${data_home}.err" 'SHA-256 manifest signature verification failed.' \
                'cleanup masked the initial failure'
            [[ ! -L ${root}/yt-dlp/current ]] || fail 'rejected bootstrap changed the active link'
        elif [[ ${scenario} == deno ]]; then
            assert_link_target "${root}/yt-dlp/current" 2026.07.04 'Deno cleanup disturbed yt-dlp'
            assert_link_target "${root}/deno/current" 2.9.5 'cleanup undid a verified Deno installation'
            assert_file_contains "${data_home}.err" 'Deno installation completed but temporary cleanup failed.' \
                'missing Deno cleanup diagnostic'
            assert_file_not_contains "${data_home}.err" 'the active Deno runtime is invalid and rollback failed.' \
                'cleanup failure misreported the newly installed Deno as invalid'
        else
            assert_file_contains "${data_home}.err" 'yt-dlp installation completed but temporary cleanup failed.' \
                'missing cleanup diagnostic'
            assert_link_target "${root}/yt-dlp/current" 2026.07.04 'cleanup undid a verified installation'
            assert_file_not_contains "${data_home}.err" 'the active yt-dlp runtime is invalid and rollback failed.' \
                'cleanup failure misreported the newly installed yt-dlp as invalid'
        fi
    done
}

check_runtime_checksum_selection() {
    local probe_bin="${TEST_ROOT}/checksum-bin"
    local scenario data_home root expected status receipt diagnostic
    local -a prepare=()
    mkdir -m 0700 -- "${probe_bin}"
    cat >"${probe_bin}/grep" <<'EOF_CHECKSUM_READER'
#!/usr/bin/env bash
set -euo pipefail
if [[ ${MOCK_SUMS_CASE:-} == read-error ]]; then
    case ${!#} in
        */SHA2-256SUMS) component=yt-dlp ;;
        *.sha256sum) component=deno ;;
        *) exec /usr/bin/grep "$@" ;;
    esac
    /usr/bin/grep "$@" || exit $?
    printf '%s\n' "${component}" >>"${MOCK_SUMS_LOG:?}"
    exit 2
fi
exec /usr/bin/grep "$@"
EOF_CHECKSUM_READER
    chmod 0755 -- "${probe_bin}/grep"
    # A failed check is different from a check that never ran. Preserve
    # the real verifier's stdout and status, recording only its exit code.
    cat >"${probe_bin}/sha256sum" <<'EOF_CHECKSUM_STATUS'
#!/usr/bin/env bash
set -euo pipefail
if [[ -n ${MOCK_YT_CHECK_LOG:-} && $# == 2 && $1 == --check && $2 == CHECKSUM && -f ${MOCK_YTDLP_ASSET:?} ]]; then
    status=0
    /usr/bin/sha256sum "$@" || status=$?
    printf '%s\n' "${status}" >>"${MOCK_YT_CHECK_LOG}"
    exit "${status}"
fi
exec /usr/bin/sha256sum "$@"
EOF_CHECKSUM_STATUS
    chmod 0755 -- "${probe_bin}/sha256sum"
    for scenario in full closed wrong-yt; do
        data_home="${TEST_ROOT}/checksum-${scenario}"
        root="${data_home}/yt-dlp-aria2-downloader/runtime/yt-dlp"
        prepare=("${runtime_env[@]}" PATH="${probe_bin}:${MOCK_BIN}:${PATH}" XDG_DATA_HOME="${data_home}"
            MOCK_SUMS_CASE="${scenario}" MOCK_YT_CHECK_LOG="${data_home}.check"
            YTDLP_ARIA2_YTDLP_CHANNEL=stable "${RUNTIME_MANAGER}" prepare update)
        status=0
        if [[ ${scenario} == closed ]]; then
            "${prepare[@]}" >"${data_home}.out" 2>&- || status=$?
        else
            "${prepare[@]}" >"${data_home}.out" 2>/dev/full || status=$?
        fi
        expected=0
        [[ ${scenario} != wrong-yt ]] || expected=1
        assert_file_text_lf "${data_home}.check" "${expected}" \
            "${scenario} unexpected verifier status" 'unable to confirm the yt-dlp checksum check'
        assert_equals "${expected}" "${status}" "${scenario} bootstrap result"
        if [[ ${scenario} == wrong-yt ]]; then
            [[ -f ${data_home}.out && ! -s ${data_home}.out &&
                ! -e ${root}/current && ! -L ${root}/current &&
                ! -e ${root}/2026.07.04 && ! -L ${root}/2026.07.04 ]] \
                || fail 'wrong yt-dlp checksum produced an installation or receipt'
        else
            assert_link_target "${root}/current" 2026.07.04 "${scenario} yt-dlp activation"
            printf -v receipt 'runtime-contract=1\nyt-dlp-path=%s\nyt-dlp-version=2026.07.04\ndeno-path=%s\ndeno-version=2.9.5' \
                "${root}/2026.07.04/${YTDLP_ASSET}" "${root%/*}/deno/2.9.5/deno"
            assert_file_text_lf "${data_home}.out" "${receipt}" "${scenario} invalid receipt" 'cannot read receipt'
        fi
    done
    for scenario in read-error duplicate near-name; do
        diagnostic='cannot select a unique checksum entry.'
        if [[ ${scenario} == read-error ]]; then
            diagnostic='checksum manifest search failed with status 2.'
        fi
        data_home="${TEST_ROOT}/sums-${scenario}"
        make_recovery_fixture "${data_home}"
        root="${data_home}/yt-dlp-aria2-downloader/runtime"
        expected=$'yt-dlp\ndeno'
        if [[ ${scenario} == near-name ]]; then
            expected=deno
        fi
        "${runtime_env[@]}" PATH="${probe_bin}:${MOCK_BIN}:${PATH}" XDG_DATA_HOME="${data_home}" \
            MOCK_SUMS_CASE="${scenario}" MOCK_SUMS_LOG="${data_home}/injected" \
            YTDLP_ARIA2_YTDLP_CHANNEL=stable "${RUNTIME_MANAGER}" update >"${data_home}/out" 2>"${data_home}/err"
        assert_file_text_lf "${data_home}/injected" "${expected}" \
            "${scenario} did not reach the expected manifests" 'cannot check manifest injection'
        assert_link_target "${root}/deno/current" 2.8.0 "${scenario} changed active Deno"
        assert_link_target "${root}/deno/previous" 2.7.0 "${scenario} changed previous Deno"
        assert_file_contains "${data_home}/err" "Deno bootstrap failed: ${diagnostic}" \
            "${scenario} missed the Deno manifest rejection"
        if [[ ${scenario} == near-name ]]; then
            assert_link_target "${root}/yt-dlp/current" 2026.07.04 'unrelated valid manifest was rejected'
        else
            assert_link_target "${root}/yt-dlp/current" 2026.06.09 "${scenario} changed active yt-dlp"
            assert_link_target "${root}/yt-dlp/previous" 2026.03.17 "${scenario} changed previous yt-dlp"
            assert_file_contains "${data_home}/err" "yt-dlp bootstrap failed: ${diagnostic}" \
                "${scenario} missed the yt-dlp manifest rejection"
        fi
    done
}

check_runtime_version_collection() {
    local work="${TEST_ROOT}/version-collection" root='' release=''
    root="${work}/data/yt-dlp-aria2-downloader/runtime"
    for release in 1 2 3 4 5 6; do
        make_ytdlp "${root}/yt-dlp/2026.07.0${release}/${YTDLP_ASSET}" "2026.07.0${release}"
        make_deno "${root}/deno/2.9.${release}/deno" "2.9.${release}"
    done
    "${runtime_env[@]}" XDG_DATA_HOME="${work}/data" MOCK_NETWORK_FORBIDDEN=1 \
        MOCK_NETWORK_MARKER="${work}/network" python3 -I -B - "${RUNTIME_MANAGER}" "${work}" "${YTDLP_ASSET}" <<'PY_RUNTIME_COLLECTION'
import errno
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

manager, work = map(Path, sys.argv[1:3])
root = work / "data/yt-dlp-aria2-downloader/runtime"
components = ((root / "yt-dlp", "2026.07.0", sys.argv[3]), (root / "deno", "2.9.", "deno"))
marker = "user.yt-dlp-aria2-downloader.runtime-v1"
old_boot = "00000000-0000-4000-8000-000000000001"
next_boot = "00000000-0000-4000-8000-000000000002"
unavailable = {errno.ENOTSUP, errno.EPERM, errno.EACCES, errno.EROFS}

# Decide which outcome to demand independently of the manager's result.
# Container images can have an empty machine ID or non-local storage.
filesystem = subprocess.check_output(["stat", "-f", "-c", "%t", "--", work],
                                     env=dict(os.environ, LC_ALL="C")).strip()
try:
    machine = Path("/etc/machine-id").read_text(encoding="ascii").strip()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
except (OSError, UnicodeError):
    machine = boot = ""
supported = (filesystem in {b"ef53", b"58465342", b"9123683e", b"1021994"}
             and re.fullmatch(r"[0-9a-f]{32}", machine) is not None and machine != "0" * 32
             and re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", boot) is not None
             and boot.replace("-", "") != "0" * 32)
assert boot not in (old_boot, next_boot)
if supported:
    try:
        os.setxattr(work, marker, b"x" * 166)
        assert os.getxattr(work, marker) == b"x" * 166
        os.removexattr(work, marker)
    except OSError as exc:
        if exc.errno not in unavailable:
            raise
        supported = False
if not supported:
    print("Runtime collection: checking preservation only (local receipt prerequisites unavailable).")

# Simulate boot changes and inject descriptor read faults only in private
# copies. Validation, locking and receipts come from the manager.
source = manager.read_bytes()
probe = b'boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()'
assert source.count(probe) == 1
(work / "keys").mkdir(mode=0o700)
shutil.copyfile(manager.parent.parent / "packaging/keys/yt-dlp-public.key", work / "keys/yt-dlp-public.key")
shutil.copyfile(manager.with_name("private-process-supervisor.py"), work / "private-process-supervisor.py")


def simulated_manager(epoch):
    if not supported:
        return manager
    script = work / manager.name
    script.write_bytes(source.replace(probe, f'boot = "{epoch}"'.encode("ascii")))
    script.chmod(0o700)
    return script


def ensure(script):
    result = subprocess.run([script, "ensure"], stderr=subprocess.PIPE, timeout=30)
    if result.stderr:
        sys.stderr.buffer.write(result.stderr)
    result.check_returncode()
    assert b"runtime retention could not be completed safely" not in result.stderr, "collection aborted"
    assert not (work / "network").exists(), "version collection requested a download"


def check_unmarked(directory):
    try:
        assert marker not in os.listxattr(directory, follow_symlinks=False), directory
    except OSError as exc:
        if supported or exc.errno not in unavailable:
            raise


def check_mark(directory, expected_boot):
    if not supported:
        return check_unmarked(directory)
    receipt = os.getxattr(directory, marker, follow_symlinks=False).decode("ascii")
    assert re.fullmatch(expected_boot + r"(:[0-9a-f]{64}){2}", receipt), directory
    return receipt


earlier = simulated_manager(old_boot)
# Activate 6 first so that a second obsolete version has a valid receipt.
for release in (6, 2, 3, 4, 5):
    for directory, prefix, _asset in components:
        for link, number in (("current", release), ("previous", release - 1)):
            path = directory / link
            path.unlink(missing_ok=True)
            path.symlink_to(prefix + str(number))
    ensure(earlier)
    for directory, prefix, _asset in components:
        check_mark(directory / (prefix + str(release)), old_boot)

# Version 1 was never active. Version 2 is eligible only across boots.
# Version 3 has a valid old mark but no longer matches the original contents.
with (root / "yt-dlp/2026.07.03" / sys.argv[3]).open("ab") as stream:
    stream.write(b"\n# locally modified\n")
(root / "deno/2.9.3/extra").write_bytes(b"retain")


def inventory():
    entries = {}
    for directory, prefix, _asset in components:
        for link, number in (("current", 5), ("previous", 4)):
            assert os.readlink(directory / link) == prefix + str(number)
        # A failed lookup must not count as proof that a version is gone.
        pending = list(directory.iterdir())
        while pending:
            entry = pending.pop()
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.extend(entry.iterdir())
            payload = entry.read_bytes() if stat.S_ISREG(info.st_mode) else None
            entries[entry] = (info.st_dev, info.st_ino, info.st_mode, payload)
    return entries


# Repair a validated current executable without switching its link or
# discarding the prior receipt on its directory. The old proof cannot
# authorize collection, but a healthy pair must acquire new receipts.
active = root / "yt-dlp/2026.07.05" / sys.argv[3]
old_receipt = check_mark(active.parent, old_boot)
original = active.stat()
replacement = active.with_suffix(".replacement")
shutil.copy(active, replacement)
replacement.replace(active)
assert not os.path.samestat(original, active.stat())
assert check_mark(active.parent, old_boot) == old_receipt
retained = inventory()
for directory, prefix, asset in components:
    for number in range(1, 7):
        assert directory / (prefix + str(number)) / asset in retained
    check_unmarked(directory / (prefix + "1"))
ensure(manager)
assert inventory() == retained, "repair authorized premature version collection"
for directory, prefix, asset in components:
    check_mark(directory / (prefix + "5"), boot)

if supported:
    ambiguous = "00000000-0000-4000-8000-000000000003"
    assert ambiguous not in (boot, old_boot, next_boot)
    # Change an already opened directory or lose an observed link before
    # the first receipt refresh. A refusal must preserve both receipts.
    receipts = [check_mark(d / (prefix + "5"), boot) for d, prefix, _ in components]
    first = components[0][0]
    for case, directory in (("root", root), ("component", first),
                            ("active", active.parent), ("readlink", None)):
        script = simulated_manager(ambiguous)
        payload = script.read_bytes()
        checkpoint = b"        epochs.add(receipt(active_fd,"
        fault = f"        Path({str(work / case)!r}).touch()\n"
        if directory is not None:
            fault += f"        os.chmod({str(directory)!r}, 0o750)\n"
        else:
            checkpoint = b"    target = os.readlink(name, dir_fd=fd)"
            fault = f"""    if name == "previous":
        Path({str(work / case)!r}).touch()
        raise FileNotFoundError(errno.ENOENT, "injected readlink")
"""
        assert payload.count(checkpoint) == 1
        script.write_bytes(payload.replace(checkpoint, fault.encode() + checkpoint))
        try:
            result = subprocess.run([script, "ensure"], stderr=subprocess.PIPE, timeout=30, check=True)
            assert (work / case).is_file(), f"receipt guard not exercised: {case}"
            if directory is not None:
                assert stat.S_IMODE(directory.stat().st_mode) == 0o750
        finally:
            if directory is not None:
                directory.chmod(0o700)
        assert not (work / "network").exists()
        assert b"runtime retention could not be completed safely" in result.stderr, case
        assert inventory() == retained, case
        assert receipts == [check_mark(d / (prefix + "5"), boot) for d, prefix, _ in components], case

    # Preserve the real ID and change only the framing of each obsolete binary's
    # descriptor evidence. Both paths must be visited before a healthy later boot.
    script = simulated_manager(ambiguous)
    targets = {retained[d / (prefix + number) / asset][:2]: case + number
               for (d, prefix, asset), case in zip(components, ("short", "duplicate"), strict=True)
               for number in ("2", "6")}
    assert len(targets) == 4
    for case in targets.values():
        assert case not in os.listdir(root.parent)
    anchor = b'    with open(f"/proc/self/fdinfo/{fd}", "rb") as info:\n'
    payload = script.read_bytes()
    assert payload.count(anchor) == 1
    injection = f"""
        identity = os.fstat(fd)
        case = {targets!r}.get((identity.st_dev, identity.st_ino))
        if case:
            record = next(row for row in info if row.startswith(b"mnt_id:"))
            assert record.endswith(b"\\n")
            info = (record[:-1],) if case.startswith("short") else (record, record)
            Path(path).parent.joinpath(case).touch()
"""
    script.write_bytes(payload.replace(anchor, anchor + injection.encode("ascii")))
    ensure(script)
    for case in targets.values():
        assert (root.parent / case).is_file(), f"mount evidence fault not reached: {case}"
    assert inventory() == retained, "ambiguous mount evidence permitted runtime collection"
    for directory, prefix, asset in components:
        check_mark(directory / (prefix + "5"), ambiguous)
    # A missing receipt facility is silent unless cleanup already failed.
    # yt-dlp is checked before Deno, regardless of directory entry order.
    for index, (component, active_read, warnings) in enumerate(
            (("yt-dlp", True, 0), ("yt-dlp", False, 0), ("deno", False, 1)), 5):
        epoch = f"00000000-0000-4000-8000-{index:012d}"
        assert epoch not in (boot, old_boot, next_boot, ambiguous)
        script = simulated_manager(epoch)
        payload = script.read_bytes()
        denied = work / f"denied-{index}"
        refused = work / f"refused-{index}"
        read = b"        prior = os.getxattr(fd, ATTR)"
        unlink = b"os.unlink(asset, dir_fd=fd)"
        assert payload.count(read) == payload.count(unlink) == 1
        fault = f"""        if component == {component!r} and (current_hash is not None) == {active_read}:
            Path({str(denied)!r}).touch()
            raise PermissionError(errno.EPERM, "receipt unavailable")
"""
        payload = payload.replace(read, fault.encode() + read)
        indent = payload[:payload.index(unlink)].rsplit(b"\n", 1)[-1]
        assert not indent.strip()
        refusal = (f"Path({str(refused)!r}).touch()\n".encode() + indent
                   + b'raise PermissionError(errno.EACCES, "unlink refused")')
        script.write_bytes(payload.replace(unlink, refusal))
        result = subprocess.run([script, "ensure"], stderr=subprocess.PIPE, timeout=30, check=True)
        assert denied.is_file() and not (work / "network").exists()
        assert refused.exists() == bool(warnings)
        assert inventory() == retained, "receipt refusal changed a retained version"
        count = result.stderr.count(b"runtime retention could not be completed safely")
        assert count == warnings, (component, active_read, count, warnings)

    # Local permission failures must not starve the other component.
    partial = "00000000-0000-4000-8000-000000000004"
    assert partial not in (boot, old_boot, next_boot, ambiguous)
    script = simulated_manager(partial)
    payload = script.read_bytes()
    for operation, call, version in (("unlink", b"os.unlink(asset, dir_fd=fd)", "2026.07.02"),
                                     ("rmdir", b"os.rmdir(name, dir_fd=base)", "2026.07.06")):
        assert payload.count(call) == 1
        indent = payload[:payload.index(call)].rsplit(b"\n", 1)[-1]
        assert not indent.strip()
        fault = [f'if key == "yt-dlp" and name == "{version}":',
                 f'    Path({str(work / operation)!r}).touch()',
                 '    raise PermissionError(errno.EACCES, "injected removal failure")', '']
        payload = payload.replace(call, (b"\n" + indent).join(line.encode() for line in fault) + call)
    script.write_bytes(payload)
    result = subprocess.run([script, "ensure"], stderr=subprocess.PIPE, timeout=30, check=True)
    assert result.stderr.count(b"runtime retention could not be completed safely") == 1
    assert not (work / "network").exists()
    assert (work / "unlink").is_file() and (work / "rmdir").is_file(), "incomplete removal attempts"
    deno, prefix, asset = components[1]
    for number in ("2", "6"):
        obsolete = deno / (prefix + number)
        del retained[obsolete / asset], retained[obsolete]
    del retained[first / "2026.07.06" / components[0][2]]
    assert inventory() == retained, "local refusal blocked Deno or removed the wrong entry"
    # A same-boot retry must not reopen the collection window.
    ensure(simulated_manager(partial))
    assert inventory() == retained, "retried collection during the same boot"
    obsolete = first / "2026.07.02"
    del retained[obsolete / components[0][2]], retained[obsolete]
later = simulated_manager(next_boot)
for _ in range(2):
    ensure(later)
    assert inventory() == retained, "collection changed the wrong entries or failed to remove a stale version"
    for directory, prefix, _asset in components:
        check_mark(directory / (prefix + "5"), next_boot)
if supported:
    # A missing optional link at the first lookup remains a valid state.
    for directory, _, _ in components:
        (directory / "previous").unlink()
    ensure(later)
    for directory, prefix, _asset in components:
        assert not os.path.lexists(directory / "previous")
        check_mark(directory / (prefix + "5"), next_boot)
    print("Runtime collection: repaired active receipt refreshed, obsolete yt-dlp and Deno removed, repeat stable.")
PY_RUNTIME_COLLECTION
}

test_cached_runtime_file_identity() {
    local comparison_bin="${TEST_ROOT}/runtime-file-comparison-bin"
    local component='' case_root='' case_data='' component_root=''
    local target='' asset='' version='' old_version='' older_version=''
    local scenario='' log='' probe_target='' comparison_target=''
    local identity_before='' identity_after='' expected_hash='' actual_hash=''
    local runtime_status=0 observed_mode=''
    local other_release='' expected_yt='' expected_deno='' recovery_root='' first_checks=''

    check_bootstrap_cleanup_status
    check_runtime_checksum_selection
    check_runtime_version_collection
    mkdir -m 0700 -- "${comparison_bin}"
    cat >"${comparison_bin}/python3" <<'EOF_RUNTIME_IDENTITY_PROBE'
#!/usr/bin/env bash
set -euo pipefail
for argument in "$@"; do
    if [[ -n ${MOCK_IDENTITY_PROBE_TARGET:-} &&
        ${argument} == "${MOCK_IDENTITY_PROBE_TARGET}" &&
        ! -e ${MOCK_IDENTITY_PROBE_MARKER} ]]; then
        if [[ -n ${MOCK_FIRST_VERSION_PROBE:-} ]]; then
            if [[ ${!#} != --version || ! -e ${MOCK_FIRST_VERSION_PROBE} ]]; then
                /usr/bin/python3 "$@" || exit $?
                printf '%s\n' "${!#}" >>"${MOCK_FIRST_VERSION_PROBE}"
                # A new identity must cost the file its earlier validation.
                touch -- "${argument}"
                exit 0
            fi
        fi
        : >"${MOCK_IDENTITY_PROBE_MARKER}"
        printf 'simulated transient executable probe failure\n' >&2
        exit 124
    fi
done
exec /usr/bin/python3 "$@"
EOF_RUNTIME_IDENTITY_PROBE
    cat >"${comparison_bin}/cmp" <<'EOF_RUNTIME_IDENTITY_CMP'
#!/usr/bin/env bash
set -euo pipefail
for argument in "$@"; do
    if [[ -n ${MOCK_IDENTITY_COMPARISON_TARGET:-} &&
        ${argument} == "${MOCK_IDENTITY_COMPARISON_TARGET}" ]]; then
        : >"${MOCK_IDENTITY_COMPARISON_MARKER}"
        exit 2
    fi
done
exec /usr/bin/cmp "$@"
EOF_RUNTIME_IDENTITY_CMP
    chmod 0755 -- "${comparison_bin}/python3" "${comparison_bin}/cmp"

    for component in yt-dlp deno; do
        case_root="${TEST_ROOT}/runtime-file-identity-${component}"
        case_data="${case_root}/data"
        mkdir -p -- "${case_root}"
        # Bootstrap the exact mock release bytes, then leave that version outside
        # both activation links, as can happen to a path held by an older engine.
        "${runtime_env[@]}" XDG_DATA_HOME="${case_data}" \
            "${RUNTIME_MANAGER}" ensure >"${case_root}/bootstrap.log" 2>&1
        component_root="${case_data}/yt-dlp-aria2-downloader/runtime/${component}"
        if [[ ${component} == yt-dlp ]]; then
            asset=${YTDLP_ASSET}
            version=2026.07.04
            old_version=2026.06.09
            older_version=2026.03.17
            make_ytdlp "${component_root}/${old_version}/${asset}" "${old_version}"
            make_ytdlp "${component_root}/${older_version}/${asset}" "${older_version}"
        else
            asset=deno
            version=2.9.5
            old_version=2.8.0
            older_version=2.7.0
            make_deno "${component_root}/${old_version}/${asset}" "${old_version}"
            make_deno "${component_root}/${older_version}/${asset}" "${older_version}"
        fi
        target="${component_root}/${version}/${asset}"
        expected_hash=$(sha256sum -- "${target}")
        expected_hash=${expected_hash%% *}

        for scenario in transient comparison-error unreadable permissions damaged; do
            rm -f -- "${component_root}/current" "${component_root}/previous"
            if [[ ${scenario} == damaged ]]; then
                # Same-version repair must work even when no previous runtime
                # can be selected. Deliberately change the installed bytes.
                ln -s "${version}" "${component_root}/current"
                printf '#!/usr/bin/env bash\nexit 93\n' >"${target}"
            else
                ln -s "${old_version}" "${component_root}/current"
                ln -s "${older_version}" "${component_root}/previous"
            fi
            if [[ ${scenario} == permissions ]]; then
                chmod 0600 -- "${target}"
            elif [[ ${scenario} == unreadable ]]; then
                chmod 0000 -- "${target}"
                # Effective access can survive mode 0000, notably as root.
                if [[ -r ${target} ]]; then
                    chmod 0755 -- "${target}"
                    continue
                fi
            fi
            identity_before=$(stat -c '%d:%i' -- "${target}")
            log="${case_root}/${scenario}.log"
            probe_target=''
            comparison_target=''
            case ${scenario} in
                transient | comparison-error) probe_target=${target} ;;
                *) ;;
            esac
            if [[ ${scenario} == comparison-error ]]; then
                comparison_target=${target}
            fi
            runtime_status=0
            "${runtime_env[@]}" XDG_DATA_HOME="${case_data}" \
                PATH="${comparison_bin}:${MOCK_BIN}:${PATH}" \
                MOCK_URL_LOG="${case_root}/${scenario}.requests" \
                MOCK_IDENTITY_PROBE_TARGET="${probe_target}" \
                MOCK_IDENTITY_PROBE_MARKER="${case_root}/${scenario}.probe" \
                MOCK_IDENTITY_COMPARISON_TARGET="${comparison_target}" \
                MOCK_IDENTITY_COMPARISON_MARKER="${case_root}/${scenario}.comparison" \
                "${RUNTIME_MANAGER}" update >"${log}" 2>&1 || runtime_status=$?
            assert_equals 0 "${runtime_status}" \
                "${component} ${scenario} keeps verified runtimes usable"
            identity_after=$(stat -c '%d:%i' -- "${target}")
            if [[ -n ${probe_target} ]]; then
                [[ -f ${case_root}/${scenario}.probe ]] \
                    || fail "${component} ${scenario} did not exercise a transient cache probe failure"
            fi
            if [[ ${scenario} == damaged ]]; then
                [[ ${identity_before} != "${identity_after}" ]] \
                    || fail "${component} corrupted same-version runtime was not replaced"
            else
                assert_equals "${identity_before}" "${identity_after}" \
                    "${component} ${scenario} preserves the installed inode"
            fi
            if [[ ${scenario} == unreadable ]]; then
                observed_mode=$(stat -c '%a' -- "${target}")
                assert_equals 0 "${observed_mode}" "${component} preserves unreadable file mode"
                assert_link_target "${component_root}/current" "${old_version}" "${component} keeps current"
                assert_link_target "${component_root}/previous" "${older_version}" "${component} keeps previous"
                assert_file_text_lf "${case_root}/${scenario}.requests" \
                    $'https://github.com/yt-dlp/yt-dlp/releases/latest\nhttps://github.com/denoland/deno/releases/latest' \
                    "${component} unreadable file must stop asset requests" 'cannot read update requests'
                assert_file_contains "${log}" 'runtime for comparison. Preserving the installed file.' \
                    "${component} unreadable file diagnostic"
                # Restore read access only after checking the original inode and mode.
                chmod 0600 -- "${target}"
            elif [[ ${scenario} == comparison-error ]]; then
                [[ -f ${case_root}/${scenario}.comparison ]] \
                    || fail "${component} comparison error was not injected"
                assert_file_contains "${log}" \
                    'unable to compare the installed runtime with its verified candidate; preserving the installed file.' \
                    "${component} comparison error diagnostic"
                assert_link_target "${component_root}/current" "${old_version}" \
                    "${component} comparison failure preserves the active runtime"
            else
                [[ -x ${target} ]] || fail "${component} runtime is not executable"
                assert_link_target "${component_root}/current" "${version}" \
                    "${component} ${scenario} activates the verified release"
            fi
            actual_hash=$(sha256sum -- "${target}")
            actual_hash=${actual_hash%% *}
            assert_equals "${expected_hash}" "${actual_hash}" \
                "${component} ${scenario} retains or restores exact release bytes"
        done

        # A good first probe does not authorize an update of a file that
        # changed since. Change it, then fail only its next version probe.
        case_data="${case_root}/second-probe"
        make_recovery_fixture "${case_data}"
        recovery_root="${case_data}/yt-dlp-aria2-downloader/runtime"
        component_root="${recovery_root}/${component}"
        if [[ ${component} == yt-dlp ]]; then
            other_release='denoland/deno'
            first_checks=$'--version\n--help\n--list-impersonate-targets'
            expected_yt=2026.03.17
            expected_deno=2.8.0
        else
            other_release='yt-dlp/yt-dlp'
            first_checks=--version
            expected_yt=2026.06.09
            expected_deno=2.7.0
        fi
        "${runtime_env[@]}" XDG_DATA_HOME="${case_data}" PATH="${comparison_bin}:${MOCK_BIN}:${PATH}" \
            MOCK_IDENTITY_PROBE_TARGET="${component_root}/${old_version}/${asset}" \
            MOCK_FIRST_VERSION_PROBE="${case_root}/first" MOCK_IDENTITY_PROBE_MARKER="${case_root}/second" \
            MOCK_NETWORK_FORBIDDEN=1 MOCK_URL_LOG="${case_root}/requests" YTDLP_ARIA2_YTDLP_CHANNEL=stable \
            "${RUNTIME_MANAGER}" prepare update >"${case_root}/receipt" 2>"${case_root}/recovery.log"
        assert_file_text_lf "${case_root}/first" "${first_checks}" \
            "${component} first validation incomplete" 'cannot read initial checks'
        [[ -f ${case_root}/second ]] || fail "${component} missed second probe injection"
        assert_file_contains "${case_root}/recovery.log" 'simulated transient executable probe failure' \
            "${component} missed the injected diagnostic"
        assert_link_target "${component_root}/current" "${older_version}" "${component} did not recover locally"
        assert_link_target "${component_root}/previous" "${old_version}" "${component} lost the prior active link"
        assert_file_text_lf "${case_root}/requests" "https://github.com/${other_release}/releases/latest" \
            "${component} recovery must only check the other component for updates" 'cannot read update requests'
        printf 'runtime-contract=1\nyt-dlp-path=%s\nyt-dlp-version=%s\ndeno-path=%s\ndeno-version=%s\n' \
            "${recovery_root}/yt-dlp/${expected_yt}/${YTDLP_ASSET}" "${expected_yt}" \
            "${recovery_root}/deno/${expected_deno}/deno" "${expected_deno}" >"${case_root}/expected"
        cmp -s -- "${case_root}/expected" "${case_root}/receipt" || {
            case $? in
                1) fail "${component} recovered attestation differs" ;;
                *) test_error "Cannot compare ${component} recovered attestation." ;;
            esac
        }
    done
}

test_repeated_rollbacks() {
    local iteration=0

    # Repeated double-rollbacks must always return to the exact initial state.
    for ((iteration = 1; iteration <= ROLLBACK_RUNS; iteration++)); do
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null
        assert_link_target "${ytdlp_root}/current" 2026.08.20.123456 "rollback A failed at ${iteration}"
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp >/dev/null
        assert_link_target "${ytdlp_root}/current" 2026.07.04 "rollback B failed at ${iteration}"
    done
}

test_invalid_rollback_targets() {
    local status=0
    local rollback_error='' expected_error=''

    # Missing, unsafe, and invalid previous targets must fail with the exact
    # rollback status and the canonical validator diagnostics.
    rm -f -- "${ytdlp_root}/previous"
    status=0
    rollback_error=''
    rollback_error=$(
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp 2>&1
    ) || status=$?
    [[ ${status} == 1 ]] \
        || fail "missing previous rollback returned ${status}, expected 1"
    grep -Fq 'no previous yt-dlp runtime is available.' <<<"${rollback_error}" \
        || fail 'missing previous rollback diagnostic is not canonical'

    printf 'ordinary file\n' >"${ytdlp_root}/previous"
    status=0
    rollback_error=$(
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp 2>&1
    ) || status=$?
    assert_equals 1 "${status}" 'rollback with an ordinary previous file'
    expected_error="Error: runtime link path is not a symbolic link: ${ytdlp_root}/previous"
    expected_error+=$'\nError: cannot use the previous yt-dlp runtime link.'
    assert_equals "${expected_error}" "${rollback_error}" 'ordinary previous file diagnostic'
    [[ -f ${ytdlp_root}/previous && ! -L ${ytdlp_root}/previous ]] || fail 'ordinary previous file replaced'
    assert_file_text_lf "${ytdlp_root}/previous" 'ordinary file' 'previous file changed' 'cannot read previous file'
    assert_link_target "${ytdlp_root}/current" 2026.07.04 'rollback refusal changed current'

    rm -f -- "${ytdlp_root}/previous"
    ln -s ../escape "${ytdlp_root}/previous"
    status=0
    rollback_error=''
    rollback_error=$(
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp 2>&1
    ) || status=$?
    [[ ${status} == 1 ]] \
        || fail "unsafe previous rollback returned ${status}, expected 1"
    expected_error="Error: runtime link has an unsafe target: ${ytdlp_root}/previous -> ../escape"
    expected_error+=$'\nError: cannot use the previous yt-dlp runtime link.'
    assert_equals "${expected_error}" "${rollback_error}" 'invalid previous target diagnostic'

    rm -f -- "${ytdlp_root}/previous"
    ln -s $'2026.08.20.123456\ninvalid' "${ytdlp_root}/previous"
    status=0
    rollback_error=''
    rollback_error=$(
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp 2>&1
    ) || status=$?
    [[ ${status} == 1 ]] \
        || fail "newline-bearing previous rollback returned ${status}, expected 1"
    expected_error="Error: runtime link has an unsafe target: ${ytdlp_root}/previous -> \$'2026.08.20.123456\\ninvalid'"
    expected_error+=$'\nError: cannot use the previous yt-dlp runtime link.'
    assert_equals "${expected_error}" "${rollback_error}" \
        'rollback must quote the line break and report the failed validation'

    rm -f -- "${ytdlp_root}/previous"
    ln -s $'invalid/\tname' "${ytdlp_root}/previous"
    status=0
    rollback_error=$(
        "${runtime_env[@]}" "${RUNTIME_MANAGER}" rollback yt-dlp 2>&1
    ) || status=$?
    assert_equals 1 "${status}" 'rollback with a tab in a rejected target'
    expected_error="Error: runtime link has an unsafe target: ${ytdlp_root}/previous -> \$'invalid/\\tname'"
    expected_error+=$'\nError: cannot use the previous yt-dlp runtime link.'
    assert_equals "${expected_error}" "${rollback_error}" 'rollback must quote the tab in the rejected target'

    rm -f -- "${ytdlp_root}/previous"
    ln -s 2026.08.20.123456 "${ytdlp_root}/previous"
}

test_activation_journal_recovery() {
    # Scenario: journal recovery repairs previous after commit and restores the
    # pre-activation previous pointer after an interrupted activation.
    printf 'old=2026.08.20.123456\nprevious=2026.03.17\nnew=2026.07.04\n' >"${ytdlp_root}/.activation-journal"
    rm -f -- "${ytdlp_root}/previous"
    ln -s 2026.03.17 "${ytdlp_root}/previous"
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" ensure >/dev/null
    assert_link_target "${ytdlp_root}/previous" 2026.08.20.123456 'committed journal recovery failed'
    assert_activation_journal_cleared "${ytdlp_root}" 'committed journal was not cleared'

    rm -f -- "${ytdlp_root}/current" "${ytdlp_root}/previous"
    ln -s 2026.08.20.123456 "${ytdlp_root}/current"
    ln -s 2026.08.20.123456 "${ytdlp_root}/previous"
    printf 'old=2026.08.20.123456\nprevious=2026.03.17\nnew=2026.07.04\n' >"${ytdlp_root}/.activation-journal"
    MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" ensure >/dev/null
    assert_link_target "${ytdlp_root}/previous" 2026.03.17 'aborted journal recovery failed'
    assert_activation_journal_cleared "${ytdlp_root}" 'aborted journal was not cleared'
}

test_runtime_lock_hardening() {
    local status=0
    local iteration=0
    local ready=''
    local holder=''

    # Distinguish lock path errors (73) from contention (75), then repeatedly
    # exercise the fallback with verified active runtimes and no network.
    rm -f -- "${runtime_root}/update.lock"
    mkdir "${runtime_root}/update.lock"
    status=0
    "${runtime_env[@]}" "${RUNTIME_MANAGER}" ensure >/dev/null 2>&1 || status=$?
    [[ ${status} == 73 ]] || fail "unsafe lock path returned ${status}, expected 73"
    rmdir "${runtime_root}/update.lock"

    for ((iteration = 1; iteration <= CONTENTION_RUNS; iteration++)); do
        ready="${TEST_ROOT}/lock-ready-${iteration}"
        (
            exec 9>>"${runtime_root}/update.lock"
            flock --exclusive 9
            : >"${ready}"
            trap 'exit 0' HUP INT TERM
            # Keep contention active until the parent completes all probes.
            # Each wait child closes the lock descriptor so cleanup cannot
            # leave the fixture locked after terminating this holder shell.
            while true; do
                sleep 1 9>&-
            done
        ) &
        holder=$!
        HOLDER_PID=${holder}
        for _ in {1..250}; do
            [[ -e ${ready} ]] && break
            kill -0 -- "${holder}" 2>/dev/null \
                || fail "lock holder ${iteration} exited before publishing readiness"
            sleep 0.02
        done
        [[ -e ${ready} ]] \
            || fail "lock holder ${iteration} did not start within 5 seconds"
        MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" update >/dev/null 2>"${TEST_ROOT}/lock-${iteration}.err" \
            || fail "contention fallback ${iteration} failed"
        grep -Fq 'another runtime update is in progress' "${TEST_ROOT}/lock-${iteration}.err" \
            || fail "contention diagnostic ${iteration} missing"

        if ((iteration == 1)); then
            MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" "${RUNTIME_MANAGER}" ensure >/dev/null 2>"${TEST_ROOT}/lock-ensure.err" || fail 'ensure did not reuse valid active runtimes during lock contention'
            grep -Fq 'another runtime update is in progress; using the active verified runtimes.' "${TEST_ROOT}/lock-ensure.err" || fail 'ensure contention fallback diagnostic is missing'

            # Rollback cannot fall back to the active pair. Block SIGALRM only
            # in the manager so the outer timeout can still stop a stuck flock.
            status=0
            MOCK_NETWORK_FORBIDDEN=1 "${runtime_env[@]}" env --default-signal=ALRM \
                timeout --signal=TERM --kill-after=2s 5s env --block-signal=ALRM \
                "${RUNTIME_MANAGER}" rollback deno >"${TEST_ROOT}/lock-rollback.out" \
                2>"${TEST_ROOT}/lock-rollback.err" || status=$?
            assert_equals 75 "${status}" 'rollback lock contention with SIGALRM blocked'
            [[ ! -s ${TEST_ROOT}/lock-rollback.out ]] || fail 'contended rollback wrote to stdout'
            assert_file_text_lf "${TEST_ROOT}/lock-rollback.err" 'Error: unable to acquire the runtime update lock.' \
                'contended rollback diagnostic' 'cannot read the rollback diagnostic'
        fi

        kill -TERM -- "${holder}" 2>/dev/null || true
        wait "${holder}" 2>/dev/null || true
        HOLDER_PID=''
    done
    flock --exclusive --nonblock "${runtime_root}/update.lock" true \
        || fail 'runtime update lock remained held after contention'
}

main() {
    local group=all
    if (($# != 0)); then
        if (($# != 2)) || [[ $1 != --group ]]; then
            printf 'Usage: runtime-manager-hardening-integration.sh [--group all|validation|rollback-admission|recovery|cache-identity|transactions]\n' >&2
            return 64
        fi
        group=$2
        case ${group} in
            all | validation | rollback-admission | recovery | cache-identity | transactions) ;;
            *)
                printf 'Error: unknown runtime hardening group: %s\n' "${group}" >&2
                return 64
                ;;
        esac
    fi

    initialize_runtime_hardening_workspace
    write_runtime_hardening_mocks
    initialize_runtime_hardening_fixtures

    # These groups start after the offline test in the complete sequence.
    # Retain its hostile user configuration in each independent fixture.
    if [[ ${group} != all && ${group} != validation ]]; then
        mkdir -p -- "${HOME_DIR}/.config/yt-dlp"
        printf '%s\n' '--update' >"${HOME_DIR}/.config/yt-dlp/config"
    fi

    if [[ ${group} == all || ${group} == validation ]]; then
        test_runtime_setting_bounds
        test_runtime_command_and_lock_errors
        test_runtime_lock_verification
        test_xdg_data_home_hardening
        test_probe_shell_options
        test_bounded_runtime_probes
        test_deno_version_bounds
        test_invalid_runtime_path
        test_mismatched_ytdlp_candidate
        test_mismatched_deno_candidate
        test_release_location_and_archive_hardening
        test_symlinked_managed_data_root
        test_missing_empty_gpg_capture
        test_signature_failure_bootstrap
        test_fresh_runtime_bootstrap
        test_no_network_require
        test_exact_active_runtime_admission
        test_deno_checksum_before_extraction
    fi
    if [[ ${group} == all || ${group} == rollback-admission ]]; then
        test_runtime_link_exact_targets
        test_rollback_candidate_admission
    fi
    if [[ ${group} == all || ${group} == recovery ]]; then
        test_structurally_missing_active_recovery
        test_missing_old_activation_journal
    fi
    if [[ ${group} == all || ${group} == validation ]]; then
        test_invalid_active_runtime_recovery
    fi
    # Initialization provides the same active/previous pair restored by
    # test_invalid_active_runtime_recovery before updates in the all-sequence.
    if [[ ${group} == all || ${group} == transactions ]]; then
        test_runtime_updates
    fi
    if [[ ${group} == all || ${group} == cache-identity ]]; then
        test_cached_runtime_file_identity
    fi
    if [[ ${group} == all || ${group} == transactions ]]; then
        test_repeated_rollbacks
        test_invalid_rollback_targets
        test_activation_journal_recovery
        test_runtime_lock_hardening
    fi

    printf 'Runtime-manager hardening integration passed.\n'
}

main "$@"
