#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : progress-monitor.sh
# Purpose     : Convert downloader events into a unified Zenity progress stream.
# ==============================================================================

set -euo pipefail

cleanup() {
    exec 3<&- 2>/dev/null || true
}

# A failed startup diagnostic must not trigger the progress reader's PIPE
# handler in the parent or replace the selected error under errexit.
monitor_stderr() {
    (printf '%s\n' "$@" >&2) || :
}

usage() {
    monitor_stderr "Usage: ${0##*/} LOG_FILE WORKER_PID RESULT_FILE PROFILE OUTPUT_DIR [WORKER_START_TIME]"
}

process_is_running() {
    local pid=$1
    local expected_start=${2-}
    local -a stat_record=() fields=()

    if ! kill -0 -- "${pid}" 2>/dev/null && [[ ! -d /proc/${pid} ]]; then
        # This monitor also runs standalone. Only a confirmed missing entry
        # permits the final drain after a failed presence probe.
        local absent=''
        if ! absent=$(
            python3 -I -S -B - "/proc/${pid}" 2>/dev/null <<'PY_MONITOR_ABSENCE'
import os
import sys

try:
    os.lstat(sys.argv[1])
except FileNotFoundError:
    print(1)
except OSError:
    raise SystemExit(1) from None
else:
    print(0)
PY_MONITOR_ABSENCE
        ); then
            return 2
        fi
        case ${absent} in
            0) return 0 ;;
            1) return 1 ;;
            *) return 2 ;;
        esac
    fi
    if [[ -r /proc/${pid}/stat ]]; then
        if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
            || [[ ${stat_record[0]-} != "${pid} ("*") "*$'\n' ]]; then
            return 0
        fi
        IFS=' ' read -r -a fields <<<"${stat_record[0]##*) }" || return 0
        [[ ${fields[19]-} =~ ^[1-9][0-9]*$ ]] || return 0
        # A sibling cannot wait for the worker. A different generation
        # permits the final drain, never a successful worker verdict.
        if [[ -n ${expected_start} && ${fields[19]} != "${expected_start}" ]]; then
            [[ ${expected_start} =~ ^[1-9][0-9]*$ ]] || return 0
            return 1
        fi
        [[ ${fields[0]} != Z && ${fields[0]} != X ]] || return 1
        return 0
    fi
    return 0
}

# Assign a bounded counter to the caller's named variable without a subshell.
sanitize_integer() {
    local integer_output=$1
    local integer_text=${2:-0}
    if [[ ${integer_text} =~ ^[0-9]{1,16}$ ]] \
        && ((10#${integer_text} <= MAX_SAFE_COUNTER)); then
        printf -v "${integer_output}" '%d' "$((10#${integer_text}))"
    else
        printf -v "${integer_output}" '%d' 0
    fi
}

parse_aria_size() {
    local size_output=$1
    local value=${2:-}
    local whole
    local fraction
    local unit
    local multiplier=1
    local bytes
    local fractional_bytes

    # Both callers supply local variable names, never values from the log.
    printf -v "${size_output}" '%d' 0
    if [[ ! ${value} =~ ^([0-9]{1,16})([.]([0-9]{1,3}))?(B|KiB|Ki|MiB|Mi|GiB|Gi|TiB|Ti)?$ ]]; then
        return 0
    fi

    whole=$((10#${BASH_REMATCH[1]}))
    fraction=${BASH_REMATCH[3]:-0}
    unit=${BASH_REMATCH[4]:-}
    case ${unit} in
        '' | B) multiplier=1 ;;
        Ki | KiB) multiplier=1024 ;;
        Mi | MiB) multiplier=1048576 ;;
        Gi | GiB) multiplier=1073741824 ;;
        Ti | TiB) multiplier=1099511627776 ;;
        *) return 0 ;;
    esac

    if ((whole > MAX_SAFE_COUNTER / multiplier)); then
        return 0
    fi
    bytes=$((whole * multiplier))

    fraction="${fraction}000"
    fraction=${fraction:0:3}
    fractional_bytes=$((10#${fraction} * multiplier / 1000))
    if ((fractional_bytes > MAX_SAFE_COUNTER - bytes)); then
        bytes=${MAX_SAFE_COUNTER}
    else
        bytes=$((bytes + fractional_bytes))
    fi
    printf -v "${size_output}" '%d' "${bytes}"
}

sanitize_percent() {
    local percent_output=$1
    local value
    local integer_part

    value=${2:-}
    if [[ ${value} =~ ^[[:space:]]*([0-9]{1,3})([.][0-9]{1,6})?[[:space:]]*(%[[:space:]]*)?$ ]]; then
        integer_part=${BASH_REMATCH[1]}
        value=$((10#${integer_part}))
        if ((value > 100)); then
            value=100
        fi
        printf -v "${percent_output}" '%d' "${value}"
    else
        printf -v "${percent_output}" '%d' '-1'
    fi
}

emit_progress() {
    local percent=$1
    local message=$2

    if printf '%d\n' "${percent}" 2>/dev/null \
        && printf '# %s\n' "${message}" 2>/dev/null; then
        return 0
    fi

    # Bash cannot trap PIPE if its parent ignored it. Only a pipe with
    # no reader may end the monitor normally after a failed write.
    if [[ -p /proc/self/fd/1 ]] && python3 -I -S -B - 2>/dev/null <<'PY_PROGRESS_READER'
import select

poller = select.poll()
poller.register(1, 0)
raise SystemExit(0 if poller.poll(0) == [(1, select.POLLERR)] else 1)
PY_PROGRESS_READER
    then
        exit 0
    fi
    monitor_stderr 'Error: unable to write progress output.'
    exit 74
}

postprocess_message() {
    case ${1:-} in
        *Merger*) printf '%s' 'Merging the video and audio streams...' ;;
        *Remux*) printf '%s' 'Remuxing the media into an MKV container...' ;;
        *ExtractAudio*) printf '%s' 'Extracting the native audio track...' ;;
        MediaPublication) printf '%s' 'Copying the validated media to the destination...' ;;
        *Metadata*) printf '%s' 'Writing media metadata...' ;;
        *EmbedSubtitle*) printf '%s' 'Embedding subtitles...' ;;
        *Fixup*) printf '%s' 'Repairing the downloaded media...' ;;
        *) printf '%s' 'Finalizing the media file...' ;;
    esac
}

