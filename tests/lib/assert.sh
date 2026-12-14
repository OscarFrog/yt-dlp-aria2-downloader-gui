#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/assert.sh
# Purpose     : Provide shared assertion helpers for shell integration tests.
# ==============================================================================

# This file is sourced by the test scripts. It intentionally does not change
# the caller's shell options. Command substitutions remove trailing newlines;
# ASSERT_OUTPUT, ASSERT_STDOUT, and ASSERT_STDERR therefore represent textual
# output, not byte-exact output.
# Assertion helpers must be invoked as simple commands, not from a pipeline or
# command substitution where exit would terminate only a subshell.

# shellcheck disable=SC2034 # Read by test suites that source this file.
ASSERT_OUTPUT=''
# shellcheck disable=SC2034 # Read by test suites that source this file.
ASSERT_STDOUT=''
# shellcheck disable=SC2034 # Read by test suites that source this file.
ASSERT_STDERR=''

# Diagnostic writers run in subshells so an unavailable stderr, including a
# closed pipe, cannot prevent cleanup or replace the assertion status.

# Abort the current test with an assertion-failure message.
fail() {
    (printf 'FAIL: %s\n' "$*") >&2 || :
    exit 1
}

# Abort the current test for invalid harness usage or setup.
test_error() {
    (printf 'TEST ERROR: %s\n' "$*") >&2 || :
    exit 2
}

