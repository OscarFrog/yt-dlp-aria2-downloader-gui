#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/mock-fixtures.sh
# Purpose     : Create hermetic command doubles and private instrumented engine fixtures.
# ==============================================================================

# Caller-owned globals: declare names without assigning values or changing
# their existing readonly/export/array attributes, including function sourcing.
declare -g \
    PROJECT_DIR MANAGED_ENGINE_UNDER_TEST MANAGED_ENGINE_DIR \
    GUI_UNDER_TEST GUI_SIGNAL_UNDER_TEST GUI_SIGNAL_REGISTRATION_UNDER_TEST \
    GUI_GROUP_CHILD_UNDER_TEST GUI_GROUP_DESCENDANT_UNDER_TEST CLI_SIGNAL_REGISTRATION_UNDER_TEST \
    MOCK_BIN

# Called by mock-integration.sh after its subreaper/bootstrap and path setup,
# before initialize_mock_integration changes PATH and HOME. All fixture paths
# and GUI deadlines come from that entry point; REAL_* exports are shared with
# the generated command wrappers. Loading this library creates no fixtures.
create_mock_fixtures() {
    install -m 0755 -- "${PROJECT_DIR}/src/download-video.sh" "${MANAGED_ENGINE_UNDER_TEST}"
    install -m 0644 -- "${PROJECT_DIR}/src/private-process-signals.sh" \
        "${PROJECT_DIR}/src/private-process-supervisor.py" "${MANAGED_ENGINE_DIR}/"
    # Observe return from the first deferred handler only in the private fixture.
    python3 -I -B - "${MANAGED_ENGINE_UNDER_TEST}" <<'PY_DEFERRED_SIGNAL_ACK'
from pathlib import Path
import sys

path = Path(sys.argv[1])
source = path.read_text(encoding="utf-8")
needle = "            DEFERRED_SIGNAL_NAME=${signal_name}\n"
if source.count(needle) != 1:
    raise SystemExit("expected one deferred-signal registration in the engine fixture")
# A marker published inside the INT trap becomes visible before that trap
# returns. A second INT during the external mv can arrive before the
# handler is ready to run again. The shared registration loop runs this probe
# only after the first handler has returned, retaining the same two-INT test.
acknowledgement = r'''        if [[ -n ${DEFERRED_SIGNAL_STATUS} &&
            -n ${MOCK_DEFERRED_SIGNAL_RETURNED_MARKER:-} &&
            ! -e ${MOCK_DEFERRED_SIGNAL_RETURNED_MARKER} ]]; then
            mock_trace_pre_env handler-return-observed
            if printf '%s\n' "${DEFERRED_SIGNAL_STATUS}" \
                >"${MOCK_DEFERRED_SIGNAL_RETURNED_MARKER}.tmp" \
                && mv -Tf -- "${MOCK_DEFERRED_SIGNAL_RETURNED_MARKER}.tmp" \
                    "${MOCK_DEFERRED_SIGNAL_RETURNED_MARKER}"; then
                mock_trace_pre_env handler-marker-published
            fi
        fi
'''
registration_poll = "    for ((attempt = 0; attempt < 500; attempt++)); do\n"
waiter = "wait_for_download_registration"
body = source.partition(f"\n{waiter}() {{\n")[2].partition("\n}\n")[0]
if source.count(registration_poll) != 1 or registration_poll not in body:
    raise SystemExit("expected one shared engine registration polling loop")
calls = [line.strip() for line in source.splitlines() if line.strip().startswith(f"if {waiter} ")]
if calls != [f"if {waiter} ready; then", f"if {waiter} pgid; then"]:
    raise SystemExit("expected both engine registration modes in launch order")
# Keep the registration sample independent of the exit loop's own attempt.
frame = "    local mock_pre_env_mode=${registration_mode} mock_pre_env_turn=''\n"
sample = "        mock_pre_env_turn=${attempt}\n"
source = source.replace(registration_poll, frame + registration_poll + sample + acknowledgement)
# Only the private pre-env fixture enables this bounded, builtin-only trace.
# Never record argv, environment contents, or private authentication tokens.
trace_function = r'''
unset -v mock_pre_env_mode mock_pre_env_turn

mock_trace_pre_env() {
    [[ -n ${MOCK_PRE_ENV_TRACE:-} ]] || return 0
    local phase=$1
    local observed_time='' unused='' ready_state=absent pgid_state=absent
    MOCK_PRE_ENV_TRACE_COUNT=${MOCK_PRE_ENV_TRACE_COUNT:-0}
    ((MOCK_PRE_ENV_TRACE_COUNT < 96)) || return 0
    MOCK_PRE_ENV_TRACE_COUNT=$((MOCK_PRE_ENV_TRACE_COUNT + 1))
    read -r observed_time unused </proc/uptime || observed_time=unavailable
    [[ -z ${DOWNLOAD_READY_FILE} || ! -f ${DOWNLOAD_READY_FILE} ]] || ready_state=present
    [[ -z ${DOWNLOAD_PGID_FILE} || ! -f ${DOWNLOAD_PGID_FILE} ]] || pgid_state=present
    printf 'phase=%s parent=%s active=%s deferred=%s deferred_status=%s escalation=%s monotonic=%s shutdown=%s requested=%s pid=%s start=%s pgid=%s pgid_start=%s mode=%s turn=%s ready=%s pgid_file=%s\n' \
        "${phase}" "${BASHPID}" "${SIGNAL_REGISTRATION_ACTIVE}" \
        "${DEFERRED_SIGNAL_NAME}" "${DEFERRED_SIGNAL_STATUS}" \
        "${REGISTRATION_ESCALATION_REQUESTED}" "${observed_time}" "${SHUTDOWN_REQUESTED}" \
        "${REQUESTED_EXIT_STATUS}" "${DOWNLOAD_WORKER_PID}" \
        "${DOWNLOAD_WORKER_START_TIME}" "${DOWNLOAD_WORKER_PGID}" \
        "${DOWNLOAD_WORKER_PGID_START_TIME}" "${mock_pre_env_mode-}" "${mock_pre_env_turn-}" \
        "${ready_state}" "${pgid_state}" \
        >>"${MOCK_PRE_ENV_TRACE}"
}

'''
source = source.replace("request_shutdown() {\n", trace_function + "request_shutdown() {\n", 1)
handler_entry = "request_shutdown() {\n    local signal_name=$1\n    local exit_status=$2\n\n"
exit_poll = "    for ((attempt = 0; attempt < attempts; attempt++)); do\n"
exit_body = source.partition("\nwait_for_download_exit() {\n")[2].partition("\n}\n")[0]
if exit_poll not in exit_body:
    raise SystemExit("expected the engine exit polling loop in wait_for_download_exit")
probes = (
    (handler_entry, handler_entry + '    mock_trace_pre_env "request-entry-${signal_name}"\n', 1),
    ("            REGISTRATION_ESCALATION_REQUESTED=true\n",
     "            REGISTRATION_ESCALATION_REQUESTED=true\n"
     '            mock_trace_pre_env "escalated-${signal_name}"\n', 1),
    (needle, needle + "            mock_trace_pre_env deferred-recorded\n", 1),
    ("    SIGNAL_REGISTRATION_ACTIVE=false\n",
     "    mock_trace_pre_env finish-entry\n    SIGNAL_REGISTRATION_ACTIVE=false\n", 1),
    ("        DOWNLOAD_WORKER_START_TIME true || DOWNLOAD_WORKER_START_TIME=''\n",
     "        DOWNLOAD_WORKER_START_TIME true || DOWNLOAD_WORKER_START_TIME=''\n"
     "    mock_trace_pre_env registered-child\n", 1),
    (exit_poll, "    mock_trace_pre_env wait-entry\n" + exit_poll, 1),
)
for before, after, expected in probes:
    if source.count(before) != expected:
        raise SystemExit("pre-env diagnostic probe no longer matches its engine transition")
    source = source.replace(before, after)
# Trace the actual wait, after the shared collector has accepted its arguments.
library = path.with_name("private-process-signals.sh")
signals = library.read_text(encoding="utf-8")
collector = signals.partition("\ncollect_quiescent_child() {\n")[2].partition("\n}\n")[0]
wait = '    wait -p completed_pid "${pid}" 2>/dev/null || wait_status=$?\n'
if (exit_body.count('collect_quiescent_child "${DOWNLOAD_WORKER_PID}"') != 1
        or signals.count(wait) != 1 or wait not in collector):
    raise SystemExit("expected one child wait in the engine's shared collector")
library.write_text(signals.replace(wait, "    mock_trace_pre_env before-child-wait\n" + wait), encoding="utf-8")
path.write_text(source, encoding="utf-8")
PY_DEFERRED_SIGNAL_ACK
    install -m 0644 -- \
        "${PROJECT_DIR}/src/private-aria2-plan.py" \
        "${MANAGED_ENGINE_DIR}/private-aria2-plan.py"
    cat >"${MANAGED_ENGINE_DIR}/runtime-manager.sh" <<'EOF_RUNTIME_MANAGER'
#!/usr/bin/env bash
set -euo pipefail

: "${MOCK_RUNTIME_MANAGER_LOG:?}"
printf '%s\0' "$@" >>"${MOCK_RUNTIME_MANAGER_LOG}"
if [[ ${MOCK_RUNTIME_MANAGER_BLOCK:-0} == 1 ]]; then
    : "${MOCK_RUNTIME_STARTED_MARKER:?}"
    : "${MOCK_RUNTIME_TERMINATION_MARKER:?}"
    handle_runtime_signal() {
        local signal_name=$1
        local signal_status=$2

        printf '%s\n' "${signal_name}" \
            >"${MOCK_RUNTIME_TERMINATION_MARKER}"
        exit "${signal_status}"
    }
    trap 'handle_runtime_signal HUP 129' HUP
    trap 'handle_runtime_signal INT 130' INT
    trap 'handle_runtime_signal TERM 143' TERM
    printf '%s\n' started >"${MOCK_RUNTIME_STARTED_MARKER}"
    while :; do
        sleep 1
    done
fi
if (($# != 2)) || [[ $1 != prepare || ($2 != update && $2 != require) ]]; then
    exit 64
fi
if [[ ${MOCK_RUNTIME_ATTESTATION_MALFORMED:-0} == 1 ]]; then
    tee -- "${MOCK_RUNTIME_MANAGER_LOG}.sent" <"${MOCK_RUNTIME_MANAGER_LOG}.reply"
    exit 0
fi
root="${0%/*}/runtime=été test"
yt_version=${MOCK_MANAGED_YTDLP_VERSION:-2026.06.09}
case ${yt_version} in
    2026.06.09 | 2026.06.08) ;;
    *) exit 64 ;;
esac
deno_version=2.3.0
yt_path="${root}/yt-dlp/${yt_version}/yt-dlp_linux"
deno_path="${root}/deno/${deno_version}/deno"
install -Dm 0755 -- "${MOCK_MANAGED_YTDLP_PATH:?}" "${yt_path}"
install -Dm 0755 -- "${MOCK_MANAGED_DENO_PATH:?}" "${deno_path}"
printf 'runtime-contract=1\n'
printf 'yt-dlp-path=%s\n' "${yt_path}"
printf 'yt-dlp-version=%s\n' "${yt_version}"
printf 'deno-path=%s\n' "${deno_path}"
printf 'deno-version=%s\n' "${deno_version}"
EOF_RUNTIME_MANAGER
    chmod 0755 -- "${MANAGED_ENGINE_DIR}/runtime-manager.sh"

    cat >"${GUI_UNDER_TEST}" <<'EOF_GUI_TIMEOUT'
#!/usr/bin/env bash
set -euo pipefail

: "${MOCK_GUI_REAL:?}"
: "${MOCK_GUI_SCENARIO_TIMEOUT_SECONDS:?}"

status=0
timeout --foreground --signal=TERM --kill-after=2s \
    "${MOCK_GUI_SCENARIO_TIMEOUT_SECONDS}s" \
    "${MOCK_GUI_REAL}" "$@" || status=$?

case ${status} in
    124 | 137)
        (printf 'FAIL: bounded GUI scenario timed out after %ss (status %d).\n' \
            "${MOCK_GUI_SCENARIO_TIMEOUT_SECONDS}" "${status}" >&2) || :
        ;;
    *) ;;
esac

exit "${status}"
EOF_GUI_TIMEOUT
    chmod 0755 -- "${GUI_UNDER_TEST}"

    cat >"${GUI_SIGNAL_UNDER_TEST}" <<'EOF_GUI_SIGNAL'
#!/usr/bin/env python3
import os
import signal
import sys

gui_path = os.environ["MOCK_GUI_REAL"]
pid_file = os.environ["MOCK_GUI_SIGNAL_PID_FILE"]
pid_temporary = f"{pid_file}.tmp"

# A command backgrounded by a non-interactive Bash inherits SIGINT ignored.
# Reset the production-facing signals before exec so the GUI can install the
# same traps it receives from a desktop launcher or foreground terminal.
for signal_number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(signal_number, signal.SIG_DFL)

descriptor = os.open(
    pid_temporary,
    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
    0o600,
)
with os.fdopen(descriptor, "w", encoding="ascii") as pid_stream:
    pid_stream.write(f"{os.getpid()}\n")
os.replace(pid_temporary, pid_file)
os.execvpe("bash", ["bash", gui_path, *sys.argv[1:]], os.environ)
EOF_GUI_SIGNAL
    chmod 0755 -- "${GUI_SIGNAL_UNDER_TEST}"

    cat >"${GUI_SIGNAL_REGISTRATION_UNDER_TEST}" <<'EOF_GUI_SIGNAL_REGISTRATION'
#!/usr/bin/env bash
set -euo pipefail

: "${MOCK_GUI_SOURCE_COPY:?}"
: "${MOCK_WORKER_DEFERRED_STATUS_MARKER:?}"
: "${MOCK_WORKER_IDENTITY:?}"
: "${MOCK_WORKER_LAUNCH_STATE_MARKER:?}"
: "${MOCK_WORKER_PRE_REGISTRATION_MARKER:?}"

# The test creates this copy by removing the statically enforced final main
# invocation. This loads the production functions without entering the GUI.
# shellcheck disable=SC1090
source "${MOCK_GUI_SOURCE_COPY}"
trap cleanup EXIT

begin_signal_registration
WORKER_IDENTITY_TOKEN="${MOCK_WORKER_IDENTITY}.token"
YTDLP_ARIA2_GUI_WORKER_TOKEN="${WORKER_IDENTITY_TOKEN}" \
    bash -c 'exec -a "$1" sleep 30' bash "${MOCK_WORKER_IDENTITY}" &
printf '%s\n' "${SIGNAL_REGISTRATION_ACTIVE}" \
    >"${MOCK_WORKER_LAUNCH_STATE_MARKER}"
handle_gui_signal 143
WORKER_PID=$!
worker_start_time=''
# shellcheck disable=SC2310 # Fixture reproduces production identity registration before signal replay.
process_is_direct_child_of \
    "${WORKER_PID}" "${BASHPID}" worker_start_time true \
    || exit 70