bounded_advance() {
    local minimum=$1
    local maximum=$2
    local current=$3

    if ((current < minimum)); then
        current=${minimum}
    elif ((current < maximum)); then
        current=$((current + 1))
    fi

    printf '%d' "${current}"
}

register_item() {
    local key=$1
    local index=${2:-0}

    if [[ -z ${ITEM_INDEX[${key}]+x} ]]; then
        ((seen_items += 1))
        if ((index <= 0)); then
            index=${seen_items}
        fi
        if [[ ${plan_kind} == none ]] && ((planned_items > 0 && index > planned_items)); then
            planned_items=${index}
        fi
        ITEM_INDEX[${key}]=${index}
        ITEM_PERCENT[${key}]=0
        ITEM_DOWNLOADED[${key}]=0
        ITEM_TOTAL[${key}]=0
    fi
}

sanitize_identifier() {
    local LC_ALL=C
    local value=${1:-}
    local known_identifier=''
    local non_ascii_pattern=$'[\200-\377]'

    SANITIZED_IDENTIFIER=''
    # At most 128 Unicode characters, each encoded in at most four bytes.
    # Keep ASCII records entirely in Bash and never pass identifiers in argv.
    ((${#value} > 0 && ${#value} <= 512)) || return 0
    if [[ ! ${value} =~ ${non_ascii_pattern} ]]; then
        if ((${#value} <= 128)) && [[ ${value} =~ ^[A-Za-z0-9_.:+-]+$ ]]; then
            SANITIZED_IDENTIFIER=${value}
        fi
        return 0
    fi

    # Existing plan/native entries have already passed this validator. Exact
    # byte matching avoids a Python process on every Unicode progress record.
    for known_identifier in "${PLANNED_FORMAT_IDS[@]}" "${NATIVE_FORMAT_IDS[@]}"; do
        if [[ ${value} == "${known_identifier}" ]]; then
            SANITIZED_IDENTIFIER=${value}
            return 0
        fi
    done

    # Match the helper's Unicode word grammar, plus '+' for combined IDs.
    # POSIX alnum classes vary by libc and locale and are not Python's \w.
    # Read bytes explicitly so neither a UTF-8 locale nor Python coercion is
    # required. Invalid text remains an unknown identifier, never shell syntax.
    if printf '%s' "${value}" | python3 -I -S -c '
import re
import sys
try:
    value = sys.stdin.buffer.read(513).decode("utf-8", errors="strict")
except UnicodeError:
    raise SystemExit(1)
raise SystemExit(0 if re.fullmatch(r"[\w.:+\-]{1,128}", value) else 1)
' 2>/dev/null; then
        SANITIZED_IDENTIFIER=${value}
    fi
}

# Attach observations to the announced positions without discarding their byte
# counters. Native IDs take precedence over the arrival order of anonymous GIDs.
apply_plan() {
    local kind=$1 weighted=$2
    shift 2
    local -a ids=("$@") old_keys=() keys=() anonymous=()
    local -A known_ids=()
    local key index slot next=0

    [[ ${phase} != postprocessing && ${phase} != verifying ]] || return 0
    if [[ ${plan_kind} == exact || ${plan_kind} == native ]]; then
        # A matching exact plan can strengthen legacy membership; a conflicting
        # declaration cannot relabel data already attributed to named slots.
        [[ ${kind} == exact && ${plan_kind} == native && $# == "${planned_items}" ]] || return 0
        for slot in "${!ids[@]}"; do
            [[ ${ids[slot]} == "${PLANNED_FORMAT_IDS[slot]}" ]] || return 0
        done
        plan_kind=exact
        video_audio_fallback_plan=false
        return 0
    fi
    if [[ ${plan_kind} == aria ]]; then
        [[ ${kind} != aria && $# == "${planned_items}" ]] || return 0
    fi

    for index in "${!NATIVE_FORMAT_IDS[@]}"; do
        known_ids[${NATIVE_FORMAT_KEYS[index]}]=${NATIVE_FORMAT_IDS[index]}
    done
    for slot in "${!PLANNED_FORMAT_IDS[@]}"; do
        known_ids[${PLANNED_KEYS[slot]}]=${PLANNED_FORMAT_IDS[slot]}
    done
    for key in "${!ITEM_INDEX[@]}"; do
        index=${ITEM_INDEX[${key}]}
        if ((index > 0)); then
            old_keys[index - 1]=${key}
            ITEM_INDEX[${key}]=0
        fi
    done
    for key in "${old_keys[@]}"; do
        if [[ ${kind} == aria || -z ${known_ids[${key}]:-} ]]; then
            anonymous+=("${key}")
            continue
        fi
        for slot in "${!ids[@]}"; do
            if [[ -z ${keys[slot]:-} && ${known_ids[${key}]} == "${ids[slot]}" ]]; then
                keys[slot]=${key}
                break
            fi
        done
    done
    for slot in "${!ids[@]}"; do
        if [[ -z ${keys[slot]:-} ]]; then
            key=${anonymous[next]:-}
            if [[ -n ${key} ]]; then
                ((next += 1))
            else
                key="slot:${kind}:$((slot + 1))"
                register_item "${key}" "$((slot + 1))"
            fi
            keys[slot]=${key}
        fi
        ITEM_INDEX[${keys[slot]}]=$((slot + 1))
        if [[ ${kind} == aria ]]; then
            ids[slot]=${known_ids[${keys[slot]}]:-}
        fi
    done
    PLANNED_KEYS=("${keys[@]}")
    PLANNED_FORMAT_IDS=("${ids[@]}")
    planned_items=$#
    plan_kind=${kind}
    video_audio_fallback_plan=${weighted}
    phase='downloading'
    message='Preparing the selected media streams...'
    if ((stable_percent < DOWNLOAD_START)); then
        stable_percent=${DOWNLOAD_START}
    fi
}

# V2 is an exact bounded list; validate the whole record before changing state.
set_multistream_plan() {
    local count=$1
    shift
    local format_id key
    local -a accepted_ids=()

    [[ ${count} =~ ^([1-9]|1[0-6])$ ]] || return 0
    (($# == count)) || return 0
    for format_id in "$@"; do
        sanitize_identifier "${format_id}"
        [[ -n ${SANITIZED_IDENTIFIER} ]] || return 0
        for key in "${accepted_ids[@]}"; do
            [[ ${key} != "${SANITIZED_IDENTIFIER}" ]] || return 0
        done
        accepted_ids+=("${SANITIZED_IDENTIFIER}")
    done
    apply_plan exact false "${accepted_ids[@]}"
}

set_plan() {
    local combined_id=$1 first_id=$2 second_id=$3
    local id weighted=false
    local -a ids=()
    for id in "${first_id}" "${second_id}"; do
        [[ -n ${id} ]] || continue
        sanitize_identifier "${id}"
        [[ -n ${SANITIZED_IDENTIFIER} ]] || return 0
        ids+=("${id}")
    done
    if [[ -n ${combined_id} ]]; then
        sanitize_identifier "${combined_id}"
        combined_id=${SANITIZED_IDENTIFIER}
    fi
    if ((${#ids[@]} == 0)); then
        [[ -n ${combined_id} ]] || return 0
        ids+=("${combined_id}")
    elif ((${#ids[@]} == 2)) && [[ ${PROFILE} == video && ${combined_id} == "${first_id}+${second_id}" ]]; then
        weighted=true
    fi
    apply_plan native "${weighted}" "${ids[@]}"
}

resolve_native_key() {
    local format_id=$1
    local index
    local key

    RESOLVED_KEY=''
    sanitize_identifier "${format_id}"
    format_id=${SANITIZED_IDENTIFIER}

    if [[ -n ${format_id} ]]; then
        for index in "${!PLANNED_KEYS[@]}"; do
            key=${PLANNED_KEYS[index]}
            if [[ ${PLANNED_FORMAT_IDS[index]} == "${format_id}" ]] \
                && ((${ITEM_PERCENT[${key}]:-0} < 100)); then
                RESOLVED_KEY=${key}
                return 0
            fi
        done
        for index in "${!PLANNED_KEYS[@]}"; do
            if [[ ${PLANNED_FORMAT_IDS[index]} == "${format_id}" ]]; then
                RESOLVED_KEY=${PLANNED_KEYS[index]}
                return 0
            fi
        done
        for index in "${!NATIVE_FORMAT_IDS[@]}"; do
            if [[ ${NATIVE_FORMAT_IDS[index]} == "${format_id}" ]]; then
                ((${ITEM_INDEX[${NATIVE_FORMAT_KEYS[index]}]:-0} > 0)) || return 0
                RESOLVED_KEY=${NATIVE_FORMAT_KEYS[index]}
                return 0
            fi
        done
    fi

    # Subtitle and combined-result hooks may precede the media transfers.
    # With an exact V2 plan, only its literal components may advance a slot.
    [[ ${plan_kind} != exact ]] || return 0

    for index in "${!PLANNED_KEYS[@]}"; do
        key=${PLANNED_KEYS[index]}
        ((${ITEM_PERCENT[${key}]:-0} < 100)) || continue
        if [[ ${plan_kind} == aria && -n ${format_id} ]]; then
            [[ -z ${PLANNED_FORMAT_IDS[index]} && -z ${ARIA_KEY_ASSIGNED[${key}]+x} ]] || continue
            PLANNED_FORMAT_IDS[index]=${format_id}
        fi
        RESOLVED_KEY=${key}
        return 0
    done

    [[ ${plan_kind} == none ]] || return 0
    if [[ -z ${format_id} && ${#NATIVE_FORMAT_KEYS[@]} -gt 0 ]]; then
        RESOLVED_KEY=${NATIVE_FORMAT_KEYS[-1]}
        return 0
    fi

    RESOLVED_KEY="native:$((seen_items + 1))"
    NATIVE_FORMAT_IDS+=("${format_id}")
    NATIVE_FORMAT_KEYS+=("${RESOLVED_KEY}")
}

resolve_aria_key() {
    local gid=$1
    local key=''
    local candidate

    RESOLVED_KEY=''
    if [[ -n ${ARIA_GID_ITEM[${gid}]+x} ]]; then
        key=${ARIA_GID_ITEM[${gid}]}
        ((${ITEM_INDEX[${key}]:-0} > 0)) || return 0
        RESOLVED_KEY=${key}
        return 0
    fi

    # aria2c does not expose yt-dlp's format identifier. Associate each new GID
    # with the first planned stream that has not already been assigned to aria2c
    # and is not known to be complete through the native downloader.
    for candidate in "${PLANNED_KEYS[@]}"; do
        if [[ -z ${ARIA_KEY_ASSIGNED[${candidate}]+x} ]] \
            && ((${ITEM_PERCENT[${candidate}]:-0} < 100)); then
            key=${candidate}
            break
        fi
    done
    if [[ -z ${key} ]]; then
        for candidate in "${PLANNED_KEYS[@]}"; do
            if [[ -z ${ARIA_KEY_ASSIGNED[${candidate}]+x} ]]; then
                key=${candidate}
                break
            fi
        done
    fi
    if [[ -z ${key} ]]; then
        [[ ${plan_kind} == none ]] || return 0
        key="gid:${gid}"
    fi

    ARIA_GID_ITEM[${gid}]=${key}
    ARIA_KEY_ASSIGNED[${key}]=1
    register_item "${key}"
    RESOLVED_KEY=${key}
}

calculate_download_percent() {
    local percent_output=$1
    local key
    local item_count=${planned_items}
    local first_percent=0
    local second_percent=0
    local sum_percent=0
    local received_x100=0 received_blocks=0 total_blocks=0
    local sum_total=0
    # Each input contributes at most 9e17 scaled bytes, less than one block.
    local block=1000000000000000000
    local -a keys=()
    local all_totals_known=true
    local value received

    if ((item_count <= 0)); then
        item_count=${seen_items}
    fi
    if ((item_count <= 0)); then
        printf -v "${percent_output}" '%d' 0
        return 0
    fi

    if ((${#PLANNED_KEYS[@]} > 0)); then
        keys=("${PLANNED_KEYS[@]}")
    else
        keys=("${!ITEM_PERCENT[@]}")
    fi
    # Without a plan, video counts a second item before its GID arrives.
    if ((${#keys[@]} != item_count)); then
        all_totals_known=false
    fi
    for key in "${keys[@]}"; do
        sum_percent=$((sum_percent + ${ITEM_PERCENT[${key}]:-0}))
        value=${ITEM_TOTAL[${key}]:-0}
        if ((value <= 0)); then
            all_totals_known=false
            continue
        fi
        sum_total=$((sum_total + value))
        # A revised size or a counter overrun must not contribute bytes
        # belonging to another component. Keep the raw high-water mark.
        received=${ITEM_DOWNLOADED[${key}]:-0}
        if ((received > value)); then
            received=${value}
        fi
        received_x100=$((received_x100 + 100 * received))
        if ((sum_total >= block)); then
            sum_total=$((sum_total - block))
            ((total_blocks += 1))
        fi
        if ((received_x100 >= block)); then
            received_x100=$((received_x100 - block))
            ((received_blocks += 1))
        fi
    done

    if [[ ${all_totals_known} == true ]] && ((total_blocks || sum_total)); then
        # Divide 100 * received by total. Only exceptionally large transfers
        # need two-word subtraction, bounded by the displayed 100 percent.
        value=0
        while ((received_blocks > 0 && value < 100)); do
            if ((received_blocks < total_blocks || (received_blocks == total_blocks && received_x100 < sum_total))); then
                break
            fi
            received_blocks=$((received_blocks - total_blocks))
            received_x100=$((received_x100 - sum_total))
            if ((received_x100 < 0)); then
                received_x100=$((received_x100 + block))
                received_blocks=$((received_blocks - 1))
            fi
            ((value += 1))
        done
        if ((received_blocks == 0 && total_blocks == 0)); then
            value=$((value + received_x100 / sum_total))
        fi
    elif [[ ${video_audio_fallback_plan} == true ]] \
        && ((${#PLANNED_KEYS[@]} == 2)); then
        first_percent=${ITEM_PERCENT[${PLANNED_KEYS[0]}]:-0}
        second_percent=${ITEM_PERCENT[${PLANNED_KEYS[1]}]:-0}
        value=$(((\
            first_percent * VIDEO_STREAM_FALLBACK_WEIGHT + \
            second_percent * AUDIO_STREAM_FALLBACK_WEIGHT) / (\
            VIDEO_STREAM_FALLBACK_WEIGHT + AUDIO_STREAM_FALLBACK_WEIGHT)))
    else
        value=$((sum_percent / item_count))
    fi
    if ((value > 100)); then
        value=100
    fi
    printf -v "${percent_output}" '%d' "${value}"
}

update_stable_download_display() {
    local global_percent
    local candidate

    calculate_download_percent global_percent
    candidate=$((DOWNLOAD_START + global_percent * (DOWNLOAD_END - DOWNLOAD_START) / 100))
    if ((candidate > DOWNLOAD_END)); then
        candidate=${DOWNLOAD_END}
    fi
    if ((candidate > stable_percent)); then
        stable_percent=${candidate}
    fi
}

format_download_message() {
    local key=$1
    local source=$2
    local percent=$3
    local speed=${4:-}
    local eta=${5:-}
    local index=${ITEM_INDEX[${key}]:-1}
    local total=${planned_items}
    local text
    local speed_pattern=${NATIVE_SPEED_PATTERN}
    local eta_pattern=${NATIVE_ETA_PATTERN}

    if ((total <= 0)); then
        total=${seen_items}
    fi
    if ((total > 1)); then
        text="Downloading item ${index}/${total}"
    elif [[ ${PROFILE} == audio ]]; then
        text='Downloading the audio track'
    else
        text='Downloading the media'
    fi
    if ((percent >= 0)); then
        text+=" - ${percent}%"
    else
        text+=' - size unknown'
    fi
    if [[ ${source} == aria2 ]]; then
        text+=' (aria2c)'
        speed_pattern=${ARIA_SPEED_PATTERN}
        eta_pattern=${ARIA_ETA_PATTERN}
    fi
    # These two fields are the only tool-provided text copied to Zenity.
    if ((${#speed} <= 32)) && [[ ${speed} =~ ${speed_pattern} ]]; then
        text+=" - ${speed}"
    fi
    if ((${#eta} <= 24)) && [[ -n ${eta} && ${eta} =~ ${eta_pattern} ]]; then
        text+=" - ${eta} remaining"
    fi
    message=${text}
}

handle_plan() {
    local _prefix=$1
    local _media_id=$2
    local combined_id=$3
    local first_id=$4
    local second_id=$5

    set_plan "${combined_id}" "${first_id}" "${second_id}"
}

handle_v2_progress() {
    local _prefix=$1
    local _media_id=$2
    local format_id=$3
    local status=$4
    local downloaded_text=$5
    local total_text=$6
    local estimate_text=$7
    local fragment_index_text=$8
    local fragment_count_text=$9
    local percent_text=${10}
    local speed=${11}
    local eta=${12}
    local key
    local downloaded
    local total
    local estimate estimate_fraction=''
    local fragment_index
    local fragment_count
    local percent

    if [[ ${phase} == postprocessing || ${phase} == verifying ]]; then
        return 0
    fi
    phase='downloading'
    resolve_native_key "${format_id}"
    key=${RESOLVED_KEY}
    [[ -n ${key} ]] || return 0
    register_item "${key}"

    sanitize_integer downloaded "${downloaded_text}"
    sanitize_integer total "${total_text}"
    # yt-dlp prints estimated byte counts as integers or decimal floats.
    # Discard sub-byte precision before arithmetic, retaining the domain bound.
    if [[ ${estimate_text} =~ ^([0-9]{1,16})[.]([0-9]{1,17})$ ]]; then
        estimate_text=${BASH_REMATCH[1]}
        estimate_fraction=${BASH_REMATCH[2]}
    fi
    sanitize_integer estimate "${estimate_text}"
    if ((estimate == MAX_SAFE_COUNTER)) && [[ ${estimate_fraction} == *[1-9]* ]]; then
        estimate=0
    fi
    sanitize_integer fragment_index "${fragment_index_text}"
    sanitize_integer fragment_count "${fragment_count_text}"
    sanitize_percent percent "${percent_text}"

    if ((fragment_count > 1 && fragment_index == 0)) \
        && [[ ${status} != finished ]]; then
        # yt-dlp's native HLS downloader can emit a tiny manifest/bootstrap
        # record as 100% before fragment 1/N starts. It is not media progress.
        downloaded=0
        total=0
        percent=0
    else
        if ((total <= 0 && estimate > 0)); then
            total=${estimate}
        fi
        if ((total > 0)); then
            percent=$((downloaded * 100 / total))
        elif ((fragment_count > 0)); then
            percent=$((fragment_index * 100 / fragment_count))
        fi
    fi
    if [[ ${status} == finished ]]; then
        percent=100
        # A final hook may omit both byte totals. A displayed percentage
        # alone does not establish completion of a component.
        if ((total == 0)); then
            total=${ITEM_TOTAL[${key}]:-0}
        fi
        if ((total > 0)); then
            downloaded=${total}
        fi
    fi
    if ((percent > 100)); then
        percent=100
    fi
    if ((percent >= 0 && percent > ${ITEM_PERCENT[${key}]:-0})); then
        ITEM_PERCENT[${key}]=${percent}
    fi
    if ((downloaded > ${ITEM_DOWNLOADED[${key}]:-0})); then
        ITEM_DOWNLOADED[${key}]=${downloaded}
    fi
    if ((total > 0)); then
        ITEM_TOTAL[${key}]=${total}
    fi

    update_stable_download_display
    format_download_message "${key}" native "${percent}" "${speed}" "${eta}"
}

handle_legacy_progress() {
    local _prefix=$1
    local _status=$2
    local percent_text=$3
    local speed=$4
    local eta=$5
    local key
    local percent

    if [[ ${phase} == postprocessing || ${phase} == verifying ]]; then
        return 0
    fi
    phase='downloading'
    resolve_native_key ''
    key=${RESOLVED_KEY}
    [[ -n ${key} ]] || return 0
    register_item "${key}"
    sanitize_percent percent "${percent_text}"
    if ((percent >= 0 && percent > ${ITEM_PERCENT[${key}]:-0})); then
        ITEM_PERCENT[${key}]=${percent}
    fi
    update_stable_download_display
    format_download_message "${key}" native "${percent}" "${speed}" "${eta}"
}

handle_aria_plan() {
    local _prefix=$1
    local count_text=$2
    local slot weighted=false
    local -a slots=()
    [[ ${count_text} =~ ^([1-9]|1[0-6])$ ]] || return 0
    for ((slot = 0; slot < count_text; slot++)); do
        slots+=('')
    done
    if [[ ${PROFILE} == video && ${count_text} == 2 ]]; then
        weighted=true
    fi
    apply_plan aria "${weighted}" "${slots[@]}"
}

handle_aria_progress() {
    local line=$1
    local gid
    local key
    local percent=-1
    local speed=''
    local eta=''
    local downloaded_text=''
    local total_text=''
    local downloaded=0
    local total=0

    if [[ ${phase} == postprocessing || ${phase} == verifying ]]; then
        return 0
    fi
    if [[ ! ${line} =~ ^\[#([[:xdigit:]]+)[[:space:]] ]]; then
        return 0
    fi
    gid=${BASH_REMATCH[1]}
    resolve_aria_key "${gid}"
    key=${RESOLVED_KEY}
    [[ -n ${key} ]] || return 0
    phase='downloading'
    if ((planned_items <= 0)); then
        if [[ ${PROFILE} == video ]]; then
            planned_items=2
        else
            planned_items=1
        fi
        if ((seen_items > planned_items)); then
            planned_items=${seen_items}
        fi
    fi

    if [[ ${line} =~ [[:space:]]([^/[:space:]]+)/([^()[:space:]]+)\(([0-9]{1,3})%\) ]]; then
        downloaded_text=${BASH_REMATCH[1]}
        total_text=${BASH_REMATCH[2]}
        percent=$((10#${BASH_REMATCH[3]}))
        parse_aria_size downloaded "${downloaded_text}"
        parse_aria_size total "${total_text}"
    elif [[ ${line} =~ \(([0-9]{1,3})%\) ]]; then
        percent=$((10#${BASH_REMATCH[1]}))
    fi

    if ((percent > 100)); then
        percent=100
    fi
    if ((percent >= 0 && percent > ${ITEM_PERCENT[${key}]:-0})); then
        ITEM_PERCENT[${key}]=${percent}
    fi
    if ((downloaded > ${ITEM_DOWNLOADED[${key}]:-0})); then
        ITEM_DOWNLOADED[${key}]=${downloaded}
    fi
    if ((total > 0)); then
        ITEM_TOTAL[${key}]=${total}
    fi

    # Strip the console frame and optional following status blocks. A stray
    # bracket or arbitrary suffix inside a field must reach the validator.
    line=${line%%'] ['*}
    line=${line%']'}
    if [[ ${line} == *' DL:'* ]]; then
        speed=${line##* DL:}
    elif [[ ${line} == *' SPD:'* ]]; then
        speed=${line##* SPD:}
    fi
    speed=${speed%% UL:*}
    speed=${speed%% ETA:*}
    if [[ ${line} == *' ETA:'* ]]; then
        eta=${line##* ETA:}
    fi

    update_stable_download_display
    format_download_message "${key}" aria2 "${percent}" "${speed}" "${eta}"
}

handle_ffmpeg_duration() {
    local _prefix=$1
    local duration_text=${2:-0}

    sanitize_integer ffmpeg_duration_us "${duration_text}"
    ffmpeg_out_time_us=0
    phase='postprocessing'
    if ((stable_percent < POSTPROCESS_START)); then
        stable_percent=${POSTPROCESS_START}
    fi
    message='Remuxing the media into an MKV container...'
}

handle_ffmpeg_progress() {
    local value_text=$1
    local value
    local candidate

    [[ ${phase} == postprocessing ]] || return 0
    ((ffmpeg_duration_us > 0)) || return 0
    sanitize_integer value "${value_text}"
    ((value > ffmpeg_out_time_us)) || return 0
    ffmpeg_out_time_us=${value}
    if ((value >= ffmpeg_duration_us)); then
        candidate=${POSTPROCESS_END}
    else
        candidate=$((POSTPROCESS_START + value * (POSTPROCESS_END - POSTPROCESS_START) / ffmpeg_duration_us))
    fi
    if ((candidate > POSTPROCESS_END)); then
        candidate=${POSTPROCESS_END}
    fi
    if ((candidate > stable_percent)); then
        stable_percent=${candidate}
    fi
}

handle_postprocess() {
    local _prefix=$1
    local _status=$2
    local processor=${3:-}

    # --parse-metadata is implemented by yt-dlp as the MetadataParser
    # postprocessor and runs at pre_process by default, before the media
    # download starts. Its progress hook therefore uses the "postprocess"
    # progress-template even though this is not final media post-processing.
    # Treating it as such would jump Zenity to POSTPROCESS_START (92%) before
    # YTDLP_PLAN/download progress arrives, and the monotonic display would
    # then remain stuck near 92% for the whole transfer.
    if [[ ${processor} == MetadataParser ]]; then
        return 0
    fi

    phase='postprocessing'
    if ((stable_percent < POSTPROCESS_START)); then
        stable_percent=${POSTPROCESS_START}
    fi
    message=$(postprocess_message "${processor}")
}

process_line() {
    local line=$1
    local -a fields=()

    [[ -n ${line} ]] || return 0
    # A repeated completion could otherwise claim the next fallback slot.
    # Restore the previous display without applying the same event twice.
    if [[ ${line} == "${last_line}" ]]; then
        message=${message_before_warning:-${message}}
        message_before_warning=''
        return 0
    fi

    case ${line} in
        'YTDLP_PREPARE|subtitles')
            if [[ ${phase} == analyzing ]]; then
                message='Preparing and verifying the selected subtitles...'
            fi
            ;;
        'YTDLP_STORAGE|local-disk')
            # Keep storage diagnostics in the log without changing the display.
            return 0
            ;;
        ARIA2_PLAN\|*)
            IFS='|' read -r -a fields <<<"${line}"
            ((${#fields[@]} == 2)) || return 0
            handle_aria_plan "${fields[@]:0:2}"
            ;;
        YTDLP_PLAN\|*)
            IFS='|' read -r -a fields <<<"${line}"
            ((${#fields[@]} <= 5)) || return 0
            while ((${#fields[@]} < 5)); do fields+=(''); done
            handle_plan "${fields[@]:0:5}"
            ;;
        YTDLP_PLAN_V2\|*)
            IFS='|' read -r -a fields <<<"${line}"
            ((${#fields[@]} >= 3 && ${#fields[@]} <= 18)) || return 0
            set_multistream_plan "${fields[@]:1}"
            ;;
        YTDLP_PROGRESS_V2\|*)
            IFS='|' read -r -a fields <<<"${line}"
            ((${#fields[@]} <= 12)) || return 0
            while ((${#fields[@]} < 12)); do fields+=(''); done
            handle_v2_progress "${fields[@]:0:12}"
            ;;
        YTDLP_PROGRESS\|*)
            IFS='|' read -r -a fields <<<"${line}"
            ((${#fields[@]} <= 5)) || return 0
            while ((${#fields[@]} < 5)); do fields+=(''); done
            handle_legacy_progress "${fields[@]:0:5}"
            ;;
        YTDLP_POSTPROCESS\|*)
            IFS='|' read -r -a fields <<<"${line}"
            ((${#fields[@]} <= 3)) || return 0
            while ((${#fields[@]} < 3)); do fields+=(''); done
            handle_postprocess "${fields[@]:0:3}"
            ;;
        FFMPEG_PROGRESS_DURATION\|*)
            IFS='|' read -r -a fields <<<"${line}"
            ((${#fields[@]} == 2)) || return 0
            handle_ffmpeg_duration "${fields[@]:0:2}"
            ;;
        out_time_us=*)
            local previous_time=${ffmpeg_out_time_us}
            handle_ffmpeg_progress "${line#out_time_us=}"
            # Preserve the last accepted event across invalid or stale times.
            ((ffmpeg_out_time_us > previous_time)) || return 0
            message=${message_before_warning:-${message}}
            ;;
        \[#*)
            handle_aria_progress "${line}"
            ;;
        *)
            # Unrelated tool diagnostics do not separate progress events.
            return 0
            ;;
    esac
    last_line=${line}
    message_before_warning=''
}

# Preserve the record delimiter so a newline cannot select a sibling path.
resolve_progress_path() {
    (($# == 2)) || return 2
    local canonical=''
    canonical=$(realpath -e -- "$2" 2>/dev/null && printf '.') || return 1
    [[ ${canonical} == /*$'\n.' ]] || return 1
    canonical=${canonical%$'\n.'}
    [[ ${canonical} != *$'\n'* && ${canonical} != *$'\r'* ]] || return 1
    printf -v "$1" '%s' "${canonical}"
}

result_file_confirms_output() {
    local LC_ALL=C
    local candidate=''
    local final_path=''
    local resolved_path=''
    local record_size=''
    local result_fd='' read_status=0
    local bytes=0

    # Bash read discards NUL. Count the bytes and actual LF delimiters so
    # a shortened record cannot silently name a different existing file.
    [[ -f ${RESULT_FILE} && -s ${RESULT_FILE} ]] || return 1
    record_size=$(LC_ALL=C stat -Lc '%s' -- "${RESULT_FILE}" 2>/dev/null) || return 1
    # Silence only the open. A broken stderr pipe must not trigger the
    # progress reader's PIPE trap, but later read diagnostics must survive.
    if ! { command exec {result_fd}<"${RESULT_FILE}"; } 2>/dev/null; then
        monitor_stderr 'Error: unable to open the download result.'
        return 1
    fi
    # Retain the terminal read status across descriptor cleanup.
    while :; do
        IFS= read -r candidate || {
            read_status=$?
            break
        }
        bytes=$((bytes + ${#candidate} + 1))
        if [[ -n ${candidate} ]]; then
            final_path=${candidate}
        fi
    done <&"${result_fd}" || read_status=2
    command exec {result_fd}<&- || return 1
    ((read_status == 1)) || return 1
    if [[ -n ${candidate} ]]; then
        bytes=$((bytes + ${#candidate}))
        final_path=${candidate}
    fi
    test "${bytes}" = "${record_size}" || return 1

    [[ -n ${final_path} && ! -L ${final_path} ]] || return 1
    # shellcheck disable=SC2310 # A malformed record cannot justify completion.
    resolve_progress_path resolved_path "${final_path}" || return 1
    [[ -f ${resolved_path} && ! -L ${resolved_path} ]] || return 1
    [[ ${OUTPUT_DIR} == / ]] || test "${resolved_path:0:${#OUTPUT_DIR}+1}" = "${OUTPUT_DIR}/"
}

render_tick() {
    local rendered=${stable_percent}

    case ${phase} in
        analyzing)
            rendered=$(bounded_advance 0 3 "${display_percent}")
            ;;
        downloading)
            if [[ ${message} == *'size unknown'* ]]; then
                rendered=$(bounded_advance \
                    "${stable_percent}" \
                    "$((stable_percent + 2 > DOWNLOAD_END ? DOWNLOAD_END : stable_percent + 2))" \
                    "${display_percent}")
            fi
            ;;
        postprocessing)
            if ((ffmpeg_duration_us > 0)); then
                rendered=${stable_percent}
            else
                rendered=$(bounded_advance \
                    "${POSTPROCESS_START}" "${POSTPROCESS_END}" "${display_percent}")
            fi
            ;;
        verifying)
            rendered=${VERIFY_PERCENT}
            ;;
        *)
            ;;
    esac
    if ((rendered < display_percent)); then
        rendered=${display_percent}
    fi
    if ((rendered > VERIFY_PERCENT)); then
        rendered=${VERIFY_PERCENT}
    fi
    display_percent=${rendered}
    emit_progress "${display_percent}" "${message}"
}

consume_log_data() {
    local chunk=$1
    local prefix
    local line

    chunk=${chunk//$'\r'/$'\n'}

    # Keep pattern matching bounded to the current 64 KiB read. Accumulating an
    # oversized logical record and then applying Bash glob substitutions to the
    # complete >1 MiB string is unnecessarily expensive. pending_data therefore
    # contains only a bounded unterminated prefix.
    while [[ -n ${chunk} ]]; do
        if [[ ${chunk} == *$'\n'* ]]; then
            prefix=${chunk%%$'\n'*}
            chunk=${chunk:${#prefix}+1}
            if [[ ${discarding_record} == true ]]; then
                discarding_record=false
                continue
            fi

            if ((${#pending_data} + ${#prefix} > MAX_PENDING_CHARS)); then
                pending_data=''
                message_before_warning=${message_before_warning:-${message}}
                message='Progress information contained an oversized record; the download continues...'
                continue
            fi

            line=${pending_data}${prefix}
            pending_data=''
            process_line "${line}"
            continue
        fi

        if [[ ${discarding_record} == true ]]; then
            return 0
        fi
        if ((${#pending_data} + ${#chunk} > MAX_PENDING_CHARS)); then
            pending_data=''
            discarding_record=true
            message_before_warning=${message_before_warning:-${message}}
            message='Progress information contained an oversized record; the download continues...'
            return 0
        fi

        pending_data+=${chunk}
        return 0
    done
}

initialize_progress_inputs() {
    local log_file=''
    local worker_pid=''
    local result_file=''
    local profile=''
    local output_dir=''

    readonly DOWNLOAD_START=5
    readonly DOWNLOAD_END=90
    readonly VIDEO_STREAM_FALLBACK_WEIGHT=80
    readonly AUDIO_STREAM_FALLBACK_WEIGHT=20
    readonly POSTPROCESS_START=92
    readonly POSTPROCESS_END=98
    readonly VERIFY_PERCENT=99
    readonly MAX_PENDING_CHARS=1048576
    readonly MAX_SAFE_COUNTER=9000000000000000
    readonly NATIVE_SPEED_PATTERN='^[ ]{0,10}[0-9]{1,4}([.][0-9]{1,2})?([KMGTPEZY]i)?B/s[ ]{0,2}$'
    readonly NATIVE_ETA_PATTERN='^[ ]{0,8}([0-9]{2}:)?[0-5][0-9]:[0-5][0-9][ ]{0,2}$'
    readonly ARIA_SPEED_PATTERN='^[0-9]{1,10}([.][0-9]{1,2})?(B|[KMG]iB?)$'
    readonly ARIA_ETA_PATTERN='^([0-9]{1,6}h)?([1-5]?[0-9]m)?([1-5]?[0-9]s)?$'

    if (($# != 5 && $# != 6)); then
        usage
        exit 2
    fi

    log_file=$1
    worker_pid=$2
    result_file=$3
    profile=$4
    output_dir=$5

    # shellcheck disable=SC2310 # Each resolution failure rejects the supplied directory.
    if ! resolve_progress_path output_dir "${output_dir}" \
        || [[ ! -d ${output_dir} ]]; then
        monitor_stderr "Error: invalid output directory: $5"
        exit 2
    fi

    if [[ ! ${worker_pid} =~ ^[1-9][0-9]*$ ]]; then
        monitor_stderr "Error: invalid worker PID: ${worker_pid}"
        exit 2
    fi
    if (($# == 6)) && [[ ! ${6} =~ ^[1-9][0-9]*$ ]]; then
        monitor_stderr 'Error: invalid worker start time.'
        exit 2
    fi
    case ${profile} in
        video | audio) ;;
        *)
            monitor_stderr "Error: invalid profile: ${profile}"
            exit 2
            ;;
    esac
    if [[ ! -f ${log_file} || ! -r ${log_file} ]]; then
        monitor_stderr "Error: progress log is missing or unreadable: ${log_file}"
        exit 66
    fi

    readonly LOG_FILE=${log_file}
    readonly WORKER_PID=${worker_pid}
    readonly WORKER_START_TIME=${6-}
    readonly RESULT_FILE=${result_file}
    readonly PROFILE=${profile}
    readonly OUTPUT_DIR=${output_dir}
}

initialize_progress_state() {
    declare -gA ITEM_PERCENT=()
    declare -gA ITEM_DOWNLOADED=()
    declare -gA ITEM_TOTAL=()
    declare -gA ITEM_INDEX=()
    declare -gA ARIA_GID_ITEM=()
    declare -gA ARIA_KEY_ASSIGNED=()

    declare -ga PLANNED_KEYS=()
    declare -ga PLANNED_FORMAT_IDS=()
    declare -ga NATIVE_FORMAT_IDS=()
    declare -ga NATIVE_FORMAT_KEYS=()

    planned_items=0
    seen_items=0
    stable_percent=0
    display_percent=0
    message='Analyzing the webpage...'
    phase='analyzing'
    message_before_warning=''
    ffmpeg_duration_us=0
    ffmpeg_out_time_us=0
    last_line=''
    RESOLVED_KEY=''
    SANITIZED_IDENTIFIER=''
    pending_data=''
    discarding_record=false
    video_audio_fallback_plan=false
    plan_kind=none
}

open_progress_log() {
    # Read the regular log file directly through a persistent descriptor. Bash's
    # read -N returns all bytes currently available at EOF, including a partial
    # record, so no asynchronous tail/tr pipeline or timed-read fragment can be
    # lost. Carriage-return console updates are normalized in memory.
    # Keep FD 3 in this shell. Suppress only Bash's redirection diagnostic,
    # which would otherwise reach the same failed stderr before ours.
    # In POSIX mode a special builtin can exit the shell on redirection
    # failure. Keep the descriptor on success and the explicit status on error.
    if ! { command exec 3<"${LOG_FILE}"; } 2>/dev/null; then
        monitor_stderr "Error: unable to open progress log: ${LOG_FILE}"
        return 66
    fi
}

# Never join fragments across a failed read. Resume at the next delimiter
# if the worker is still writing. Completion depends on its separate receipt.
discard_damaged_progress_record() {
    pending_data=''
    message_before_warning=${message_before_warning:-${message}}
    discarding_record=true
    message='Progress information is unavailable; the download continues...'
}

drain_progress_log() {
    local chunk='' read_status

    while true; do
        chunk=''
        read_status=0
        # A diagnostic on stderr cannot tell us whether the progress reader left.
        trap '' PIPE
        IFS= read -r -N 65536 chunk <&3 || read_status=$?
        trap 'exit 0' PIPE
        if ((read_status != 0 && read_status != 1)); then
            discard_damaged_progress_record
            return 0
        fi
        [[ -n ${chunk} ]] || break
        consume_log_data "${chunk}"
    done
    if [[ -n ${pending_data} ]]; then
        process_line "${pending_data}"
        pending_data=''
    fi
}

monitor_worker_progress() {
    local chunk=''
    local read_status=0
    local pause_status=0
    local observation_failed=false

    while true; do
        chunk=''
        read_status=0
        trap '' PIPE
        IFS= read -r -N 65536 chunk <&3 || read_status=$?
        trap 'exit 0' PIPE
        # A regular file reports status 1 at its current EOF. That is expected
        # while the worker is still appending; poll at a bounded rate rather than
        # spinning. Any other read failure is surfaced but does not abort the
        # download worker.
        if ((read_status != 0 && read_status != 1)); then
            discard_damaged_progress_record
            chunk=''
        elif [[ -n ${chunk} ]]; then
            consume_log_data "${chunk}"
        fi
        if [[ ! -r ${LOG_FILE} ]]; then
            message_before_warning=${message_before_warning:-${message}}
            message='Progress information is unavailable; the download continues...'
        fi

        # shellcheck disable=SC2310 # Only confirmed exit permits a final drain.
        if process_is_running "${WORKER_PID}" "${WORKER_START_TIME-}"; then
            observation_failed=false
        elif (($? == 1)); then
            # The worker has stopped, but it may have appended bytes after the read
            # at the top of this iteration. Drain the regular file to its final EOF
            # before processing a last unterminated record.
            drain_progress_log
            render_tick
            break
        elif [[ ${observation_failed} == true ]]; then
            monitor_stderr 'Error: unable to confirm download worker presence.'
            exit 1
        else
            # One fresh observation on the next progress tick. A persistent
            # reader failure must not hold the progress dialog open forever.
            observation_failed=true
        fi

        render_tick
        if [[ -z ${chunk} ]]; then
            # Isolate only the timer. The monitor must retain its live output
            # and its log offset for the whole pause.
            sleep 0.4 3<&- 0<>/dev/null 1>&0 2>&0 || {
                pause_status=$?
                monitor_stderr 'Error: progress polling delay failed.'
                exit "${pause_status}"
            }
        fi
    done
}

report_progress_completion() {
    # The atomic result file is necessary but not sufficient: confirm that its
    # final path names an actual regular file before presenting 100 percent.
    # A read diagnostic sent to a broken stderr pipe must not run the
    # parent's progress-reader PIPE trap before the final status is emitted.
    # shellcheck disable=SC2310 # Predicate failure is the expected incomplete case.
    if (result_file_confirms_output); then
        phase='verifying'
        message='Verifying the final media file...'
        emit_progress "${VERIFY_PERCENT}" "${message}"
        emit_progress 100 'Download complete.'
    else
        emit_progress "${display_percent}" 'Download ended before the final file was confirmed.'
    fi
}

main() {
    # Read bounded byte records and parse their ASCII fields in the same locale.
    local -x LC_ALL=C
    # Format IDs, protocol tokens and display units are case-sensitive even
    # when the launching shell exports nocasematch through BASHOPTS.
    shopt -u nocasematch
    trap cleanup EXIT
    trap 'exit 0' PIPE
    # Bash defers caught signals until it has waited for the foreground
    # command. Do not leave an idle timer behind when the GUI stops us.
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    initialize_progress_inputs "$@"
    initialize_progress_state
    open_progress_log
    monitor_worker_progress
    report_progress_completion
}

main "$@"