# Require one command name to resolve through PATH.
require_test_command() {
    (($# == 1)) || test_error "require_test_command requires 1 argument; got $#."
    local command_name=$1

    if ! command -v -- "${command_name}" >/dev/null 2>&1; then
        (printf 'TEST ERROR: required command was not found: %s\n' \
            "${command_name}") >&2 || :
        exit 127
    fi
}

# Require a path to be a readable regular file.
assert_readable_file() {
    (($# == 2)) || test_error "assert_readable_file requires 2 arguments; got $#."
    local file=$1
    local label=$2

    [[ -f ${file} ]] || fail "${label}: not a regular file: ${file}"
    [[ -r ${file} ]] || fail "${label}: file is not readable: ${file}"
}

# Require a symbolic link to resolve to the expected textual target.
assert_link_target() {
    (($# == 3)) || test_error "assert_link_target requires 3 arguments; got $#."
    local link_path=$1
    local expected_target=$2
    local label=$3
    local actual_target=''

    # Command substitution strips trailing newlines. Append a non-newline byte
    # only after a successful read and remove that one byte before comparing.
    if actual_target=$(readlink -n -- "${link_path}" && printf '.'); then
        actual_target=${actual_target%.}
    else
        fail "${label}: unable to read link ${link_path} (status $?)"
    fi
    builtin test "${actual_target}" = "${expected_target}" \
        || fail "${label}: expected ${expected_target}, found ${actual_target}"
}

# Require a path to expose the expected numeric permission mode.
assert_path_mode() {
    (($# == 3)) || test_error "assert_path_mode requires 3 arguments; got $#."
    local path=$1
    local expected_mode=$2
    local label=$3
    local actual_mode=''

    if ! actual_mode=$(stat -c '%a' -- "${path}"); then
        fail "${label}: unable to read permissions for ${path}"
    fi
    [[ ${actual_mode} == "${expected_mode}" ]] \
        || fail "${label}: expected mode ${expected_mode}, found ${actual_mode}"
}

# Require a command name or explicit path to be invocable.
assert_invocable_command() {
    (($# == 2)) || test_error "assert_invocable_command requires 2 arguments; got $#."
    local command_name=$1
    local label=$2

    if [[ ${command_name} == */* ]]; then
        [[ -f ${command_name} && -x ${command_name} ]] \
            || test_error "${label}: command is absent or not executable: ${command_name}"
    elif ! command -v -- "${command_name}" >/dev/null 2>&1; then
        test_error "${label}: command cannot be resolved: ${command_name}"
    fi
}

# Normalize an expected exit status into 0..255 and assign it by name.
validate_expected_status() {
    (($# == 3)) || test_error "validate_expected_status requires 3 arguments; got $#."
    local raw=$1
    local label=$2
    local output_name=$3
    local normalized=''

    [[ ${raw} =~ ^[0123456789]+$ ]] \
        || test_error "${label}: expected status is not an integer: ${raw}"
    [[ ${raw} =~ ^0*([0123456789]{1,3})$ ]] \
        || test_error "${label}: expected status is outside 0-255: ${raw}"

    normalized=${BASH_REMATCH[1]}
    [[ -n ${normalized} ]] || normalized=0
    ((10#${normalized} <= 255)) \
        || test_error "${label}: expected status is outside 0-255: ${raw}"

    printf -v "${output_name}" '%d' "$((10#${normalized}))"
}

# Run a command, require its status, and expose combined output in ASSERT_OUTPUT.
assert_status() {
    (($# >= 3)) || test_error \
        'assert_status requires an expected status, a label, and a command.'
    local expected=$1
    local label=$2
    shift 2
    local actual=0
    local output=''

    validate_expected_status "${expected}" "${label}" expected
    assert_invocable_command "$1" "${label}"

    ASSERT_OUTPUT=''
    output=$("$@" 2>&1) || actual=$?

    if ((actual != expected)); then
        (
            printf 'FAIL: %s\n' "${label}"
            printf 'Expected status: %d\n' "${expected}"
            printf 'Actual status:   %d\n' "${actual}"
            printf 'Command:'
            printf ' %q' "$@"
            printf '\nOutput:\n%s\n' "${output}"
        ) >&2 || :
        exit 1
    fi

    ASSERT_OUTPUT=${output}
}

# Run a command and expose validated stdout/stderr separately.
assert_status_split() {
    (($# >= 3)) || test_error \
        'assert_status_split requires an expected status, a label, and a command.'
    local expected=$1
    local label=$2
    shift 2
    local actual=0
    local temporary_dir
    local stdout_file
    local stderr_file
    local stdout_status=0
    local stderr_status=0

    validate_expected_status "${expected}" "${label}" expected
    assert_invocable_command "$1" "${label}"

    temporary_dir=$(mktemp -d) \
        || test_error "${label}: unable to create output-capture directory"
    stdout_file="${temporary_dir}/stdout"
    stderr_file="${temporary_dir}/stderr"

    ASSERT_STDOUT=''
    ASSERT_STDERR=''
    ("$@") >"${stdout_file}" 2>"${stderr_file}" || actual=$?
    ASSERT_STDOUT=$(cat -- "${stdout_file}" 2>/dev/null) || stdout_status=$?
    ASSERT_STDERR=$(cat -- "${stderr_file}" 2>/dev/null) || stderr_status=$?
    if ((actual != expected)); then
        (
            printf 'FAIL: %s\n' "${label}"
            printf 'Expected status: %d\n' "${expected}"
            printf 'Actual status:   %d\n' "${actual}"
            printf 'Command:'
            printf ' %q' "$@"
            printf '\n'
            if ((stdout_status == 0)); then printf 'Stdout:\n%s\n' "${ASSERT_STDOUT}"; fi
            if ((stderr_status == 0)); then printf 'Stderr:\n%s\n' "${ASSERT_STDERR}"; fi
        ) >&2 || :
    fi
    # A failed read can produce partial data. Keep its status and discard
    # that stream before cleaning up, even if the worker also failed.
    if ((stdout_status != 0)); then
        ASSERT_STDOUT=''
        (printf 'TEST ERROR: %s: unable to read captured stdout (status %d, command status %d)\n' \
            "${label}" "${stdout_status}" "${actual}") >&2 || :
    fi
    if ((stderr_status != 0)); then
        ASSERT_STDERR=''
        (printf 'TEST ERROR: %s: unable to read captured stderr (status %d, command status %d)\n' \
            "${label}" "${stderr_status}" "${actual}") >&2 || :
    fi
    if ! rm -rf -- "${temporary_dir}"; then
        test_error "${label}: unable to remove output-capture directory: ${temporary_dir}"
    fi
    ((stdout_status == 0 && stderr_status == 0)) || exit 2
    ((actual == expected)) || exit 1
}

# Require exact string equality.
assert_equals() {
    (($# == 3)) || test_error "assert_equals requires 3 arguments; got $#."
    local expected=$1
    local actual=$2
    local label=$3

    # The test builtin compares literal strings regardless of nocasematch.
    if builtin test "${actual}" != "${expected}"; then
        (printf 'FAIL: %s\nExpected: %s\nActual:   %s\n' \
            "${label}" "${expected}" "${actual}") >&2 || :
        exit 1
    fi
}

# Keep the caller's matching options intact while comparing an admitted non-empty needle.
_text_contains_literal() {
    local status=0 verdict=''
    shopt -q nocasematch || status=$?
    if ((status == 1)); then
        [[ $1 == *"$2"* ]]
        return
    fi
    ((status == 0)) || test_error "Cannot inspect nocasematch (status ${status})."

    # A failed subshell must never certify the absence of private text.
    verdict=$(
        shopt -u nocasematch || exit "$?"
        if [[ $1 == *"$2"* ]]; then
            printf '0'
        else
            printf '1'
        fi
    ) || test_error "Cannot compare literal text (status $?)."
    case ${verdict} in
        0 | 1) return "${verdict}" ;;
        *) test_error 'Cannot compare literal text (no verdict).' ;;
    esac
}

# Compare every byte, including one LF added after the expected text.
# Only cmp itself may report a mismatch (1). Bash also uses 1 when it
# cannot open a redirection, so prepare the input on the enclosing group.
assert_file_text_lf() {
    (($# == 4)) || test_error 'assert_file_text_lf requires a path, text and two diagnostic labels.'
    local file=$1 expected=$2 mismatch=$3 unavailable=$4 status=0
    [[ ${file} != - ]] || file=./-
    { cmp -s -- "${file}" - || status=$?; } <<<"${expected}" 2>/dev/null \
        || test_error "${unavailable} (comparison setup failed)."
    case ${status} in
        0) ;;
        1) fail "${mismatch}" ;;
        *) test_error "${unavailable} (cmp status ${status})." ;;
    esac
}

# Require a string to contain a non-empty literal fragment.
assert_text_contains() {
    (($# == 3)) || test_error "assert_text_contains requires 3 arguments; got $#."
    local text=$1
    local needle=$2
    local label=$3

    [[ -n ${needle} ]] \
        || test_error "${label}: assert_text_contains requires a non-empty needle."

    if ! _text_contains_literal "${text}" "${needle}"; then
        (printf 'FAIL: %s\nMissing text: %s\nText:\n%s\n' \
            "${label}" "${needle}" "${text}") >&2 || :
        exit 1
    fi
}

# Require a string not to contain a non-empty literal fragment.
assert_text_not_contains() {
    (($# == 3)) || test_error "assert_text_not_contains requires 3 arguments; got $#."
    local text=$1
    local needle=$2
    local label=$3

    [[ -n ${needle} ]] \
        || test_error "${label}: assert_text_not_contains requires a non-empty needle."

    if _text_contains_literal "${text}" "${needle}"; then
        (printf 'FAIL: %s\nUnexpected text: %s\nText:\n%s\n' \
            "${label}" "${needle}" "${text}") >&2 || :
        exit 1
    fi
}

# grep treats newlines in one argument as separators between alternative
# patterns. Keep the single-line fast path and compare multiline fragments
# as contiguous bytes, including across reads.
_file_contains_literal() {
    local file=$1
    local needle=$2
    local result=''

    if [[ ${needle} != *$'\n'* ]]; then
        [[ ${file} != - ]] || file=./-
        grep -Fq -- "${needle}" "${file}"
        return
    fi

    result=$(
        python3 -I -B - "${file}" "${needle}" <<'PY_LITERAL_FRAGMENT'
import os
import sys


def contains(stream, needle):
    overlap = len(needle) - 1
    previous = b''
    while block := stream.read(65536):
        window = previous + block
        if needle in window:
            return True
        previous = window[-overlap:] if overlap else b''
    return False


try:
    with open(sys.argv[1], 'rb') as stream:
        found = contains(stream, os.fsencode(sys.argv[2]))
except OSError:
    sys.exit(2)
print('present' if found else 'absent')
PY_LITERAL_FRAGMENT
    ) || return 2

    # Reader tokens remain case-sensitive when the caller enables nocasematch.
    builtin test "${result}" = present && return 0
    builtin test "${result}" = absent && return 1
    return 2
}

# Require a readable file to contain a literal fragment.
assert_file_contains() {
    (($# == 3)) || test_error "assert_file_contains requires 3 arguments; got $#."
    local file=$1
    local needle=$2
    local label=$3
    local status=0

    [[ -n ${needle} ]] \
        || test_error "${label}: assert_file_contains requires a non-empty needle."

    assert_readable_file "${file}" "${label}"
    _file_contains_literal "${file}" "${needle}" || status=$?
    case ${status} in
        0) ;;
        1)
            (printf 'FAIL: %s\nMissing text: %s\nFile: %s\n' \
                "${label}" "${needle}" "${file}") >&2 || :
            exit 1
            ;;
        *) test_error "${label}: literal search failed with status ${status}: ${file}" ;;
    esac
}

# Require a readable file not to contain a literal fragment.
assert_file_not_contains() {
    (($# == 3)) || test_error "assert_file_not_contains requires 3 arguments; got $#."
    local file=$1
    local needle=$2
    local label=$3
    local status=0

    [[ -n ${needle} ]] \
        || test_error "${label}: assert_file_not_contains requires a non-empty needle."

    assert_readable_file "${file}" "${label}"
    _file_contains_literal "${file}" "${needle}" || status=$?
    case ${status} in
        0)
            (printf 'FAIL: %s\nUnexpected text: %s\nFile: %s\n' \
                "${label}" "${needle}" "${file}") >&2 || :
            exit 1
            ;;
        1) ;;
        *) test_error "${label}: literal search failed with status ${status}: ${file}" ;;
    esac
}

# Compare a single LF-delimited record, including when the file contains NUL.
_file_has_exact_line() {
    local file=$1
    [[ ${file} != - ]] || file=./-
    LC_ALL=C grep -aFxq -- "$2" "${file}"
}

# Require a readable file to contain one exact complete line.
assert_file_has_line() {
    (($# == 3)) || test_error "assert_file_has_line requires 3 arguments; got $#."
    local file=$1
    local expected=$2
    local label=$3
    local status=0

    assert_readable_file "${file}" "${label}"
    [[ ${expected} != *$'\n'* ]] || test_error "${label}: expected line contains a newline."
    _file_has_exact_line "${file}" "${expected}" || status=$?
    case ${status} in
        0) ;;
        1)
            (printf 'FAIL: %s\nExpected complete line: %s\nFile: %s\n' \
                "${label}" "${expected}" "${file}") >&2 || :
            exit 1
            ;;
        *) test_error "${label}: grep failed with status ${status}: ${file}" ;;
    esac
}

# Require a readable file not to contain one exact complete line.
assert_file_has_no_line() {
    (($# == 3)) || test_error "assert_file_has_no_line requires 3 arguments; got $#."
    local file=$1
    local unexpected=$2
    local label=$3
    local status=0

    assert_readable_file "${file}" "${label}"
    [[ ${unexpected} != *$'\n'* ]] || test_error "${label}: unexpected line contains a newline."
    _file_has_exact_line "${file}" "${unexpected}" || status=$?
    case ${status} in
        0)
            (printf 'FAIL: %s\nUnexpected complete line: %s\nFile: %s\n' \
                "${label}" "${unexpected}" "${file}") >&2 || :
            exit 1
            ;;
        1) ;;
        *) test_error "${label}: grep failed with status ${status}: ${file}" ;;
    esac
}