WORKER_PID_START_TIME=${worker_start_time}
printf '%s\n' "${WORKER_PID}" >"${MOCK_WORKER_PRE_REGISTRATION_MARKER}"
printf '%s\n' "${DEFERRED_SIGNAL_STATUS}" \
    >"${MOCK_WORKER_DEFERRED_STATUS_MARKER}"
finish_signal_registration
exit 70
EOF_GUI_SIGNAL_REGISTRATION
    chmod 0755 -- "${GUI_SIGNAL_REGISTRATION_UNDER_TEST}"

    cat >"${GUI_GROUP_CHILD_UNDER_TEST}" <<'EOF_GUI_GROUP_CHILD'
#!/usr/bin/env bash
set -euo pipefail

: "${MOCK_GROUP_CHILD_READY_MARKER:?}"
: "${MOCK_GROUP_TERMINATION_MARKER:?}"

handle_group_child_signal() {
    printf '%s\n' TERM >"${MOCK_GROUP_TERMINATION_MARKER}"
    exit 143
}

trap handle_group_child_signal TERM
trap '' HUP
printf '%s\n' "${BASHPID}" >"${MOCK_GROUP_CHILD_READY_MARKER}"
while :; do
    sleep 0.1
done
EOF_GUI_GROUP_CHILD
    chmod 0755 -- "${GUI_GROUP_CHILD_UNDER_TEST}"

    cat >"${GUI_GROUP_DESCENDANT_UNDER_TEST}" <<'EOF_GUI_GROUP_DESCENDANT'
#!/usr/bin/env bash
set -euo pipefail

: "${MOCK_GUI_SOURCE_COPY:?}"
: "${MOCK_GROUP_CHILD_UNDER_TEST:?}"
: "${MOCK_GROUP_CHILD_READY_MARKER:?}"
: "${MOCK_GROUP_LEADER_RELEASE_MARKER:?}"
: "${MOCK_GROUP_TERMINATION_MARKER:?}"
: "${MOCK_WORKER_IDENTITY:?}"
: "${REAL_SETSID:?}"

# Load the production GUI supervision functions without entering main.
# shellcheck disable=SC1090
source "${MOCK_GUI_SOURCE_COPY}"
trap cleanup EXIT

WORKER_IDENTITY_TOKEN="${MOCK_WORKER_IDENTITY}.token"
begin_signal_registration
YTDLP_ARIA2_GUI_WORKER_TOKEN="${WORKER_IDENTITY_TOKEN}" \
    "${REAL_SETSID}" --wait bash -c '
        group_child=$1
        child_ready_marker=$2
        leader_release_marker=$3
        "${group_child}" &
        while [[ ! -s ${child_ready_marker} ]]; do
            sleep 0.01
        done
        while [[ ! -e ${leader_release_marker} ]]; do
            sleep 0.01
        done
        exit 0
    ' bash \
    "${MOCK_GROUP_CHILD_UNDER_TEST}" \
    "${MOCK_GROUP_CHILD_READY_MARKER}" \
    "${MOCK_GROUP_LEADER_RELEASE_MARKER}" &
WORKER_PID=$!
worker_start_time=''
# shellcheck disable=SC2310 # Fixture captures the same direct-child identity as production.
process_is_direct_child_of \
    "${WORKER_PID}" "${BASHPID}" worker_start_time true \
    || exit 70
WORKER_PID_START_TIME=${worker_start_time}
finish_signal_registration

for _ in {1..100}; do
    [[ -s ${MOCK_GROUP_CHILD_READY_MARKER} ]] || {
        sleep 0.01
        continue
    }
    # shellcheck disable=SC2310 # Group publication is deliberately recovered from /proc.
    if recover_worker_pgid "${WORKER_PID}"; then
        break
    fi
    sleep 0.01
done
[[ -n ${WORKER_PGID} ]] || exit 70
: >"${MOCK_GROUP_LEADER_RELEASE_MARKER}"

group_reauthenticated=false
for _ in {1..100}; do
    # shellcheck disable=SC2310 # The regression requires inherited-token identity after leader exit.
    if ! worker_pid_is_current true && worker_group_is_current; then
        group_reauthenticated=true
        break
    fi
    sleep 0.02
done
[[ ${group_reauthenticated} == true ]] || exit 70

# shellcheck disable=SC2310 # The regression requires complete authenticated shutdown.
stop_worker || exit 70
[[ -s ${MOCK_GROUP_TERMINATION_MARKER} ]] || exit 70
exit 0
EOF_GUI_GROUP_DESCENDANT
    chmod 0755 -- "${GUI_GROUP_DESCENDANT_UNDER_TEST}"

    cat >"${CLI_SIGNAL_REGISTRATION_UNDER_TEST}" <<'EOF_CLI_SIGNAL_REGISTRATION'
#!/usr/bin/env bash
set -euo pipefail

: "${MOCK_CLI_SOURCE_COPY:?}"
: "${MOCK_WORKER_DEFERRED_STATUS_MARKER:?}"
: "${MOCK_WORKER_IDENTITY:?}"
: "${MOCK_WORKER_LAUNCH_STATE_MARKER:?}"
: "${MOCK_WORKER_PRE_REGISTRATION_MARKER:?}"
: "${MOCK_WORKER_SIGNAL_NAME:?}"
: "${MOCK_WORKER_SIGNAL_STATUS:?}"

# Load the production engine functions without entering main.
# shellcheck disable=SC1090
source "${MOCK_CLI_SOURCE_COPY}"
trap cleanup EXIT

begin_signal_registration
bash -c 'exec -a "$1" sleep 30' bash "${MOCK_WORKER_IDENTITY}" &
printf '%s\n' "${SIGNAL_REGISTRATION_ACTIVE}" \
    >"${MOCK_WORKER_LAUNCH_STATE_MARKER}"
request_shutdown "${MOCK_WORKER_SIGNAL_NAME}" \
    "${MOCK_WORKER_SIGNAL_STATUS}"
DOWNLOAD_WORKER_PID=$!
# shellcheck disable=SC2310 # Fixture reproduces production identity registration before signal replay.
process_is_direct_child_of \
    "${DOWNLOAD_WORKER_PID}" "${BASHPID}" \
    DOWNLOAD_WORKER_START_TIME true \
    || exit 70
printf '%s\n' "${DOWNLOAD_WORKER_PID}" \
    >"${MOCK_WORKER_PRE_REGISTRATION_MARKER}"
printf '%s\n' "${DEFERRED_SIGNAL_STATUS}" \
    >"${MOCK_WORKER_DEFERRED_STATUS_MARKER}"
finish_signal_registration
stop_download_worker || true
exit "${REQUESTED_EXIT_STATUS:-70}"
EOF_CLI_SIGNAL_REGISTRATION
    chmod 0755 -- "${CLI_SIGNAL_REGISTRATION_UNDER_TEST}"

    cat >"${MOCK_BIN}/yt-dlp" <<'EOF_YTDLP'
#!/usr/bin/env bash
set -euo pipefail

if [[ ${YTDLP_NO_PLUGINS:-} != 1 ]]; then
    (printf 'yt-dlp plugins were not disabled by the wrapper.\n' >&2) || :
    exit 67
fi

probe_operation=''
probe_ignore_config=false
probe_no_plugin_dirs=false
probe_no_update=false
for argument in "$@"; do
    case ${argument} in
        --ignore-config) probe_ignore_config=true ;;
        --no-plugin-dirs) probe_no_plugin_dirs=true ;;
        --no-update) probe_no_update=true ;;
        --version | --help) probe_operation=${argument} ;;
        *) ;;
    esac
done

if [[ -n ${probe_operation} ]]; then
    [[ ${probe_ignore_config} == true &&
        ${probe_no_plugin_dirs} == true &&
        ${probe_no_update} == true ]] || {
        (printf 'yt-dlp probe isolation options are incomplete.\n' >&2) || :
        exit 68
    }
fi

if [[ ${probe_operation} == '--version' ]]; then
    if [[ -n ${MOCK_YTDLP_CONTROL_LOG:-} ]]; then
        printf '%s\n' --version >>"${MOCK_YTDLP_CONTROL_LOG}"
    fi
    if [[ ${LC_ALL:-} != C ]]; then
        (printf 'localized yt-dlp version output\n') || :
        exit 65
    fi
    if [[ -n ${MOCK_YTDLP_VERSION_DELAY_SECONDS:-} ]]; then
        sleep "${MOCK_YTDLP_VERSION_DELAY_SECONDS}"
    fi
    printf '%s\n' "${MOCK_YTDLP_VERSION:-2026.06.09}"
    exit 0
fi
if [[ ${probe_operation} == '--help' ]]; then
    if [[ -n ${MOCK_YTDLP_CONTROL_LOG:-} ]]; then
        printf '%s\n' --help >>"${MOCK_YTDLP_CONTROL_LOG}"
    fi
    if [[ ${LC_ALL:-} != C ]]; then
        (printf 'localized yt-dlp help output\n') || :
        exit 65
    fi
    printf '%s\n' \
        '--js-runtimes' \
        '--remote-components' \
        '--break-match-filters FILTER' \
        '--no-update' \
        '--cookies-from-browser BROWSER[:PROFILE]' \
        '--extractor-args KEY:ARGS' \
        '-O, --print [WHEN:]TEMPLATE' \
        '--progress-template' \
        '--progress-delta SECONDS' \
        '--print-to-file' \
        '--cookies FILE' \
        '--dump-single-json' \
        '--load-info-json FILE' \
        '--no-clean-info-json' \
        '--skip-download' \
        '--parse-metadata [WHEN:]FROM:TO' \
        '--fixup POLICY' \
        '--downloader-args' \
        '--no-overwrites' \
        '--no-post-overwrites' \
        '--no-warnings' '--ffmpeg-location PATH' \
        '--batch-file FILE' \
        '--socket-timeout SECONDS' \
        '--retries RETRIES' \
        '--fragment-retries RETRIES' \
        '--ignore-config' \
        '--no-plugin-dirs' \
        '--extractor-retries RETRIES' \
        '--retry-sleep [TYPE:]EXPR' \
        '--no-playlist' \
        '--embed-metadata' \
        '--output TEMPLATE' \
        '--continue' \
        '--downloader [PROTO:]NAME' \
        '--concurrent-fragments N' \
        '--format FORMAT' \
        '--merge-output-format FORMAT' \
        '--remux-video FORMAT' \
        '--extract-audio' \
        '--audio-format FORMAT' \
        '--newline' \
        '--progress' \
        '--color STREAM:POLICY'
    if [[ ${MOCK_YTDLP_MISSING_FRAGMENT_ABORT:-0} != 1 ]]; then
        printf '%s\n' '--abort-on-unavailable-fragments'
    else
        printf '%s\n' '                                    --abort-on-unavailable-fragments (example)'
    fi
    if [[ ${MOCK_YTDLP_MISSING_AUDIO_QUALITY:-0} != 1 ]]; then
        printf '%s\n' '--audio-quality QUALITY'
    else
        printf '%s\n' '                                    --audio-quality 0'
    fi
    exit 0
fi

: "${MOCK_ARG_LOG:?}"
: "${MOCK_PLAN_ARG_LOG:?}"
: "${MOCK_POST_CALL_LOG:?}"
: "${MOCK_PLAN_CALL_LOG:?}"

# Observe the producer's actual record before the engine can normalize or
# discard it. Never copy a path supplied by the engine into a diagnostic.
witness_result_input() {
    local status=0
    cmp -s -- "${MOCK_POST_CALL_LOG}.expected" "$1" || status=$?
    # The parent requires the receipt even for a failed download. An observer
    # error must not replace the producer's intended exit status.
    printf '%s\n' "${status}" >>"${MOCK_POST_CALL_LOG}.comparison" || :
}

if [[ -n ${MOCK_OUTPUT_DIR:-} ]]; then
    output_previous=''
    for output_argument in "$@"; do
        if [[ ${output_previous} == --output ]]; then
            effective_template=${output_argument%/*}
            # The engine emits this constant template for a literal dollar in a directory.
            literal_dollar_template='%(id&$|$)s'
            effective_template=${effective_template//"${literal_dollar_template}"/'$'}
            export MOCK_OUTPUT_DIR=${effective_template//%%/%}
            break
        fi
        output_previous=${output_argument}
    done
fi

dump_single_json=false
isolated_transfer=false
for argument in "$@"; do
    case ${argument} in
    --dump-single-json) dump_single_json=true ;;
    --ffmpeg-location) isolated_transfer=true ;;
    *) ;;
    esac
done

if [[ ${dump_single_json} == true ]]; then
    printf 'call\n' >>"${MOCK_PLAN_CALL_LOG}"
    if [[ -n ${MOCK_PLAN_OUTCOMES:-} ]]; then
        trap '(printf "%s\n" "$?" >>"${MOCK_PLAN_OUTCOMES}/producer") || :' EXIT
    fi
    printf '%s\0' "$@" >"${MOCK_PLAN_ARG_LOG}"
else
    if [[ ${isolated_transfer} == true ]]; then
        printf 'isolated\n' >>"${MOCK_POST_CALL_LOG}"
        printf '%s\0' "$@" >"${MOCK_ARG_LOG}.isolated"
    else
        printf 'call\n' >>"${MOCK_POST_CALL_LOG}"
    fi
    if (($#)); then
        printf '%s\0' "$@"
    fi >"${MOCK_ARG_LOG}"
    # Only the HLS CLI caller passes this private pair of POST logs.
    if builtin test "${MOCK_ARG_LOG}" = "${MOCK_POST_CALL_LOG}.hls-cli/arguments.nul"; then
        # The engine exports its admitted, still-live transaction as TMPDIR.
        [[ -d ${TMPDIR} && ! -L ${TMPDIR} && -f ${TMPDIR}/transfer-plan.json \
            && ! -L ${TMPDIR}/transfer-plan.json && -s ${TMPDIR}/transfer-plan.json ]] || exit 65
        printf '%s\0' "${TMPDIR}" >>"${MOCK_POST_CALL_LOG}.hls-cli/transactions.nul" || exit 74
    fi
fi

batch_file=''
batch_previous=''
for argument in "$@"; do
    if [[ ${batch_previous} == '--batch-file' ]]; then
        batch_file=${argument}
        batch_previous=''
        continue
    fi
    if [[ ${argument} == '--batch-file' ]]; then
        batch_previous='--batch-file'
    fi
done
plan_url_seen_log=''
if [[ ${dump_single_json} == true ]]; then
    plan_url_seen_log=${MOCK_PLAN_URL_SEEN_LOG:-}
fi
batch_url=''
if [[ -n ${batch_file} && (-n ${MOCK_URL_SEEN_LOG:-} || -n ${plan_url_seen_log}) ]]; then
    IFS= read -r batch_url <"${batch_file}"
    if [[ -n ${MOCK_URL_SEEN_LOG:-} ]]; then
        printf '%s\n' "${batch_url}" >"${MOCK_URL_SEEN_LOG}"
    fi
fi
if [[ -n ${plan_url_seen_log} ]]; then
    # Record every PLAN input, including a missing batch as an empty line.
    printf '%s\n' "${batch_url}" >>"${plan_url_seen_log}"
fi

plan_youtube_hls=false
youtube_hls_source_ext=${MOCK_YOUTUBE_HLS_SOURCE_EXT:-mp4}
case ${youtube_hls_source_ext} in
    mp4 | mkv) ;;
    *)
        (printf 'Invalid mock YouTube HLS source extension: %s\n' \
            "${youtube_hls_source_ext}" >&2) || :
        exit 64
        ;;
esac

for argument in "$@"; do
    case ${argument} in
        --dump-single-json)
            dump_single_json=true
            ;;
        --cookies-from-browser)
            plan_youtube_hls=true
            ;;
        *)
            ;;
    esac
done

if [[ ${dump_single_json} == true ]]; then
    if [[ ${MOCK_PLAN_EXIT_STATUS:-0} != 0 ]]; then
        if [[ ${MOCK_FORBIDDEN_EXTERNAL_ERROR:-0} == 1 ]]; then
            forbidden_source_name=$(printf '\170\150\141\155\163\164\145\162')
            (printf 'Simulated %s extractor failure.\n' \
                "${forbidden_source_name}" >&2) || :
        fi
        (printf 'Simulated yt-dlp planning failure.\n' >&2) || :
        exit "${MOCK_PLAN_EXIT_STATUS}"
    fi

    if [[ ${plan_youtube_hls} == true ]]; then
        plan_filename="${MOCK_OUTPUT_DIR}/${MOCK_MEDIA_BASENAME:-Mock media [abc123]}.${youtube_hls_source_ext}"
        plan_protocol='m3u8_native'
        plan_url='https://example.invalid/mock-manifest.m3u8'
        plan_ext=${youtube_hls_source_ext}
    else
        plan_filename="${MOCK_OUTPUT_DIR}/${MOCK_MEDIA_BASENAME:-Mock media [abc123]}.webm"
        plan_protocol='http'
        plan_url='https://example.invalid/mock-media.webm'
        plan_ext='webm'
    fi

    if [[ -n ${MOCK_PLAN_PROTOCOL:-} ]]; then
        plan_protocol=${MOCK_PLAN_PROTOCOL}
    fi

    if [[ ${MOCK_NETWORK_PERMISSIONS:-0} == 1 ]]; then
        python3 -I -B "${MOCK_NETWORK_CHECK:?}" plan \
            "${plan_filename}" "${plan_ext}" "${plan_protocol}" "$@"
        exit 0
    fi

    # Keep the injectable is_live JSON token verbatim. Encode each media string.
    MOCK_PLAN_FILENAME=${plan_filename} MOCK_PLAN_EXTENSION=${plan_ext} \
        MOCK_PLAN_PROTOCOL=${plan_protocol} MOCK_PLAN_MEDIA_URL=${plan_url} \
        MOCK_PLAN_IS_LIVE=${MOCK_PLAN_IS_LIVE:-false} python3 -I -B - <<'PY_MOCK_YTDLP_PLAN'
import json
import os
import sys

download = {
    "filename": os.environ["MOCK_PLAN_FILENAME"],
    "format_id": "mock",
    "ext": os.environ["MOCK_PLAN_EXTENSION"],
    "protocol": os.environ["MOCK_PLAN_PROTOCOL"],
    "url": os.environ["MOCK_PLAN_MEDIA_URL"],
    "http_headers": {"User-Agent": "mock-agent"},
}
downloads = json.dumps([download], ensure_ascii=True, separators=(",", ":")).encode("ascii")
sys.stdout.buffer.write(b'{"is_live":' + os.environb[b"MOCK_PLAN_IS_LIVE"]
                        + b',"requested_downloads":' + downloads + b'}\n')
PY_MOCK_YTDLP_PLAN

    exit 0
fi

wait_for_marker() {
    local marker=$1
    local label=$2
    local attempt

    for ((attempt = 0; attempt < 100; attempt++)); do
        if [[ -f ${marker} ]]; then
            return 0
        fi
        sleep 0.1
    done

    (printf 'Timed out waiting for %s marker: %s\n' \
        "${label}" "${marker}" >&2) || :
    exit 66
}

if [[ ${MOCK_NETWORK_PERMISSIONS:-0} == 1 ]]; then
    network_phase=native
    [[ ${isolated_transfer} != true ]] || network_phase=isolated
    python3 -I -B "${MOCK_NETWORK_CHECK:?}" "${network_phase}" "$@"
fi

progress_ready_marker=''
postprocess_ready_marker=''
if [[ -n ${MOCK_PROGRESS_CAPTURE:-} ]]; then
    progress_ready_marker="${MOCK_PROGRESS_CAPTURE}.progress-ready"
    postprocess_ready_marker="${MOCK_PROGRESS_CAPTURE}.postprocess-ready"
    rm -f -- "${progress_ready_marker}" "${postprocess_ready_marker}"
fi

result_file=''
youtube_hls_mode=false
no_overwrites=false
no_post_overwrites=false
skip_download=false
transfer_plan=''
previous=''
for argument in "$@"; do
    case ${argument} in
    --no-overwrites) no_overwrites=true ;;
    --no-post-overwrites) no_post_overwrites=true ;;
    --skip-download) skip_download=true ;;
    *) ;;
    esac
    if [[ ${previous} == '--load-info-json' ]]; then
        transfer_plan=${argument}
        previous=''
        continue
    fi
    if [[ ${argument} == '--cookies-from-browser' ]]; then
        youtube_hls_mode=true
    fi
    if [[ ${previous} == '--print-to-file' ]]; then
        previous='print-template'
        continue
    fi
    if [[ ${previous} == 'print-template' ]]; then
        result_file=${argument//%%/%}
        previous=''
        continue
    fi
    case ${argument} in
    --print-to-file | --load-info-json) previous=${argument} ;;
    *) ;;
    esac
done

# Direct aria2 replay already has its native input. A frozen native plan also
# uses --load-info-json, but still performs its transfer and emits progress.
if [[ -f ${MOCK_OUTPUT_DIR}/${MOCK_MEDIA_BASENAME:-Mock media [abc123]}.webm ]]; then
    skip_download=true
fi
# HLS must arrive through an earlier pass that could not find FFmpeg. The
# media pass then processes that local file and never transfers it again.
isolated_media=''
if [[ -n ${transfer_plan} ]] && grep -Eq '"protocol": ?"m3u8' -- "${transfer_plan}"; then
    isolated_media="${MOCK_OUTPUT_DIR}/${MOCK_MEDIA_BASENAME:-Mock media [abc123]}"
    if [[ ${youtube_hls_mode} == true ]]; then
        isolated_media+=".${youtube_hls_source_ext}"
    else
        isolated_media+='.webm'
    fi
    if [[ ${isolated_transfer} == true ]]; then
        skip_download=false
    elif [[ -f ${isolated_media} ]]; then
        skip_download=true
    else
        (printf 'The media pass started without its isolated transfer.\n' >&2) || :
        exit 67
    fi
elif [[ ${isolated_transfer} == true ]]; then
    (printf 'FFmpeg was hidden from a transfer that never needs it.\n' >&2) || :
    exit 67
fi
if [[ ${skip_download} != true ]]; then
    if [[ ${MOCK_ARIA_NO_PERCENT:-0} == 1 ]]; then
        printf '\r[#a1b2c3 4.0MiB/0B CN:8 DL:1.00MiB]\r'
    elif [[ ${MOCK_ARIA_ONLY:-0} == 1 ]]; then
        printf '\r[#a1b2c3 4.0MiB/10.0MiB(40%%) CN:8 DL:1.00MiB ETA:6s]\r'
    else
        printf 'YTDLP_PROGRESS|downloading| 12.5%%|1.00MiB/s|00:07\n'
    fi

    if [[ -n ${progress_ready_marker} ]]; then
        wait_for_marker "${progress_ready_marker}" 'initial progress'
    fi
fi

if [[ ${MOCK_LONG_DOWNLOAD:-0} == 1 ]]; then
    # A single process installs its handlers before either startup jitter or
    # readiness publication, so a signal cannot terminate an interrupted Bash
    # child before the fixture records delivery.
    exec python3 -c '
import signal
import sys
import time

termination_marker = sys.argv[1]
started_marker = sys.argv[2]
startup_delay = float(sys.argv[3])


def terminate(signal_number, _frame):
    if termination_marker:
        with open(termination_marker, "w", encoding="utf-8") as marker:
            marker.write(signal.Signals(signal_number).name.removeprefix("SIG"))
    raise SystemExit(128 + signal_number)


signal.signal(signal.SIGTERM, terminate)
signal.signal(signal.SIGINT, terminate)
time.sleep(startup_delay)
if started_marker:
    with open(started_marker, "w", encoding="utf-8") as marker:
        marker.write("started")
while True:
    signal.pause()
' "${MOCK_TERMINATION_MARKER:-}" \
        "${MOCK_STARTED_MARKER:-}" \
        "${MOCK_WORKER_START_JITTER_SECONDS:-0}"
fi

if [[ ${MOCK_EXIT_WITH_LIVE_DESCENDANT:-0} == 1 ]]; then
    # Keep this fixture single-process so its published PID/start time covers
    # the complete resistant descendant rather than an untracked wait child.
    python3 -c '
import os
import signal
import sys

started_marker = sys.argv[1]
termination_marker = sys.argv[2]
term_marker = sys.argv[3]
resist_term = sys.argv[4] == "1"


def write_marker(path, value):
    if path:
        with open(path, "w", encoding="utf-8") as marker:
            marker.write(value)


def terminate(signal_number, _frame):
    write_marker(termination_marker, "terminated")
    raise SystemExit(128 + signal_number)


def observe_term(_signal_number, _frame):
    write_marker(term_marker, "received")


signal.signal(signal.SIGHUP, signal.SIG_IGN)
signal.signal(signal.SIGINT, signal.SIG_IGN)
signal.signal(signal.SIGTERM, observe_term if resist_term else terminate)
# The reader treats existence as readiness. Publish only the closed PID record
# in the private fixture directory, which also owns any interrupted write.
pending = started_marker + ".pending"
with open(pending, "x", encoding="ascii") as stream:
    stream.write(f"{os.getpid()}\n")
os.replace(pending, started_marker)
while True:
    signal.pause()
' "${MOCK_DESCENDANT_STARTED_MARKER:?}" \
        "${MOCK_DESCENDANT_TERMINATION_MARKER:-}" \
        "${MOCK_DESCENDANT_TERM_MARKER:-}" \
        "${MOCK_DESCENDANT_IGNORE_TERM:-0}" \
        </dev/null >/dev/null 2>&1 &
    exit "${MOCK_DESCENDANT_PARENT_STATUS:-23}"
fi

if [[ ${skip_download} != true ]]; then
    if [[ -z ${progress_ready_marker} ]]; then
        # Scenarios that must observe intermediate progress synchronize through
        # explicit marker files. Other scenarios need only a minimal scheduling
        # window; a production-sized polling delay adds no coverage here.
        sleep 0.05
    fi

    if [[ ${MOCK_ARIA_NO_PERCENT:-0} == 1 ]]; then
        printf '\r[#a1b2c3 10.0MiB/0B CN:1 DL:2.00MiB]\r'
    elif [[ ${MOCK_ARIA_ONLY:-0} == 1 ]]; then
        printf '\r[#a1b2c3 10.0MiB/10.0MiB(100%%) CN:1 DL:2.00MiB ETA:0s]\r'
    else
        printf 'YTDLP_PROGRESS|downloading|100.0%%|2.00MiB/s|00:00\n'
    fi
fi

if [[ ${isolated_transfer} == true ]]; then
    if [[ ${MOCK_ISOLATED_EXIT_STATUS:-0} != 0 ]]; then
        (printf 'ERROR: m3u8 download detected but ffmpeg could not be found. Please install\n' >&2) || :
        exit "${MOCK_ISOLATED_EXIT_STATUS}"
    fi
    if [[ -e ${isolated_media} ]]; then
        (printf 'Simulated refusal to overwrite an existing final media file.\n' >&2) || :
        exit 1
    fi
    # A transfer failure belongs here. A failure after a result record can
    # only come from the media pass, which owns that record.
    if [[ ${MOCK_YTDLP_EXIT_STATUS:-0} == 0 || ${MOCK_WRITE_RESULT_BEFORE_FAILURE:-0} == 1 ]]; then
        printf '%s\n' 'mock media payload' >"${isolated_media}"
        exit 0
    fi
fi

printf 'YTDLP_POSTPROCESS|processing|FFmpegExtractAudio\n'
if [[ -n ${postprocess_ready_marker} ]]; then
    wait_for_marker "${postprocess_ready_marker}" 'post-processing progress'
elif [[ ${MOCK_LATE_PROGRESS:-0} == 1 ]]; then
    sleep 0.8
fi

if [[ ${MOCK_LATE_PROGRESS:-0} == 1 ]]; then
    late_event_record=/dev/null
    if [[ -n ${MOCK_PROGRESS_CAPTURE:-} ]]; then
        late_event_record="${MOCK_PROGRESS_CAPTURE}.late-event"
    fi
    printf 'YTDLP_PROGRESS|downloading| 12.0%%|512.00KiB/s|00:09\n' \
        | tee -- "${late_event_record}"
    sleep 0.05
elif [[ -z ${postprocess_ready_marker} ]]; then
    sleep 0.05
fi

if [[ ${youtube_hls_mode} == true ]]; then
    output_path="${MOCK_OUTPUT_DIR}/${MOCK_MEDIA_BASENAME:-Mock media [abc123]}.${youtube_hls_source_ext}"
    printf 'YTDLP_POSTPROCESS|started|FixupM3u8\n'
else
    output_path="${MOCK_OUTPUT_DIR}/${MOCK_MEDIA_BASENAME:-Mock media [abc123]}.webm"
fi
if [[ ${MOCK_RESULT_OUTSIDE_OUTPUT:-0} == 1 ]]; then
    output_path=${MOCK_OUTSIDE_RESULT_PATH:?}
fi
if [[ ${MOCK_YTDLP_EXIT_STATUS:-0} != 0 ]]; then
    if [[ ${MOCK_WRITE_RESULT_BEFORE_FAILURE:-0} == 1 && -n ${result_file} ]]; then
        printf '%s\n' "${output_path}" >> "${result_file}"
        witness_result_input "${result_file}"
    fi
    if [[ ${MOCK_BOUNDARY_LOG:-0} == 1 ]]; then
        boundary_padding=$(head -c 65536 -- /dev/zero | tr '\0' X)
        boundary_line="https://example.invalid/private?padding=${boundary_padding}BOUNDARY_SECRET"$'\n'
        trailer=$'https://example.invalid/private?token=COMPLETE_SECRET\nFINAL_MARKER\n'
        failure_line=$'Simulated yt-dlp failure.\n'
        filler_size=$((8388608 + 16384 \
            - ${#boundary_line} - ${#trailer} - ${#failure_line}))
        printf '%s' "${boundary_line}"
        head -c "${filler_size}" -- /dev/zero | tr '\0' Y
        printf '%s' "${trailer}"
    fi
    if [[ ${MOCK_FAILURE_DIAGNOSTIC_URL:-0} == 1 ]]; then
        printf '%s\n' \
            'https://example.invalid/private?token=UNSANITIZED_DIAGNOSTIC_SECRET'
    fi
    if [[ ${MOCK_PRIVATE_YTDLP_DIAGNOSTIC:-0} == 1 ]]; then
        (printf '%s\n' \
            'ERROR: [generic] GUI_PRIVATE_GENERIC: unexpected diagnostic' \
            'ERROR: Unsupported URL: https://example.invalid/?token=GUI_PRIVATE_URL&key=GUI_PRIVATE_KEY' \
            'ERROR: HTTP Error 403: GUI_PRIVATE_REASON' >&2) || :
    fi
    (printf 'Simulated yt-dlp failure.\n' >&2) || :
    exit "${MOCK_YTDLP_EXIT_STATUS}"
fi

if [[ ${MOCK_ENFORCE_NO_OVERWRITE:-0} == 1 && -z ${isolated_media} && -e ${output_path} ]]; then
    if [[ ${no_overwrites} != true || ${no_post_overwrites} != true ]]; then
        (printf 'The wrapper omitted an explicit no-overwrite policy.\n' >&2) || :
        : >"${output_path}"
        exit 68
    fi
    (printf 'Simulated refusal to overwrite an existing final media file.\n' >&2) || :
    exit 1
fi
if [[ ${MOCK_RESULT_TARGET_MISSING:-0} == 1 ]]; then
    # With the private aria2 pipeline, the direct-transfer component has
    # already been committed before yt-dlp POST starts. Remove it explicitly
    # to simulate a result path whose target disappeared before final
    # validation.
    rm -f -- "${output_path}"
else
    printf '%s\n' 'mock media payload' >"${output_path}"
    if [[ -n ${MOCK_YTDLP_RETAINED_SOURCE:-} ]]; then
        "${REAL_LN:?}" -PT -- "${output_path}" "${MOCK_YTDLP_RETAINED_SOURCE}" || exit 70
    fi
fi
if [[ ${MOCK_REPLACE_RESULT_RECORD_AFTER_WRITE:-0} == 1 && ${MOCK_SKIP_RESULT_FILE:-0} != 1 ]]; then
    # Only the two record fixtures may exchange an authenticated engine inode.
    # No path reported by yt-dlp is authority to mutate outside the mock root.
    python3 -IB - "${result_file}" "${output_path}" <<'PY_MOCK_RECORD' || exit 70
"""Exchange one authenticated result record inside the private mock directory."""
from contextlib import ExitStack
import os
import re
import stat
import sys


def require(condition):
    """Reject an ambiguous exchange without printing private paths."""
    if not condition:
        raise SystemExit("Unsafe mock result-record exchange.")


def identity(info):
    """Match the device and inode pair pinned by the parent shell."""
    return f"{info.st_dev}:{info.st_ino}"


record, output = sys.argv[1:]
root = os.environ["YTDLP_ARIA2_MOCK_PROCESS_TOKEN"]
source = os.environ["MOCK_RECORD_SOURCE"]
require(re.fullmatch(r"/proc/[1-9][0-9]*/fd/[0-9]+", record))
role = re.fullmatch(r"mock-(result|path)\.[A-Za-z0-9]{8}", source)
if role is None:
    raise SystemExit("Unknown mock record kind.")
parent, name = os.path.split(os.readlink(record))
pattern = re.compile(rf"\.yt-dlp-{role[1]}\.[A-Za-z0-9]{{8}}")
require(pattern.fullmatch(name))
with ExitStack() as stack:
    def directory(component, parent_fd=None):
        """Retain a private directory until the exchange completes."""
        fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
        return fd

    base = directory(root)
    require(identity(os.fstat(base)) == os.environ["MOCK_RECORD_ROOT_ID"])
    target = base
    if role[1] == "path":
        leaf = f"yt-dlp-aria2-downloader-{os.geteuid()}"
        session = os.path.basename(parent)
        require(re.fullmatch(r"\.yt-dlp-aria2\.[A-Za-z0-9]{8}", session))
        require(parent == os.environ["TMPDIR"] == os.path.join(root, "runtime", leaf, session))
        target = directory(session, directory(leaf, directory("runtime", base)))
    else:
        require(parent == root)
    require([entry for entry in os.listdir(target) if pattern.fullmatch(entry)] == [name])
    replacement = os.stat(source, dir_fd=base, follow_symlinks=False)
    original = os.stat(name, dir_fd=target, follow_symlinks=False)
    for entry in (replacement, original):
        require(stat.S_ISREG(entry.st_mode) and entry.st_uid == os.geteuid())
        require(entry.st_nlink == 1 and stat.S_IMODE(entry.st_mode) == 0o600)
    require(identity(replacement) == os.environ["MOCK_RECORD_SOURCE_ID"])
    require(original.st_size == 0 and os.path.samestat(original, os.stat(record)))
    record_fd = os.open(record, os.O_APPEND | os.O_WRONLY | os.O_NONBLOCK)
    stack.callback(os.close, record_fd)
    with os.fdopen(record_fd, "ab", closefd=False) as stream:
        require(os.path.samestat(original, os.fstat(stream.fileno())))
        if os.environ.get("MOCK_PREPEND_STALE_RESULT") == "1":
            stream.write(os.fsencode(os.environ["MOCK_OUTPUT_DIR"]) + b"/stale-result.webm\n")
        stream.write(os.fsencode(output) + b"\n")
    require(os.path.samestat(original, os.stat(name, dir_fd=target, follow_symlinks=False)))
    require(os.path.samestat(replacement, os.stat(source, dir_fd=base, follow_symlinks=False)))
    os.replace(source, name, src_dir_fd=base, dst_dir_fd=target)
PY_MOCK_RECORD
elif [[ -n ${result_file} && ${MOCK_SKIP_RESULT_FILE:-0} != 1 ]]; then
    if [[ ${MOCK_PREPEND_STALE_RESULT:-0} == 1 ]]; then
        printf '%s\n' "${MOCK_OUTPUT_DIR}/stale-result.webm" >>"${result_file}"
    fi
    printf '%s\n' "${output_path}" >>"${result_file}"
    if [[ ${MOCK_PREPEND_STALE_RESULT:-0} == 1 ]]; then
        witness_result_input "${result_file}"
    fi
fi
EOF_YTDLP
    chmod +x "${MOCK_BIN}/yt-dlp"

    cat >"${MOCK_BIN}/aria2c" <<'EOF_ARIA2'
#!/usr/bin/env bash
set -euo pipefail

case ${1:-} in
--version)
    [[ ${LC_ALL:-} == C ]] || { (printf 'aria2 versión localizada\n') || :; exit 65; }
    printf 'aria2 version %s\n' "${MOCK_ARIA2_VERSION:-1.37.0}"
    if [[ -n ${MOCK_ARIA2_TLS_LIBRARY:-} ]]; then
        printf 'Libraries: %s\n' "${MOCK_ARIA2_TLS_LIBRARY}"
    fi
    ;;
--help=#all)
    [[ ${LC_ALL:-} == C ]] || { (printf 'ayuda aria2 localizada\n') || :; exit 65; }
    printf '%s\n' \
        '--file-allocation=<METHOD>' \
        '--no-conf[=true|false]' \
        '-i, --input-file=FILE' \
        '-d, --dir=DIR' \
        '--load-cookies=FILE' \
        '--allow-overwrite[=true|false]' \
        '--auto-file-renaming[=true|false]'
    printf '%s\n' '-j, --max-concurrent-downloads=<N>'
    if [[ ${MOCK_ARIA2_NO_NETRC_UNAVAILABLE:-0} != 1 ]]; then
        printf '%s\n' '-n, --no-netrc[=true|false]'
    fi
    printf '%s\n' \
        '--enable-color[=true|false]' \
        '--truncate-console-readout[=true|false]' \
        '--summary-interval=<SEC>' \
        '--show-console-readout[=true|false]'
    if [[ ${MOCK_ARIA2_DESCRIPTION_ONLY:-0} == 1 ]]; then
        printf '%s\n' 'Description mentioning --stderr without defining it.'
    else
        printf '%s\n' '--stderr[=true|false]'
    fi
    ;;
*)
    : "${MOCK_ARIA2_ARG_LOG:?}"
    printf '%s\0' "$@" >"${MOCK_ARIA2_ARG_LOG}"

    if [[ ${MOCK_ARIA2_INVALID_UTF8_DIAGNOSTIC:-0} == 1 ]]; then
        # A broken diagnostic sink must not mask an injected producer failure.
        # Without a pending failure, a lost diagnostic remains fatal.
        (printf 'Malformed diagnostic URL: https://secret.example/\377private-suffix-token\n' >&2) \
            || [[ ${MOCK_ARIA2_EXIT_STATUS:-0} != 0 ]]
        for scheme in http https HTTP HTTPS hTtP hTtPs; do
            (printf 'Scheme diagnostic %s: %s://secret.example/Token_%s_CaseSensitive\n' \
                "${scheme}" "${scheme}" "${scheme}" >&2) \
                || [[ ${MOCK_ARIA2_EXIT_STATUS:-0} != 0 ]]
        done
    fi

    if [[ ${MOCK_ARIA2_EXIT_STATUS:-0} != 0 ]]; then
        (printf '%s\n' \
            'Simulated aria2 failure for https://secret.example/private.' >&2) || :
        exit "${MOCK_ARIA2_EXIT_STATUS}"
    fi

    input_file=''
    download_dir=''
    cookie_file=''

    for argument in "$@"; do
        case ${argument} in
            --input-file=*)
                input_file=${argument#*=}
                ;;
            --dir=*)
                download_dir=${argument#*=}
                ;;
            --load-cookies=*)
                cookie_file=${argument#*=}
                ;;
            *)
                ;;
        esac
    done

    if [[ -z ${input_file} ]]; then
        (printf 'Unexpected aria2c mock invocation: missing input file.\n' >&2) || :
        exit 64
    fi
    input_directory=${input_file%/*}
    [[ ${input_directory} != "${input_file}" ]] || input_directory=.
    # The private downloader passes the transaction's physical mode-0600 jar,
    # including for a plan with no cookies. An empty option cannot exercise it.
    if [[ ! -f ${cookie_file} || -L ${cookie_file} || -L ${input_directory}/cookies.txt ||
        ! ${cookie_file} -ef ${input_directory}/cookies.txt ]]; then
        (printf 'Missing or unsafe private aria2 cookie file.\n' >&2) || :
        exit 69
    fi
    cookie_mode=$(stat -c '%a' -- "${cookie_file}") || exit 69
    if [[ ${cookie_mode} != 600 ]]; then
        (printf 'Unsafe private aria2 cookie-file mode: %s\n' "${cookie_mode}" >&2) || :
        exit 69
    fi

    if [[ -z ${download_dir} ]]; then
        (printf 'Unexpected aria2c mock invocation: missing download directory.\n' >&2) || :
        exit 64
    fi

    if [[ ${MOCK_NETWORK_PERMISSIONS:-0} == 1 ]]; then
        python3 -I -B "${MOCK_NETWORK_CHECK:?}" aria2 "$@"
    fi

    if [[ ${MOCK_ARIA_NO_PERCENT:-0} == 1 ]]; then
        printf '\r[#a1b2c3 4.0MiB/0B CN:8 DL:1.00MiB]\r'
    else
        printf '\r[#a1b2c3 4.0MiB/10.0MiB(40%%) CN:8 DL:1.00MiB ETA:6s]\r'
    fi

    # Keep the intermediate aria2 state observable until the GUI progress
    # monitor has consumed it. Restrict this synchronization to scenarios
    # explicitly exercising aria2 progress so native/yt-dlp progress tests
    # cannot deadlock here.
    if [[ -n ${MOCK_PROGRESS_CAPTURE:-} &&
        (${MOCK_ARIA_ONLY:-0} == 1 || ${MOCK_ARIA_NO_PERCENT:-0} == 1) ]]; then
        progress_ready_marker="${MOCK_PROGRESS_CAPTURE}.progress-ready"
        progress_seen=false

        for ((attempt = 0; attempt < 100; attempt++)); do
            if [[ -f ${progress_ready_marker} ]]; then
                progress_seen=true
                break
            fi
            sleep 0.1
        done

        if [[ ${progress_seen} != true ]]; then
            (printf 'Timed out waiting for aria2 progress marker: %s\n' \
                "${progress_ready_marker}" >&2) || :
            exit 66
        fi
    fi

    if [[ ${MOCK_LONG_DOWNLOAD:-0} == 1 ]]; then
        sleep "${MOCK_WORKER_START_JITTER_SECONDS:-0}"
        # Publish readiness only after the long-running process has installed
        # its handlers. A Bash trap at the head of a pipeline can otherwise
        # exit from an interrupted child without running the trap body.
        exec python3 -c '
"""Record delivery to the blocking aria2 double after handler installation."""

import signal
import sys
import time

termination_marker = sys.argv[1]
started_marker = sys.argv[2]
signal_diagnostic = sys.argv[3] == "1"


def terminate(signal_number, _frame):
    """Preserve the diagnostic handoff and identify the received signal."""
    if signal_diagnostic:
        # Let an unprotected filter receive the group signal before writing.
        # A successful marker proves that the diagnostic pipe stayed open.
        time.sleep(0.1)
        sys.stdout.buffer.write(
            b"Final aria2 diagnostic: https://secret.example/cancel-token\n"
        )
        sys.stdout.buffer.flush()
    if termination_marker:
        with open(termination_marker, "w", encoding="utf-8") as receipt:
            receipt.write(signal.Signals(signal_number).name.removeprefix("SIG"))
    raise SystemExit(128 + signal_number)


signal.signal(signal.SIGTERM, terminate)
signal.signal(signal.SIGINT, terminate)
if sys.argv[4] == "1":
    signal.signal(signal.SIGHUP, terminate)
if started_marker:
    with open(started_marker, "w", encoding="utf-8") as marker:
        marker.write("started")
while True:
    signal.pause()
' "${MOCK_TERMINATION_MARKER:-}" "${MOCK_STARTED_MARKER:-}" \
            "${MOCK_ARIA2_SIGNAL_DIAGNOSTIC:-0}" "${MOCK_NETWORK_PERMISSIONS:-0}"
    fi

    while IFS= read -r input_line || [[ -n ${input_line} ]]; do
        case ${input_line} in
            '  out='*)
                output_name=${input_line#'  out='}
                printf '%s\n' 'mock aria2 media payload' \
                    >"${download_dir}/${output_name}"
                ;;
            *)
                ;;
        esac
    done <"${input_file}"

    # Preserve the specific generation before its name is published by mv.
    pin_aria2_replacement() {
        [[ -n ${MOCK_ARIA2_REPLACEMENT_IDENTITIES:-} ]] || return 0
        if ! ln -PT -- "$1" "${MOCK_ARIA2_REPLACEMENT_IDENTITIES}.$2" 2>/dev/null; then
            (printf '%s\n' 'Cannot hold the private aria2 replacement.' >&2) || :
            return 74
        fi
    }

    replaced_files=()
    if [[ ${MOCK_REPLACE_ARIA2_INPUT_BEFORE_EXIT:-0} == 1 ]]; then
        input_replacement="${input_file}.replacement"
        printf '%s\n' 'foreign aria2 input replacement' \
            >"${input_replacement}"
        chmod 600 -- "${input_replacement}"
        pin_aria2_replacement "${input_replacement}" aria2.input
        mv -Tf -- "${input_replacement}" "${input_file}"
        replaced_files+=("${input_file}")
    fi
    if [[ ${MOCK_REPLACE_ARIA2_MANIFEST_BEFORE_EXIT:-0} == 1 ]]; then
        manifest_path="${input_file%/*}/manifest.json"
        manifest_replacement="${manifest_path}.replacement"
        cp -- "${manifest_path}" "${manifest_replacement}"
        pin_aria2_replacement "${manifest_replacement}" manifest.json
        rm -f -- "${manifest_path}"
        mv -T -- "${manifest_replacement}" "${manifest_path}"
        chmod 600 -- "${manifest_path}"
        replaced_files+=("${manifest_path}")
    fi
    if [[ -n ${MOCK_ARIA2_REPLACEMENT_IDENTITIES:-} ]] && ((${#replaced_files[@]})); then
        # A failed stat may already have written a plausible first identity.
        if ! replacement_records=$(LC_ALL=C stat --printf='%d:%i\n' -- "${replaced_files[@]}" 2>/dev/null) \
            || ! mapfile -t replacement_ids <<<"${replacement_records}" \
            || ! printf '%s\0' "${replacement_ids[@]}" 2>/dev/null >>"${MOCK_ARIA2_REPLACEMENT_IDENTITIES}"; then
            (printf '%s\n' 'Cannot record the private aria2 replacement identity.' >&2) || :
            exit 74
        fi
    fi

    if [[ ${MOCK_ARIA_NO_PERCENT:-0} == 1 ]]; then
        printf '\r[#a1b2c3 10.0MiB/0B CN:1 DL:2.00MiB]\r'
    else
        printf '\r[#a1b2c3 10.0MiB/10.0MiB(100%%) CN:1 DL:2.00MiB ETA:0s]\r'
    fi
    ;;
esac
EOF_ARIA2
    chmod +x "${MOCK_BIN}/aria2c"

    cat >"${MOCK_BIN}/deno" <<'EOF_DENO'
#!/usr/bin/env bash
set -euo pipefail
if [[ -n ${MOCK_DENO_CONTROL_LOG:-} ]]; then
    # Managed callers must leave this log empty, including for unexpected calls.
    printf '%s\n' invoked >>"${MOCK_DENO_CONTROL_LOG}"
fi
shopt -u nocasematch
if (($# != 1)) || [[ $1 != --version ]]; then
    exit 64
fi
[[ ${LC_ALL:-} == C ]] || { (printf 'salida Deno localizada\n') || :; exit 65; }
# Only acknowledge a valid probe. Preserve the observed exit alongside
# the version emitted, since all unsupported versions share a diagnostic.
version=''
if [[ -n ${MOCK_DENO_PROBE_RECEIPT:-} ]]; then
    trap 'printf "%d:%s\n" "$?" "${version}" >>"${MOCK_DENO_PROBE_RECEIPT}" || :' EXIT
fi
if [[ ${MOCK_DENO_UNAVAILABLE:-0} == 1 ]]; then
    exit 127
fi
version=${MOCK_DENO_VERSION:-2.3.0}
printf 'deno %s (stable, release, x86_64-unknown-linux-gnu)\n' \
    "${version}"
printf 'v8 0.0.0\n'
printf 'typescript 0.0.0\n'
EOF_DENO
    chmod +x "${MOCK_BIN}/deno"

    cat >"${MOCK_BIN}/ffmpeg" <<'EOF_FFMPEG'
#!/usr/bin/env bash
set -euo pipefail

case ${1:-} in
-version | --version)
    printf 'ffmpeg mock version 1.0\n'
    exit 0
    ;;
esac

if [[ -n ${MOCK_FFMPEG_ARG_LOG:-} ]]; then
    printf '%s\0' "$@" >"${MOCK_FFMPEG_ARG_LOG}"
fi
if [[ ${MOCK_LONG_FFMPEG:-0} == 1 ]]; then
    trap 'printf TERM >"${MOCK_FFMPEG_TERMINATION_MARKER:?}" || :; exit 143' TERM
    trap 'printf INT >"${MOCK_FFMPEG_TERMINATION_MARKER:?}" || :; exit 130' INT
    sleep "${MOCK_FFMPEG_START_JITTER_SECONDS:-0}"
    if [[ -n ${MOCK_FFMPEG_STARTED_MARKER:-} ]]; then
        printf started >"${MOCK_FFMPEG_STARTED_MARKER}"
    fi
    while true; do
        sleep 0.1
    done
fi
if [[ ${MOCK_FFMPEG_EXIT_STATUS:-0} != 0 ]]; then
    (printf 'Simulated FFmpeg remux failure.\n' >&2) || :
    exit "${MOCK_FFMPEG_EXIT_STATUS}"
fi
output_path=${!#}
if [[ -z ${output_path} || ${output_path} != /* || ${output_path} == -* ]]; then
    (printf 'Invalid FFmpeg mock output path: %s\n' "${output_path}" >&2) || :
    exit 64
fi
output_parent=${output_path%/*}
[[ -d ${output_parent} ]] || {
    (printf 'FFmpeg mock output directory is absent: %s\n' "${output_parent}" >&2) || :
    exit 64
}
printf '%s\n' 'mock remuxed media payload' >"${output_path}"
if [[ ${MOCK_REPLACE_HLS_REMUX_AFTER_WRITE:-0} == 1 ]]; then
    rm -f -- "${output_path}"
    printf '%s\n' 'foreign HLS remux replacement' >"${output_path}"
    chmod 600 -- "${output_path}"
fi
EOF_FFMPEG
    chmod +x "${MOCK_BIN}/ffmpeg"

    cat >"${MOCK_BIN}/ffprobe" <<'EOF_FFPROBE'
#!/usr/bin/env bash
set -euo pipefail

shopt -u nocasematch
case ${1:-} in
-version)
    printf 'ffprobe mock version 1.0\n'
    exit 0
    ;;
esac

selector=''
entries=''
probe_format=''
interval=''
show_packets=false
media_path=''
probe_next=''
for argument in "$@"; do
    if [[ -n ${probe_next} ]]; then
        case ${probe_next} in
            -v | -loglevel)
                case ${argument} in
                    quiet | panic | fatal | error | warning | info | verbose | debug | trace \
                        | -8 | 0 | 8 | 16 | 24 | 32 | 40 | 48 | 56) ;;
                    *)
                        (printf '%s\n' 'Invalid FFprobe log level in mock probe.' >&2) || :
                        exit 1
                        ;;
                esac
                ;;
            -show_entries)
                [[ -z ${entries} && -n ${argument} ]] || {
                    (printf '%s\n' 'Expected one nonempty FFprobe section request.' >&2) || :
                    exit 64
                }
                entries=${argument}
                ;;
            -select_streams)
                if [[ -n ${selector} || ( ${argument} != V:0 && ${argument} != v:0 && ${argument} != a:0 ) ]]; then
                    (printf '%s\n' 'Expected one supported FFprobe stream selector.' >&2) || :
                    exit 64
                fi
                selector=${argument}
                ;;
            -of | -print_format)
                if [[ -n ${probe_format} || -z ${argument} ]]; then
                    (printf '%s\n' 'Expected one nonempty FFprobe output format.' >&2) || :
                    exit 64
                fi
                probe_format=${argument}
                ;;
            -read_intervals)
                if [[ -n ${interval} || ! ${argument} =~ ^[0123456789]+(\.[0123456789]+)?%9223372036854$ ]]; then
                    (printf '%s\n' 'Expected one decimal FFprobe interval with an explicit end past EOF.' >&2) || :
                    exit 64
                fi
                interval=${argument}
                ;;
        esac
        probe_next=''
        continue
    fi
    case ${argument} in
        -v | -loglevel | -show_entries | -select_streams | -of | -print_format | -read_intervals)
            probe_next=${argument}
            ;;
        -show_packets) show_packets=true ;;
        -*)
            (printf '%s\n' 'Unsupported option in mock FFprobe request.' >&2) || :
            exit 64
            ;;
        *)
            [[ -z ${media_path} && -n ${argument} ]] || {
                (printf '%s\n' 'Expected one mock FFprobe media input.' >&2) || :
                exit 64
            }
            media_path=${argument}
            ;;
    esac
done
if [[ -n ${probe_next} || -z ${entries} || -z ${media_path} ]]; then
    (printf '%s\n' 'Incomplete mock FFprobe request.' >&2) || :
    exit 64
fi

# Admit the complete probe before recording argv or swapping the owned media.
duration_probe=false
timeline_probe=false
summary_probe=false
tail_probe=false
case ${entries} in
    format=duration)
        duration_probe=true
        if [[ ${probe_format} != default=noprint_wrappers=1:nokey=1 ]]; then
            (printf '%s\n' 'Expected plain duration output for the mock FFprobe request.' >&2) || :
            exit 64
        fi
        ;;
    format=start_time,duration) timeline_probe=true ;;
    format=start_time,duration:stream=codec_type:stream_disposition=attached_pic) summary_probe=true ;;
    packet=pts_time,dts_time,duration_time)
        tail_probe=true
        if [[ ${show_packets} != true || -z ${interval} || ( ${selector} != V:0 && ${selector} != a:0 ) ]]; then
            (printf '%s\n' 'Expected packets from one selected media stream to EOF.' >&2) || :
            exit 64
        fi
        ;;
    stream=index)
        if [[ ${probe_format} != csv=p=0 || -z ${selector} ]]; then
            (printf '%s\n' 'Expected CSV indices for one selected stream.' >&2) || :
            exit 64
        fi
        ;;
    *)
        (printf '%s\n' 'Unsupported mock FFprobe section request.' >&2) || :
        exit 64
        ;;
esac
if [[ ${summary_probe} == true || ${timeline_probe} == true || ${tail_probe} == true ]]; then
    if [[ ${probe_format} != json ]]; then
        (printf '%s\n' 'Expected JSON output for the mock FFprobe section request.' >&2) || :
        exit 64
    fi
fi
if [[ ${tail_probe} == false && ( -n ${interval} || ${show_packets} == true ) ]] ||
    [[ ${entries} != stream=index && ${tail_probe} == false && -n ${selector} ]]; then
    (printf '%s\n' 'Unexpected packet or stream restriction in mock FFprobe request.' >&2) || :
    exit 64
fi

# Record the duration bytes actually delivered by the ordinary double. A receipt
# becomes complete only after both the probe and the write to its consumer succeed.
if [[ ${duration_probe} == true && -n ${MOCK_FFPROBE_DURATION_CAPTURE:-} &&
    ( ${MOCK_FFPROBE_MKV_DURATION_EMPTY:-0} != 1 || ${media_path} == *.mkv ) ]]; then
    reply=$(mktemp --tmpdir="${MOCK_FFPROBE_DURATION_CAPTURE}" 'reply.XXXXXXXX') || exit 70
    if [[ ${MOCK_FFPROBE_MKV_DURATION_EMPTY:-0} == 1 ]]; then
        # The temporary MKV name is chosen at run time by the engine.
        mapfile -d '' -t remux_args <"${MOCK_FFMPEG_ARG_LOG:?}" || exit 70
        ((${#remux_args[@]} > 0)) || exit 70
        expected_media=${remux_args[-1]}
    else
        expected_media=${MOCK_FFPROBE_DURATION_SOURCE:?}
    fi
    [[ -f ${media_path} && ! -L ${media_path} && ${media_path} -ef ${expected_media} ]] || exit 70
    probe_status=0
    delivery_status=0
    MOCK_FFPROBE_DURATION_CAPTURE='' "$0" "$@" >"${reply}" || probe_status=$?
    cat -- "${reply}" || delivery_status=$?
    ((probe_status == 0)) || exit "${probe_status}"
    ((delivery_status == 0)) || exit "${delivery_status}"
    "${REAL_MV:?}" -T -- "${reply}" "${reply}.ok" || exit 70
    exit 0
fi

if [[ ${MOCK_NETWORK_REPLACE_AT_PROBE:-0} != 0 && ${summary_probe} == true &&
    ! -e ${MOCK_NETWORK_MUTATION_MARKER:?} ]]; then
    mv -- "${media_path}" "${media_path}.before-swap"
    printf '%s\n' 'foreign media substituted during FFprobe' >"${media_path}"
    : >"${MOCK_NETWORK_MUTATION_MARKER}"
fi

# Preserve the pre-existing oracle: the generic argument log represents the
# structural stream probe, not the later VAL-001 timeline/tail probes.
if [[ -n ${MOCK_FFPROBE_ARG_LOG:-} &&
    ${timeline_probe} != true && ${tail_probe} != true ]]; then
    printf '%s\0' "$@" >"${MOCK_FFPROBE_ARG_LOG}"
fi

if [[ ${entries} == stream=index && ${MOCK_FFPROBE_COVER_ART_ONLY:-0} == 1 ]]; then
    case ${selector} in
        v:0 | a:0)
            printf '0\n'
            exit 0
            ;;
        V:0)
            exit 0
            ;;
        *) ;;
    esac
fi
if [[ ${entries} == stream=index && ${MOCK_FFPROBE_MISSING_AUDIO:-0} == 1 && ${selector} == 'a:0' ]]; then
    exit 0
fi
if [[ ${MOCK_FFPROBE_EXIT_STATUS:-0} != 0 ]]; then
    (printf 'Simulated FFprobe validation failure.\n' >&2) || :
    exit "${MOCK_FFPROBE_EXIT_STATUS}"
fi
if [[ ${summary_probe} == true && -n ${MOCK_FFPROBE_SUMMARY_IDENTITY_LOG:-} ]]; then
    # The audio scenario compares this probe's file with the published result.
    LC_ALL=C stat -L --printf='%d:%i\0' -- "${media_path}" \
        >>"${MOCK_FFPROBE_SUMMARY_IDENTITY_LOG}" || exit 70
fi

ffprobe_audio_mode=false
if [[ ${summary_probe} == true || ( ${selector} == V:0 && ${MOCK_FFPROBE_CONTENT_VIDEO:-0} != 1 ) ]]; then
    if [[ -f ${MOCK_ARG_LOG:-} ]]; then
        while IFS= read -r -d '' ffprobe_mode_argument; do
            if [[ ${ffprobe_mode_argument} == '--extract-audio' ]]; then
                ffprobe_audio_mode=true
                break
            fi
        done <"${MOCK_ARG_LOG}"
    fi
fi

if [[ ${summary_probe} == true ]]; then
    stream_json=''

    if [[ ${MOCK_FFPROBE_EMPTY:-0} != 1 ]]; then
        if [[ ${MOCK_FFPROBE_COVER_ART_ONLY:-0} == 1 ]]; then
            stream_json='{"codec_type":"video","disposition":{"attached_pic":1}}'
        elif [[ ${ffprobe_audio_mode} != true ||
            ${MOCK_FFPROBE_CONTENT_VIDEO:-0} == 1 ]]; then
            stream_json='{"codec_type":"video","disposition":{"attached_pic":0}}'
        fi

        if [[ ${MOCK_FFPROBE_MISSING_AUDIO:-0} != 1 ]]; then
            if [[ -n ${stream_json} ]]; then
                stream_json+=','
            fi
            stream_json+='{"codec_type":"audio","disposition":{"attached_pic":0}}'
        fi
    fi

    printf '{"streams":[%s],"format":{"start_time":"%s","duration":"%s"}}\n' \
        "${stream_json}" \
        "${MOCK_FFPROBE_START_TIME:-0.000000}" \
        "${MOCK_FFPROBE_TIMELINE_DURATION:-120.000000}"
    exit 0
fi
if [[ ${timeline_probe} == true ]]; then
    printf '{"format":{"start_time":"%s","duration":"%s"}}\n' \
        "${MOCK_FFPROBE_START_TIME:-0.000000}" \
        "${MOCK_FFPROBE_TIMELINE_DURATION:-120.000000}"
    exit 0
fi
if [[ ${tail_probe} == true ]]; then
    # FFprobe JSON retains an empty packet list for an absent selected stream.
    if [[ ${MOCK_FFPROBE_EMPTY:-0} == 1 ||
        ( ${selector} == a:0 && ${MOCK_FFPROBE_MISSING_AUDIO:-0} == 1 ) ||
        ( ${selector} == V:0 && ( ${MOCK_FFPROBE_COVER_ART_ONLY:-0} == 1 ||
            ( ${ffprobe_audio_mode} == true && ${MOCK_FFPROBE_CONTENT_VIDEO:-0} != 1 ) ) ) ]]; then
        printf '%s\n' '{"packets":[]}'
        exit 0
    fi
    tail_pts=${MOCK_FFPROBE_TAIL_PTS:-119.500000}
    tail_dts=${MOCK_FFPROBE_TAIL_DTS:-}
    tail_duration=${MOCK_FFPROBE_TAIL_DURATION:-0.500000}

    case ${selector} in
        V:0)
            tail_pts=${MOCK_FFPROBE_VIDEO_TAIL_PTS:-${tail_pts}}
            tail_dts=${MOCK_FFPROBE_VIDEO_TAIL_DTS:-${tail_dts}}
            tail_duration=${MOCK_FFPROBE_VIDEO_TAIL_DURATION:-${tail_duration}}
            ;;
        a:0)
            tail_pts=${MOCK_FFPROBE_AUDIO_TAIL_PTS:-${tail_pts}}
            tail_dts=${MOCK_FFPROBE_AUDIO_TAIL_DTS:-${tail_dts}}
            tail_duration=${MOCK_FFPROBE_AUDIO_TAIL_DURATION:-${tail_duration}}
            ;;
        *) ;;
    esac

    printf '{"packets":[{"pts_time":"%s","dts_time":"%s","duration_time":"%s"}]}\n' \
        "${tail_pts}" "${tail_dts:-${tail_pts}}" "${tail_duration}"
    exit 0
fi
if [[ ${duration_probe} == true ]]; then
    if [[ ${MOCK_FFPROBE_DURATION_EMPTY:-0} == 1 ]]; then
        exit 0
    fi
    if [[ ${MOCK_FFPROBE_MKV_DURATION_EMPTY:-0} == 1 &&
        ${media_path} == *.mkv ]]; then
        exit 0
    fi

    if [[ ${media_path} == *.mkv ]]; then
        printf '%s\n' "${MOCK_FFPROBE_MKV_DURATION:-120.000000}"
    else
        printf '%s\n' "${MOCK_FFPROBE_DURATION:-120.000000}"
    fi
    exit 0
fi
if [[ ${selector} == V:0 && ${MOCK_FFPROBE_CONTENT_VIDEO:-0} != 1 && ${ffprobe_audio_mode} == true ]]; then
    exit 0
fi

if [[ ${MOCK_FFPROBE_EMPTY:-0} != 1 ]]; then
    printf '0\n'
fi
EOF_FFPROBE
    chmod +x "${MOCK_BIN}/ffprobe"

    REAL_ENV=$(command -v env)
    REAL_LN=$(command -v ln)
    REAL_MV=$(command -v mv)
    REAL_SED=$(command -v sed)
    REAL_SETSID=$(command -v setsid)
    export REAL_ENV REAL_LN REAL_MV REAL_SED REAL_SETSID
    cat >"${MOCK_BIN}/env" <<'EOF_ENV'
#!/usr/bin/env bash
set -euo pipefail

if (($# >= 3)) \
    && [[ $1 == '--ignore-signal=HUP' &&
        $2 == '--ignore-signal=INT' &&
        $3 == '--ignore-signal=TERM' ]]; then
    exec "${REAL_ENV:?}" "$@"
fi

if (($# == 6)) \
    && [[ $1 == '--default-signal=HUP' &&
        $2 == '--default-signal=INT' &&
        $3 == '--default-signal=TERM' &&
        $4 == bash && $5 == -c && $6 == 'exit 0' ]]; then
    exec "${REAL_ENV:?}" "$@"
fi

if [[ -n ${MOCK_ENV_DELAY_MARKER:-} ]]; then
    : "${MOCK_ENV_CONTINUE_MARKER:?}"
    printf '%s\n' started >"${MOCK_ENV_DELAY_MARKER}"
    for ((attempt = 0; attempt < 100; attempt++)); do
        [[ -e ${MOCK_ENV_CONTINUE_MARKER} ]] && break
        sleep 0.1
    done
    [[ -e ${MOCK_ENV_CONTINUE_MARKER} ]] || exit 125
fi

exec "${REAL_ENV:?}" "$@"
EOF_ENV
    chmod +x "${MOCK_BIN}/env"

    cat >"${MOCK_BIN}/ln" <<'EOF_LN'
#!/usr/bin/env bash
set -euo pipefail

destination=${!#}
source_path=${@: -2:1}
remux_backup=''
if [[ ${source_path} == /proc/[1-9]*/fd/[0-9]* &&
    ${destination} == *.mkv && ! -e ${destination} ]]; then
    if [[ ${MOCK_HLS_PUBLISH_COLLISION:-0} == 1 ]]; then
        printf '%s\n' 'preserve racing MKV destination' >"${destination}"
    fi
    if [[ ${MOCK_REPLACE_HLS_REMUX_DURING_PUBLISH:-0} == 1 ]]; then
        remux_path=$(readlink -- "${source_path}")
        if [[ ${remux_path##*/} != .yt-dlp-remux.*.mkv ]]; then
            printf 'Unexpected HLS remux descriptor target: %s\n' \
                "${remux_path}" >&2
            exit 70
        fi
        remux_backup="${remux_path}.verified-backup"
        "${REAL_MV:?}" -T -- "${remux_path}" "${remux_backup}"
        printf '%s\n' 'foreign HLS publication replacement' >"${remux_path}"
        chmod 600 -- "${remux_path}"
    fi
fi
link_status=0
if [[ -n ${MOCK_HARDLINK_UNAVAILABLE_AT:-} &&
    ${destination} == "${MOCK_HARDLINK_UNAVAILABLE_AT}" &&
    $# == 4 && $1 == -LT && $2 == -- &&
    ${source_path} == /proc/[1-9]*/fd/[0-9]* ]]; then
    printf '%s\n' 'refused descriptor link' >>"${MOCK_HARDLINK_FAILURE_RECEIPT:?}"
    link_status=95
else
    "${REAL_LN:?}" "$@" || link_status=$?
fi
if ((link_status == 0)) && [[ -n ${remux_backup} ]]; then
    rm -f -- "${remux_backup}"
fi
if ((link_status == 0)) \
    && [[ ${MOCK_BLOCK_AFTER_RESULT_PUBLICATION:-0} == 1 &&
        ${source_path} == /proc/[1-9]*/fd/[0-9]* &&
        ${destination##*/} == result.txt ]]; then
    : "${MOCK_RESULT_PUBLICATION_MARKER:?}"
    printf '%s\n' published >"${MOCK_RESULT_PUBLICATION_MARKER}"
    trap 'exit 143' TERM INT
    while true; do
        sleep 0.1
    done
fi
exit "${link_status}"
EOF_LN
    chmod +x "${MOCK_BIN}/ln"

    cat >"${MOCK_BIN}/mv" <<'EOF_MV'
#!/usr/bin/env bash
set -euo pipefail

destination=${!#}
source_path=${@: -2:1}
if [[ (${destination} == */pgid || ${destination##*/} == .worker-pgid.*) &&
    ${MOCK_DELAY_PGID_PUBLISH:-0} == 1 ]]; then
    trap 'printf TERM >"${MOCK_PGID_DELAY_TERMINATION_MARKER:?}" || :; exit 143' TERM
    trap 'printf INT >"${MOCK_PGID_DELAY_TERMINATION_MARKER:?}" || :; exit 130' INT
    if [[ -n ${MOCK_PGID_DELAY_STARTED_MARKER:-} ]]; then
        # Both foreground-group readers consume the PID on first sight.
        # Bypass this double only for the private readiness record.
        pending_marker=$(mktemp -- "${MOCK_PGID_DELAY_STARTED_MARKER}.XXXXXXXX")
        printf '%s\n' "$$" >"${pending_marker}"
        "${REAL_MV:?}" -T -- "${pending_marker}" "${MOCK_PGID_DELAY_STARTED_MARKER}"
    fi
    if [[ -n ${MOCK_PGID_DELAY_CONTINUE_MARKER:-} ]]; then
        for ((attempt = 0; attempt < 100; attempt++)); do
            [[ -e ${MOCK_PGID_DELAY_CONTINUE_MARKER} ]] && break
            sleep 0.1
        done
        [[ -e ${MOCK_PGID_DELAY_CONTINUE_MARKER} ]] || exit 125
    else
        sleep "${MOCK_PGID_PUBLISH_DELAY_SECONDS:-6}"
    fi
fi
exec "${REAL_MV:?}" "$@"
EOF_MV
    chmod +x "${MOCK_BIN}/mv"

    cat >"${MOCK_BIN}/sed" <<'EOF_SED'
#!/usr/bin/env bash
set -euo pipefail

if [[ -n ${MOCK_SNAPSHOT_RECEIPT:-} && $# == 7 && ${LC_ALL:-} == C &&
    $1 == -E && $2 == -e && $3 == *'[REDACTED_URL]'* &&
    $4 == -e && $5 == *'[REDACTED_SOURCE]'* && $6 == -- &&
    ($7 == */log-snapshot.* || $7 == */log-truncated.*) ]]; then
    # Inspect the private bytes at the redactor, independently of what the
    # producer intended to write. Never copy their contents into the receipt.
    input_status=0
    python3 -IB - "$7" <<'PY_SNAPSHOT' || input_status=$?
"""Witness the private diagnostic input before the real or failing sed."""
from pathlib import Path
import os
import sys

source = Path(sys.argv[1])
LIMIT = 8 * 1024 * 1024


def snapshot(path: Path) -> bytes:
    """Read at most one byte past the permitted private window."""
    if path.is_symlink() or not path.is_file():
        raise SystemExit(2)
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 2)
    if len(data) > LIMIT + 1:
        raise SystemExit(2)
    return data


kind = os.environ.get("MOCK_SNAPSHOT_KIND")
if kind == "whitespace":
    valid = source.name.startswith("log-snapshot.") and snapshot(source) == b"  \n\t\n"
elif kind == "bounded":
    # The only non-blank byte must be lost to the final footer reservation.
    valid = (
        source.name.startswith("log-snapshot.")
        and snapshot(source) == b"X" + b" " * (LIMIT - 1)
    )
elif kind == "oversized":
    (raw,) = source.parent.glob("log-snapshot.*")
    MARKER = b"OVERSIZED_SINGLE_LINE_END"
    valid = (
        source.name.startswith("log-truncated.")
        and snapshot(raw) == b"Z" * (LIMIT + 1 - len(MARKER)) + MARKER
        and snapshot(source) == b""
    )
elif kind is not None:
    raise SystemExit(2)
elif os.environ.get("MOCK_SANITIZATION_FAILURE") == "1":
    URL = b"https://example.invalid/private?token=UNSANITIZED_DIAGNOSTIC_SECRET"
    valid = (
        source.name.startswith("log-snapshot.")
        and snapshot(source).split(b"\n")[:-1].count(URL) == 1
    )
else:
    # The first line must straddle the cut, not just exist somewhere in a
    # small log. The complete URL and marker must still reach redaction.
    (raw,) = source.parent.glob("log-snapshot.*")
    window = snapshot(raw)
    prefix, _, rest = window.partition(b"\n")
    TRAILER = b"https://example.invalid/private?token=COMPLETE_SECRET\nFINAL_MARKER\n"
    valid = (
        source.name.startswith("log-truncated.")
        and len(window) == LIMIT + 1
        and prefix.startswith(b"XX")
        and prefix.lstrip(b"X") == b"BOUNDARY_SECRET"
        and TRAILER in rest
        and snapshot(source) == rest
    )
raise SystemExit(0 if valid else 1)
PY_SNAPSHOT
    if [[ ${MOCK_SANITIZATION_FAILURE:-0} == 1 ]]; then
        trap '(printf "%s:%s\n" "${input_status}" "$?" >>"${MOCK_SNAPSHOT_RECEIPT}") || :' EXIT
        (printf '%s\n' 'Simulated diagnostic sanitization failure.' >&2) || :
        exit 75
    fi
    (printf '%s\n' "${input_status}" >>"${MOCK_SNAPSHOT_RECEIPT}") || :
fi

if [[ ${MOCK_PIPELINE_REDACTOR_FAILURE:-0} == 1 ]]; then
    for argument in "$@"; do
        case ${argument} in
            *'[REDACTED_SOURCE]'* | *'[REDACTED_URL]'*)
                (printf '%s\n' 'Simulated pipeline redactor failure.' >&2) || :
                exit 75
                ;;
            *) ;;
        esac
    done
fi

exec "${REAL_SED:?}" "$@"
EOF_SED
    chmod +x "${MOCK_BIN}/sed"

    cat >"${MOCK_BIN}/setsid" <<'EOF_SETSID'
#!/usr/bin/env bash
set -euo pipefail

if (($# == 1)) && [[ $1 == '--help' ]]; then
    exec "${REAL_SETSID:?}" "$@"
fi
if [[ -n ${MOCK_SETSID_START_STATUS:-} ]]; then
    if [[ ${MOCK_SETSID_SILENT_FAILURE:-0} != 1 ]]; then
        printf '%s\n' 'Simulated worker session startup failure.' >&2
    fi
    exit "${MOCK_SETSID_START_STATUS}"
fi
if [[ -n ${MOCK_SETSID_LOG:-} ]]; then
    printf 'call\n' >>"${MOCK_SETSID_LOG}"
fi
if [[ -n ${MOCK_CANCEL_RESULT_LOG:-} && ${7:-} == */download-video.sh ]]; then
    # The GUI passes the PGID file as the worker shell's first argument.
    result_options=0
    for argument in "$@"; do
        case ${argument} in
            --result-file | --result-file=*) result_options=$((result_options + 1)) ;;
            *) ;;
        esac
    done
    if ((result_options == 1)) && [[ ${6:-} == "${TMPDIR:?}"/yt-dlp-gui.????????/pgid &&
        ${11:-} == --result-file && ${12:-} == "${6%/*}/result.txt" ]]; then
        printf '%s\0' "${12}" >>"${MOCK_CANCEL_RESULT_LOG}"
    fi
fi
sleep "${MOCK_SETSID_START_JITTER_SECONDS:-0}"
exec "${REAL_SETSID:?}" "$@"
EOF_SETSID
    chmod +x "${MOCK_BIN}/setsid"

    cat >"${MOCK_BIN}/zenity" <<'EOF_ZENITY'
#!/usr/bin/env bash
set -euo pipefail

# The harness supplies these variables only to the dialogs that need them.
declare -g MOCK_OUTPUT_DIR MOCK_LATE_CANCEL_RECEIPT MOCK_CANCEL_DIALOG_RECEIPT

wait_for_mock_worker_start() {
    local attempt=0 attempts=100
    local worker_start_marker=${MOCK_STARTED_MARKER:-}

    [[ ${MOCK_ZENITY_WAIT_FOR_WORKER_START:-0} == 1 ]] || return 0
    if [[ -z ${worker_start_marker} ]]; then
        printf '%s\n' \
            'MOCK_ZENITY_WAIT_FOR_WORKER_START requires MOCK_STARTED_MARKER.' >&2
        exit 64
    fi
    # Late cancellation waits for the entire download and validation.
    # Keep the outer GUI timeout and all other waits unchanged.
    if [[ ${MOCK_BLOCK_AFTER_RESULT_PUBLICATION:-0} == 1 &&
        ${worker_start_marker} == "${MOCK_RESULT_PUBLICATION_MARKER:-}" ]]; then
        attempts=200
    fi
    for ((attempt = 0; attempt < attempts; attempt++)); do
        [[ -f ${worker_start_marker} ]] && return 0
        sleep 0.1
    done
    printf 'Timed out waiting for mock worker startup: %s\n' \
        "${worker_start_marker}" >&2
    exit 66
}

block_for_signal() {
    local mode=$1

    [[ ${MOCK_ZENITY_BLOCK_MODE:-} == "${mode}" ]] || return 0
    : "${MOCK_ZENITY_STARTED_MARKER:?}"
    : "${MOCK_ZENITY_TERMINATION_MARKER:?}"

    wait_for_mock_worker_start
    trap 'printf HUP >"${MOCK_ZENITY_TERMINATION_MARKER}"; exit 129' HUP
    trap 'printf INT >"${MOCK_ZENITY_TERMINATION_MARKER}"; exit 130' INT
    trap 'printf TERM >"${MOCK_ZENITY_TERMINATION_MARKER}"; exit 143' TERM
    printf '%s\n' "${BASHPID}" >"${MOCK_ZENITY_STARTED_MARKER}"
    while true; do
        sleep 0.1
    done
}

emit_mock_file_error() {
    local file_error_output=''

    if [[ -n ${MOCK_ZENITY_FILE_ERROR_BYTES:-} ]]; then
        printf -v file_error_output '%*s' \
            "${MOCK_ZENITY_FILE_ERROR_BYTES}" ''
        printf 'file chooser failed for https://secret.example/%s\n' \
            "${file_error_output// /X}" >&2
    else
        printf '%s\n' \
            "${MOCK_ZENITY_FILE_ERROR:-simulated file chooser failure}" >&2
    fi
}

# Every production invocation places its dialog mode first. Option values may
# contain whitespace and words that look like another mode or option.
case ${1:-} in
    --entry)
        block_for_signal entry
        if [[ ${MOCK_CANCEL_ENTRY_AFTER_NEW_DOWNLOAD:-0} == 1 &&
            -n ${MOCK_NEW_DOWNLOAD_ONCE_MARKER:-} &&
            -e ${MOCK_NEW_DOWNLOAD_ONCE_MARKER} ]]; then
            printf '%s\n' 'cancelled-second-entry' >>"${MOCK_NEW_DOWNLOAD_ONCE_MARKER}"
            exit 1
        fi
        if [[ ${MOCK_INVALID_URL_THEN_CANCEL:-0} == 1 ]]; then
            : "${MOCK_ENTRY_ATTEMPT_MARKER:?}"
            if [[ ! -e ${MOCK_ENTRY_ATTEMPT_MARKER} ]]; then
                : >"${MOCK_ENTRY_ATTEMPT_MARKER}"
                printf '%s\n' 'not-a-valid-url'
                exit 0
            fi
            exit 1
        fi
        if [[ -n ${MOCK_ZENITY_ENTRY_STATUS:-} ]]; then
            if [[ -n ${MOCK_ZENITY_ENTRY_ERROR:-} ]]; then
                printf '%s\n' "${MOCK_ZENITY_ENTRY_ERROR}" >&2
            fi
            exit "${MOCK_ZENITY_ENTRY_STATUS}"
        fi
        if [[ -n ${MOCK_ZENITY_ENTRY_OUTPUT_BYTES:-} ]]; then
            printf -v entry_output '%*s' \
                "${MOCK_ZENITY_ENTRY_OUTPUT_BYTES}" ''
            printf '%s' "${entry_output// /X}"
            if [[ -n ${MOCK_ENTRY_RECEIPT:-} ]]; then
                printf '%d\n' "${#entry_output}" >>"${MOCK_ENTRY_RECEIPT}"
            fi
            exit 0
        fi
        printf '%s\n' \
            "${MOCK_ZENITY_ENTRY_VALUE:-https://example.com/watch?v=abc123}"
        ;;
    --list)
        if [[ -n ${MOCK_LIST_ARGS_LOG:-} ]]; then
            printf '%s\0' "$@" > "${MOCK_LIST_ARGS_LOG}"
        fi
        if [[ ${MOCK_USE_DEFAULT_PROFILE:-0} == 1 ]]; then
            previous=''
            for argument in "$@"; do
                if [[ ${previous} == TRUE ]]; then
                    printf '%s\n' "${argument}"
                    exit 0
                fi
                case ${argument} in
                    TRUE | FALSE) previous=${argument} ;;
                    *) previous='' ;;
                esac
            done
            exit 2
        fi
        printf '%s\n' "${MOCK_PROFILE:-Audio track (native format)}"
        ;;
    --file-selection)
        has_filename=false
        for argument in "$@"; do
            case ${argument} in
                --ok-label=* | --cancel-label=*)
                    printf '%s\n' 'custom button labels are unsupported for file selection' >&2
                    exit 2
                    ;;
                --filename=*) has_filename=true ;;
                *) ;;
            esac
        done
        if [[ -n ${MOCK_FILE_SELECTION_ARGS_LOG:-} ]]; then
            printf '%s\0' "$@" >> "${MOCK_FILE_SELECTION_ARGS_LOG}"
        fi
        if [[ -n ${MOCK_ZENITY_FILE_STATUS_WITH_FILENAME:-} ]] \
            && [[ ${has_filename} == true ]]; then
            emit_mock_file_error
            exit "${MOCK_ZENITY_FILE_STATUS_WITH_FILENAME}"
        fi
        if [[ -n ${MOCK_ZENITY_FILE_STATUS:-} ]]; then
            emit_mock_file_error
            exit "${MOCK_ZENITY_FILE_STATUS}"
        fi
        printf '%s\n' "${MOCK_OUTPUT_DIR}"
        ;;
    --progress)
        if [[ -n ${MOCK_FAKE_ENGINE_READY:-} ]]; then
            printf ready >"${MOCK_FAKE_ENGINE_READY}"
        fi
        block_for_signal progress
        if [[ -n ${MOCK_ZENITY_PROGRESS_STATUS:-} ]]; then
            IFS= read -r _ || true

            # For timeout/error signal tests, do not let the mock progress dialog
            # fail before the long-running worker has installed its TERM trap.
            # This turns the termination marker into a deterministic assertion
            # instead of an assertion on process-scheduling order.
            wait_for_mock_worker_start

            exit "${MOCK_ZENITY_PROGRESS_STATUS}"
        fi
        if [[ ${MOCK_CANCEL_AFTER_EOF:-0} == 1 ]]; then
            cat >/dev/null
            sleep "${MOCK_CANCEL_AFTER_EOF_JITTER_SECONDS:-0}"
            trap 'printf "%d\n" "$?" >>"${MOCK_LATE_CANCEL_RECEIPT:?}" || :' EXIT
            exit 1
        fi
        if [[ ${MOCK_CANCEL:-0} == 1 ]]; then
            IFS= read -r _ || true
            wait_for_mock_worker_start
            sleep "${MOCK_CANCEL_JITTER_SECONDS:-0}"
            # A failed wait can itself exit 1. Arm only the intended action.
            trap 'printf "%d\n" "$?" >>"${MOCK_CANCEL_DIALOG_RECEIPT:?}" || :' EXIT
            exit 1
        fi

        progress_line=''
        expected_progress=''
        progress_ready_marker=''
        postprocess_ready_marker=''
        progress_marker_written=false

        if [[ -n ${MOCK_PROGRESS_CAPTURE:-} ]]; then
            : >"${MOCK_PROGRESS_CAPTURE}"
            progress_ready_marker="${MOCK_PROGRESS_CAPTURE}.progress-ready"
            postprocess_ready_marker="${MOCK_PROGRESS_CAPTURE}.postprocess-ready"

            if [[ ${MOCK_ARIA_NO_PERCENT:-0} == 1 ]]; then
                expected_progress='# Downloading the audio track - size unknown (aria2c) - 1.00MiB'
            elif [[ ${MOCK_ARIA_ONLY:-0} == 1 ]]; then
                expected_progress='# Downloading the audio track - 40% (aria2c) - 1.00MiB - 6s remaining'
            else
                expected_progress='# Downloading the audio track - 12% - 1.00MiB/s - 00:07 remaining'
            fi
        fi

        while IFS= read -r progress_line; do
            if [[ -n ${MOCK_PROGRESS_CAPTURE:-} ]]; then
                printf '%s\n' "${progress_line}" >>"${MOCK_PROGRESS_CAPTURE}"
            fi

            if [[ ${progress_marker_written} == false &&
                -n ${progress_ready_marker} &&
                ${progress_line} == "${expected_progress}" ]]; then
                : >"${progress_ready_marker}"
                progress_marker_written=true
            fi

            if [[ -n ${postprocess_ready_marker} &&
                ${progress_line} == '# Extracting the native audio track...' ]]; then
                : >"${postprocess_ready_marker}"
            fi
        done
        ;;
    --question)
        block_for_signal question
        if [[ -n ${MOCK_QUESTION_ARGS_LOG:-} ]]; then
            printf '%s\0' "$@" >"${MOCK_QUESTION_ARGS_LOG}"
        fi
        completion_question=false
        for argument in "$@"; do
            case ${argument} in
                '--text=The download is complete.' | '--text=The download is complete.'$'\n'*)
                    completion_question=true
                    ;;
                *) ;;
            esac
        done
        if [[ -n ${MOCK_NEW_DOWNLOAD_ONCE_MARKER:-} &&
            ${completion_question} == true &&
            ! -e ${MOCK_NEW_DOWNLOAD_ONCE_MARKER} ]]; then
            printf '%s\n' 'requested-new-download' >"${MOCK_NEW_DOWNLOAD_ONCE_MARKER}"
            printf '%s' 'New download'
            exit 1
        fi
        if [[ -n ${MOCK_COMPLETION_QUESTION_STATUS:-} &&
            ${completion_question} == true ]]; then
            if [[ -n ${MOCK_COMPLETION_QUESTION_ERROR:-} ]]; then
                printf '%s\n' "${MOCK_COMPLETION_QUESTION_ERROR}" >&2
            fi
            exit "${MOCK_COMPLETION_QUESTION_STATUS}"
        fi
        printf '%s' "${MOCK_QUESTION_OUTPUT:-}"
        exit "${MOCK_QUESTION_STATUS:-1}"
        ;;
    --info)
        if [[ -n ${MOCK_CANCEL_RESULT_LOG:-} ]]; then
            # Observe the engine's actual target while its private session
            # still exists. A failed traversal must not attest absence.
            [[ ${3:-} == '--text=The download was canceled.' ]] || exit 70
            IFS= read -r -d '' result <"${MOCK_CANCEL_RESULT_LOG}"
            session=${result%/*}
            [[ ${result} == "${TMPDIR:?}"/yt-dlp-gui.????????/result.txt &&
                -d ${session} && ! -L ${session} ]] || exit 70
            unexpected=$(LC_ALL=C find "${session}" -mindepth 1 -maxdepth 1 \
                -name result.txt -printf 'present')
            printf 'checked%s\n' "${unexpected}" >>"${MOCK_CANCEL_RESULT_LOG}.check"
        fi
        if [[ -n ${MOCK_INFO_ARGS_LOG:-} ]]; then
            printf '%s\0' "$@" >"${MOCK_INFO_ARGS_LOG}"
        fi
        exit 0
        ;;
    --text-info)
        block_for_signal text-info
        if [[ -n ${MOCK_TEXT_INFO_ARGS_LOG:-} ]]; then
            printf '%s\0' "$@" >"${MOCK_TEXT_INFO_ARGS_LOG}"
        fi
        if [[ -n ${MOCK_TEXT_INFO_CONTENT_CAPTURE:-} ]]; then
            diagnostic_file=''
            for argument in "$@"; do
                case ${argument} in
                    --filename=*) diagnostic_file=${argument#--filename=} ;;
                    *) ;;
                esac
            done
            [[ -n ${diagnostic_file} && -f ${diagnostic_file} ]] || exit 66
            cp -- "${diagnostic_file}" "${MOCK_TEXT_INFO_CONTENT_CAPTURE}"
        fi
        exit "${MOCK_TEXT_INFO_STATUS:-0}"
        ;;
    --error)
        if [[ -n ${MOCK_ERROR_CAPTURE:-} ]]; then
            printf '%s\n' "$*" >> "${MOCK_ERROR_CAPTURE}"
            exit 0
        fi
        printf 'Unexpected error dialog: %s\n' "$*" >&2
        exit 99
        ;;
    *)
        printf 'Unexpected Zenity mock invocation:' >&2
        printf ' %q' "$@" >&2
        printf '\n' >&2
        exit 98
        ;;
esac
EOF_ZENITY
    chmod +x "${MOCK_BIN}/zenity"

    cat >"${MOCK_BIN}/python3" <<'EOF_NETWORK_PYTHON'
#!/usr/bin/env bash
set -euo pipefail

# The injected failure/drop targets only the closed yt-dlp diagnostic filter.
# Other Python helpers and their failure contracts remain intact.
if [[ ${1:-} == -I && ${2:-} == -S && ${3:-} == -u && ${4:-} == -c &&
    ${5:-} == *'[YTDLP_DIAGNOSTIC]'* ]]; then
    if [[ ${MOCK_PIPELINE_REDACTOR_FAILURE:-0} == 1 ]]; then
        if [[ -n ${MOCK_PLAN_OUTCOMES:-} ]]; then
            trap '(printf "%s\n" "$?" >>"${MOCK_PLAN_OUTCOMES}/filter") || :' EXIT
        fi
        exit 75
    fi
    program=$5
    if [[ ${MOCK_FORBIDDEN_EXTERNAL_ERROR:-0} == 1 || ${MOCK_PRIVATE_YTDLP_DIAGNOSTIC:-0} == 1 ]]; then
        # A second generic message produces the same category. Observe the
        # synthetic input at the actual read, including the LF of every line.
        anchor='        line = sys.stdin.buffer.readline(line_limit + 1)'
        before=${program%%"${anchor}"*}
        after=${program#*"${anchor}"}
        [[ ${before} != "${program}" && ${after} != *"${anchor}"* ]] || exit 98
        witness=''
        if [[ ${MOCK_FORBIDDEN_EXTERNAL_ERROR:-0} == 1 ]]; then
            witness='
        if hashlib.sha256(line).hexdigest() == "2b18d5a1b44b272b2aac73b06109e4fc82b82570a748e67ad09f665a43993776":
            sys.stdout.buffer.write(b"[MOCK_PLAN_DIAGNOSTIC_READ]\n")'
        fi
        if [[ ${MOCK_PRIVATE_YTDLP_DIAGNOSTIC:-0} == 1 ]]; then
            # The GUI control also suppresses all filter output. A private
            # receipt at EOF proves the three private lines and final fallback.
            witness+='
        digest.update(line)
        if not line and digest.hexdigest() == "7cdf8e12360bfe381c4e9b66447e595e3ca7b48eaef1def61f0552a7aab608f9":
            with open(os.environ["MOCK_GUI_INPUT_RECEIPT"], "xb") as receipt:
                receipt.write(b"read\n")'
        fi
        program="import hashlib
digest = hashlib.sha256()
${before}${anchor}${witness}${after}"
    fi
    if [[ ${MOCK_YTDLP_DIAGNOSTIC_DROP:-0} == 1 ]]; then
        # Simulate a successful write so the silent GUI control still drains to EOF.
        anchor='sys.stdout.buffer.write(message)'
        before=${program%%"${anchor}"*}
        after=${program#*"${anchor}"}
        [[ ${before} != "${program}" && ${after} != *"${anchor}"* ]] || exit 98
        program="${before}len(message)${after}"
    fi
    if [[ ${program} != "$5" ]]; then
        exec /usr/bin/python3 -I -S -u -c "${program}"
    fi
fi

if [[ ${MOCK_NETWORK_PERMISSIONS:-0} == 1 && $# -ge 4 &&
    ${3##*/} == private-aria2-plan.py && $4 == media-local-safe ]]; then
    [[ $1 == -I && $2 == -B ]] || exit 98
    # Run the production classifier with only the selected descriptor's
    # filesystem type simulated. This does not emulate SMB kernel I/O behavior.
    exec /usr/bin/python3 "$1" "$2" - "${@:3}" <<'PY_NETWORK_FILESYSTEM'
import importlib.util
import os
import sys
from pathlib import Path

sys.argv = sys.argv[1:]
spec = importlib.util.spec_from_file_location("network_filesystem", sys.argv[0])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
destination = os.stat(os.environ["MOCK_NETWORK_DESTINATION"])
real_filesystem_type = module.filesystem_type


def network_filesystem_type(descriptor):
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino) == (destination.st_dev, destination.st_ino):
        magic = int(os.environ.get("MOCK_NETWORK_FS_MAGIC", "0xfe534d42"), 16)
        with Path(os.environ["MOCK_NETWORK_PHASE_LOG"]).open("a") as log:
            log.write(f"filesystem:{magic:#x}\n")
        return magic
    return real_filesystem_type(descriptor)


module.filesystem_type = network_filesystem_type
raise SystemExit(module.main())
PY_NETWORK_FILESYSTEM
fi
if [[ -n ${MOCK_NETWORK_PUBLICATION_FAULT:-} && $# -ge 4 &&
    ${3##*/} == private-aria2-plan.py && $4 == publish-media ]]; then
    [[ $1 == -I && $2 == -B ]] || exit 98
    exec /usr/bin/python3 "$1" "$2" - "${@:3}" <<'PY_NETWORK_PUBLICATION'
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys

sys.argv = sys.argv[1:]
spec = importlib.util.spec_from_file_location("network_publication", sys.argv[0])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
source = Path(sys.argv[sys.argv.index("--source") + 1])
metadata = source.stat()
record = Path(os.environ["MOCK_NETWORK_PHASE_LOG"] + ".source")
record.write_text(json.dumps({
    "path": str(source), "device": metadata.st_dev, "inode": metadata.st_ino,
    "size": metadata.st_size, "mtime": metadata.st_mtime_ns,
    "digest": hashlib.sha256(source.read_bytes()).hexdigest(),
}), encoding="utf-8")
fault = os.environ["MOCK_NETWORK_PUBLICATION_FAULT"]
marker = Path(os.environ["MOCK_NETWORK_PHASE_LOG"] + ".fault")
real_rename = module.rename_without_overwrite


def write(descriptor, payload):
    # Only publish-media is intercepted; planning and transport remain real.
    marker.write_text(fault, encoding="ascii")
    raise OSError(errno.ENOSPC, "NETWORK_FIXTURE_PUBLICATION_SECRET")


def rename(*arguments, **keywords):
    real_rename(*arguments, **keywords)
    marker.write_text(fault, encoding="ascii")
    if fault == "rename-uncertain":
        raise OSError(errno.EIO, "NETWORK_FIXTURE_PUBLICATION_SECRET")
    os.kill(os.getpid(), signal.SIGTERM)


def malformed_receipt(paths):
    expected = Path(sys.argv[sys.argv.index("--output-dir") + 1]) / source.name
    assert list(paths) == [expected] and expected.read_bytes() == source.read_bytes()
    payload = os.fsencode(expected)
    terminator = b"\n"
    if fault == "receipt-nul":
        payload += b"\0"
    elif fault == "receipt-nul-end":
        terminator = b"\0"
    elif fault == "receipt-extra":
        payload += b"\nextra"
    else:
        other = expected.with_name("Existing media file.webm")
        assert other != expected and other.is_file() and len(os.fsencode(other)) == len(payload)
        payload = os.fsencode(other)
    module.write_machine_output(payload + terminator)
    marker.write_text(fault, encoding="ascii")


if fault == "write-enospc":
    module.os.write = write
elif fault in {"rename-uncertain", "rename-term"}:
    module.rename_without_overwrite = rename
elif fault in {"receipt-nul", "receipt-nul-end", "receipt-extra", "receipt-other"}:
    module.write_path_records = malformed_receipt
else:
    raise SystemExit("unknown publication fault")
raise SystemExit(module.main())
PY_NETWORK_PUBLICATION
fi
exec /usr/bin/python3 "$@"
EOF_NETWORK_PYTHON
    chmod 0755 -- "${MOCK_BIN}/python3"

    cat >"${MOCK_BIN}/network-check.py" <<'PY_NETWORK_CHECK'
import json
import os
from pathlib import Path
import stat
import sys

phase, *arguments = sys.argv[1:]
output = Path(os.environ.get("MOCK_NETWORK_DESTINATION",
                             os.environ["MOCK_OUTPUT_DIR"])).resolve()
tokens = (b"NETWORK_FIXTURE_COOKIE_SECRET", b"NETWORK_FIXTURE_HEADER_SECRET",
          b"NETWORK_FIXTURE_SIGNED_SECRET")
private_paths = []
workspace = None


def option_value(option):
    for index, argument in enumerate(arguments):
        if argument == option and index + 1 < len(arguments):
            return arguments[index + 1]
        if argument.startswith(option + "="):
            return argument.partition("=")[2]
    return ""


if phase == "plan":
    filename, extension, protocol = arguments[:3]
    workspace = Path(filename).parent
    cookie = option_value("--cookies")
    if cookie:
        cookie_path = Path(cookie)
        cookie_path.write_text(
            "# Netscape HTTP Cookie File\n"
            "example.invalid\tFALSE\t/\tTRUE\t0\tsession\t"
            + tokens[0].decode() + "\n", encoding="utf-8")
        private_paths.append(cookie_path)
    plan = Path(os.readlink("/proc/self/fd/1"))
    private_paths.append(plan)
    # Model a share that exposes permissive modes even after chmod. Only
    # files on the simulated destination change; local private state does not.
    for path in private_paths:
        if path.is_relative_to(output):
            os.chmod(path, 0o666)
    json.dump({"is_live": False, "requested_downloads": [{"filename": filename,
        "format_id": "mock", "ext": extension, "protocol": protocol,
        "url": "http://example.invalid/mock?token=" + tokens[2].decode(),
        "http_headers": {"User-Agent": "mock-agent " + tokens[1].decode()}}]},
        sys.stdout)
    sys.stdout.write("\n")
    sys.stdout.flush()
else:
    for name in ("--load-cookies", "--cookies", "--input-file", "--load-info-json"):
        value = option_value(name)
        if value:
            private_paths.append(Path(value))
    if phase == "aria2":
        workspace = Path(option_value("--dir")).parent
    elif phase in {"isolated", "native"}:
        # Compare the template with the directory decoded by the yt-dlp
        # fixture. A literal percent or dollar must survive in the receipt.
        workspace = Path(os.environ["MOCK_OUTPUT_DIR"])
        template = str(workspace).replace("%", "%%").replace("$", "%(id&$|$)s")
        if Path(option_value("--output")).parent != Path(template):
            raise SystemExit("native transfer workspace template mismatch")

if workspace is not None:
    assert workspace.name.startswith(".media-work."), workspace
    assert not workspace.is_relative_to(output), workspace
    assert workspace.is_dir() and stat.S_IMODE(workspace.stat().st_mode) == 0o700
    with open(os.environ["MOCK_NETWORK_PHASE_LOG"] + ".workspaces", "a", encoding="utf-8") as log:
        log.write(str(workspace) + "\n")

leaked = False
for path in output.rglob("*"):
    if path.is_file() and not path.is_symlink():
        data = path.read_bytes()
        leaked |= any(token in data for token in tokens)
for path in private_paths:
    metadata = path.stat()
    if path.is_relative_to(output) or stat.S_IMODE(metadata.st_mode) & 0o077:
        leaked = True
for proc in Path("/proc").glob("[0-9]*/cmdline"):
    try:
        data = proc.read_bytes()
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        continue
    leaked |= any(token in data for token in tokens)
# In the cancellation cases identify the planned protocol and the one
# actually handed to native yt-dlp. Never log arbitrary plan content.
label = phase
if os.environ.get("MOCK_NETWORK_CANCEL") == "1" and phase in {"plan", "isolated", "native"}:
    if phase == "plan":
        observed = arguments[2]
    elif sum(arg.partition("=")[0] == "--load-info-json" for arg in arguments) != 1:
        observed = "ambiguous"
    else:
        replay = json.loads(Path(option_value("--load-info-json")).read_bytes())
        (selected,) = replay["formats"]
        observed = selected.get("protocol")
    if observed not in ("http", "m3u8_native", "http_dash_segments"):
        observed = "invalid"
    label += ":" + observed
with open(os.environ["MOCK_NETWORK_PHASE_LOG"], "a", encoding="utf-8") as log:
    log.write(label + (":leaked\n" if leaked else ":private\n"))
if private_paths:
    with open(os.environ["MOCK_NETWORK_PHASE_LOG"] + ".paths", "a", encoding="utf-8") as log:
        for path in private_paths:
            log.write(str(path) + "\n")
if leaked and phase != "plan":
    raise SystemExit("network fixture detected exposed private metadata")
PY_NETWORK_CHECK

    cat >"${MOCK_BIN}/network-signal.py" <<'PY_NETWORK_SIGNAL'
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

name, engine, output, result, log_path = sys.argv[1:]
started = Path(os.environ["MOCK_STARTED_MARKER"])
signal.signal(signal.SIGCHLD, signal.SIG_DFL)
log = open(log_path, "wb")
try:
    process = subprocess.Popen(
        [engine, "--output-dir", output, "--mode", "video", "--result-file", result,
         "--", "https://example.com/watch?v=network-signal"], stdout=log,
        stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 15
        while not started.exists():
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("network signal fixture worker did not become ready")
            time.sleep(0.05)
        competing = subprocess.run(
            [engine, "--output-dir", output, "--mode", "video",
             "--", "https://example.com/watch?v=network-competing"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        # A temporary failure elsewhere in the engine can also return 75.
        conflict = (b"Error: media resources are currently reserved by another download; "
                    b"retry after it finishes.")
        if competing.returncode != 75 or conflict not in competing.stdout.splitlines():
            raise RuntimeError(f"expected a media reservation conflict, got status {competing.returncode}")
        signum = getattr(signal, "SIG" + name)
        early = process.poll()
        if early is not None:
            raise RuntimeError(f"network worker exited before signal {name} with status {early}")
        # No other waiter can release this direct child's PID. Unlike
        # Popen.send_signal, do not silently accept a missing target.
        os.kill(process.pid, signum)
        status = process.wait(timeout=15)
        if status != 128 + signum:
            raise RuntimeError(f"network signal {name} returned unexpected status {status}")
    finally:
        primary = sys.exception()
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        except BaseException as cleanup_error:
            if primary is None:
                raise
            primary.add_note(f"network worker cleanup also failed ({type(cleanup_error).__name__})")
finally:
    primary = sys.exception()
    try:
        log.close()
    except BaseException as close_error:
        if primary is None:
            raise
        primary.add_note(f"network log close also failed ({type(close_error).__name__})")
PY_NETWORK_SIGNAL
}
