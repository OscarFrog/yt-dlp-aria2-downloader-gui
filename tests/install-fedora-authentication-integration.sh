#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/install-fedora-authentication-integration.sh
# Purpose     : Verify fail-closed Fedora RPM authentication and root staging.
# ==============================================================================

set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
PROJECT_DIR=$(cd -- "${SCRIPT_DIR}/.." && pwd -P)
readonly SCRIPT_DIR PROJECT_DIR

# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/assert.sh
source "${SCRIPT_DIR}/lib/assert.sh"

TEST_ROOT=''

cleanup() {
    trap - EXIT HUP INT TERM
    if [[ -n ${TEST_ROOT} ]]; then
        rm -rf -- "${TEST_ROOT}" || true
    fi
}

prepare_fixture() {
    local library_copy=$1
    local mock_bin=$2

    # install-fedora.sh is an executable, not a sourced library. Remove only
    # its final main invocation in the private test copy so the real functions
    # and constants can be exercised without a privileged transaction.
    sed '$d' "${PROJECT_DIR}/src/install-fedora.sh" >"${library_copy}"
    chmod 0600 -- "${library_copy}"

    mkdir -p -- "${mock_bin}"

    cat >"${mock_bin}/curl" <<'EOF_CURL'
#!/usr/bin/env bash
set -euo pipefail
[[ ${1:-} == --disable ]] || {
    printf 'RPM Fusion download did not disable curl configuration first.\n' >&2
    exit 64
}
if [[ ${MOCK_CURL_FAIL:-0} == 1 ]]; then
    trap 'printf "%s\0" curl "$?" >>"${MOCK_FUSION_EVENTS:?}"' EXIT
    exit 22
fi
output=''
previous=''
for argument in "$@"; do
    if [[ ${previous} == --output ]]; then
        output=${argument}
        previous=''
        continue
    fi
    [[ ${argument} == --output ]] && previous=--output
done
[[ -n ${output} ]] || exit 64
case ${output##*/} in
    RPM-GPG-KEY-rpmfusion-free-fedora-2020) source_role=key ;;
    rpmfusion-free-release-45.noarch.rpm) source_role=rpm ;;
    *) exit 70 ;;
esac
printf 'fixture-%s\n' "${source_role}" >"${output}"
if [[ -n ${MOCK_RPMFUSION_ORIGINALS:-} ]]; then
    [[ ${output} == /* ]] || exit 70
    ln -sT -- "${output}" "${MOCK_RPMFUSION_ORIGINALS}/${source_role}.download"
fi
EOF_CURL

    cat >"${mock_bin}/gpg" <<'EOF_GPG'
#!/usr/bin/env bash
set -euo pipefail
if [[ ${MOCK_GPG_FAIL:-0} == 1 ]]; then
    trap 'printf "%s\0" gpg "$?" >>"${MOCK_FUSION_EVENTS:?}"' EXIT
    exit 2
fi
if [[ ${MOCK_APPLICATION_STAGE:-0} == 1 && ${*: -1} == */signing-key.asc ]]; then
    key_path=${*: -1}
    key_content=$(<"${key_path}")
    if [[ ${key_content} == verified-key ]]; then
        primary_fingerprint=7B54065FE061E78ED2C96252E3BE996196ABEA7F
        signing_fingerprint=1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    else
        primary_fingerprint=0000000000000000000000000000000000000000
        signing_fingerprint=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
    fi
    printf '%s\n' \
        'pub:-:4096:1:0000000000000000:0:0:::::c:' \
        "fpr:::::::::${primary_fingerprint}:" \
        'sub:-:4096:1:1111111111111111:0:0:::::s:' \
        "fpr:::::::::${signing_fingerprint}:"
    exit 0
fi
if [[ ${MOCK_RPMFUSION_STAGE_MUTATION:-0} == 1 ]]; then
    key_path=${*: -1}
    key_content=$(<"${key_path}")
    printf 'rpmfusion-gpg-path=%s\nrpmfusion-gpg-content=%s\n' \
        "${key_path}" "${key_content}" >>"${MOCK_STAGE_LOG}"
    [[ ${key_content} == fixture-key ]] || exit 2
fi
validity=${MOCK_GPG_VALIDITY:--}
fingerprint=${MOCK_GPG_FINGERPRINT:-E9A491A3DE247814E7E067EAE06F8ECDD651FF2E}
printf 'pub:%s:4096:1:0000000000000000:0:0:::::scESC:\n' "${validity}"
printf 'fpr:::::::::%s:\n' "${fingerprint}"
EOF_GPG

    cat >"${mock_bin}/uname" <<'EOF_UNAME'
#!/usr/bin/env bash
if [[ ${1:-} == -m && -n ${MOCK_KERNEL_ARCH:-} ]]; then
    printf '%s\n' "${MOCK_KERNEL_ARCH}"
else
    exec /usr/bin/uname "$@"
fi
EOF_UNAME

    cat >"${mock_bin}/rpm" <<'EOF_RPM'
#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} == -E && ${2:-} == '%{?fedora} %{_arch}' ]]; then
    printf '%s %s\n' "${MOCK_FEDORA_VERSION:?}" "${MOCK_RPM_ARCH:-x86_64}"
    exit 0
fi
if [[ ${1:-} == -E && ${2:-} == '%{_arch}' ]]; then
    printf '%s\n' "${MOCK_RPM_ARCH:-x86_64}"
    exit 0
fi
if [[ ${1:-} == -q && $# == 2 ]]; then
    [[ $2 == yt-dlp-aria2-downloader-gui || $2 == ffmpeg ]] || exit 64
    exit 0
fi
if [[ ${1:-} == -qa ]]; then
    [[ $# == 5 && ${LC_ALL:-} == C && $2 == --qf &&
        $3 == '%{NAME}:%{EPOCHNUM}:%{VERSION}:%{ARCH}\n' && $4 == name=rpm ]] || exit 64
    if [[ -n ${MOCK_FUSION_EVENTS:-} ]]; then
        printf '%s\0' query "$@" >>"${MOCK_FUSION_EVENTS}"
    fi
    if [[ -n ${MOCK_INSTALLED_QUERY_LOG:-} ]]; then
        printf '%s\0' "$@" >>"${MOCK_INSTALLED_QUERY_LOG}" || exit 74
        [[ $5 == name=rpmfusion-free-release ]] || exit 64
    fi
    case ${MOCK_INSTALLED_RESULT:-normal} in
        empty) exit 0 ;;
        truncated) printf 'rpm:0:6.1.0:x86_64'; exit 0 ;;
        missing-witness) printf '%s\n' 'rpmfusion-free-release:0:45:noarch'; exit 0 ;;
        repeated)
            printf '%s\n' 'rpmfusion-free-release:0:45:noarch' 'rpmfusion-free-release:0:45:noarch'
            ;;
        duplicate) printf '%s\n' 'rpm:0:6.1.0:x86_64' ;;
        error) printf '%s\n' 'rpm:0:6.1.0:x86_64'; exit 1 ;;
        normal) ;;
        *) exit 64 ;;
    esac
    case $5 in
        name=rpmfusion-free-release)
            if [[ ${MOCK_RPM_FUSION_INSTALLED:-0} == 1 ]]; then
                printf '%s\n' "${MOCK_INSTALLED_RPM_FUSION_ID:-rpmfusion-free-release:0:45:noarch}"
            fi
            printf '%s\n' 'rpm:0:6.1.0:x86_64'
            ;;
        name=ffmpeg-free)
            printf '%s\n' 'rpm:0:6.1.0:x86_64'
            if [[ ${MOCK_FREE_INSTALLED:-0} == 1 ]]; then
                printf '%s\n' 'ffmpeg-free:0:8.1.3:x86_64'
            fi
            ;;
        *) exit 64 ;;
    esac
    exit 0
fi
if [[ ${1:-} == -qp ]]; then
    query_format=''
    previous=''
    for argument in "$@"; do
        if [[ ${previous} == --qf ]]; then
            query_format=${argument}
            previous=''
            continue
        fi
        [[ ${argument} == --qf ]] && previous=--qf
    done
    if [[ ${query_format} == *OPENPGP* ]]; then
        if [[ -n ${MOCK_FUSION_EVENTS:-} ]]; then
            [[ $# == 5 && $2 == --qf && $3 == '%|OPENPGP?{signed}:{unsigned}|\n' &&
                $4 == -- && $5 == /tmp/yt-dlp-aria2-downloader-rpmfusion.*/rpmfusion-release.rpm ]] || exit 64
            printf '%s\0' metadata "${MOCK_FUSION_SIGNATURE:?}" "$5" >>"${MOCK_FUSION_EVENTS}"
            printf '%s\n' "${MOCK_FUSION_SIGNATURE}"
        else
            printf '%s\n' signed
        fi
        exit 0
    fi
    if [[ ${*: -1} == */application.rpm ]]; then
        [[ ${query_format} == '%{NEVRA}\n' ]] || exit 64
        rpm_path=${*: -1}
        [[ $(<"${rpm_path}") == verified-rpm ]] || exit 1
        printf 'yt-dlp-aria2-downloader-gui-%s-1.fc45.%s\n' \
            "${MOCK_APPLICATION_VERSION:?}" "${MOCK_PACKAGE_ARCH:-x86_64}"
        exit 0
    fi
    [[ ${query_format} == '%{NAME}:%{EPOCHNUM}:%{VERSION}:%{ARCH}\n' ]] || exit 64
    if [[ -n ${MOCK_FUSION_EVENTS:-} ]]; then
        printf '%s\0' identity "$@" >>"${MOCK_FUSION_EVENTS}"
    fi
    printf '%s\n' \
        "${MOCK_RPM_FUSION_ID:-rpmfusion-free-release:0:45:noarch}"
    exit 0
fi
exit 64
EOF_RPM

    cat >"${mock_bin}/rpmkeys" <<'EOF_RPMKEYS'
#!/usr/bin/env bash
set -euo pipefail
if [[ -n ${MOCK_FUSION_EVENTS:-} ]]; then
    printf '%s\0' rpmkeys "$#" "$@" >>"${MOCK_FUSION_EVENTS}"
    if [[ ${MOCK_RPMKEYS_CHECK_FAIL:-0} == 1 && ${*: -2:1} == --checksig ]]; then
        # A failure before injection can also produce installer status 65.
        trap 'printf "%s\0" injected "$?" >>"${MOCK_FUSION_EVENTS}"' EXIT
        exit 1
    fi
fi
if [[ ${MOCK_APPLICATION_STAGE:-0} == 1 ]]; then
    operand=${*: -1}
    for argument in "$@"; do
        [[ ${argument} != "${MOCK_ORIGINAL_KEY:?}" ]] || exit 74
    done
    if [[ ${operand} == */rpmfusion-release.rpm || ${operand} == */rpmfusion-key.asc ]]; then
        exit 0
    fi
    if [[ " $* " == *' --checksig '* ]]; then
        [[ $(<"${operand}") == verified-rpm ]] || exit 1
        printf 'isolated-check-path=%s\nisolated-check-content=%s\n' \
            "${operand}" "$(<"${operand}")" >>"${MOCK_STAGE_LOG}"
    elif [[ " $* " == *' --import '* && " $* " != *' --define '* ]]; then
        printf 'system-import-path=%s\nsystem-import-content=%s\n' \
            "${operand}" "$(<"${operand}")" >>"${MOCK_STAGE_LOG}"
        if [[ ${MOCK_FAIL_TRANSACTION:-} == import ]]; then
            printf 'injected=import\n' >>"${MOCK_STAGE_LOG}"
            exit 74
        fi
    fi
fi
if [[ ${MOCK_RPMFUSION_STAGE_MUTATION:-0} == 1 ]]; then
    operand=${*: -1}
    if [[ " $* " == *' --checksig '* ]]; then
        [[ $(<"${operand}") == fixture-rpm ]] || exit 1
        printf 'rpmfusion-isolated-check-path=%s\nrpmfusion-isolated-check-content=%s\n' \
            "${operand}" "$(<"${operand}")" >>"${MOCK_STAGE_LOG}"
    elif [[ " $* " == *' --import '* && " $* " != *' --define '* ]]; then
        printf 'rpmfusion-system-import-path=%s\nrpmfusion-system-import-content=%s\n' \
            "${operand}" "$(<"${operand}")" >>"${MOCK_STAGE_LOG}"
    fi
fi
exit 0
EOF_RPMKEYS

    cat >"${mock_bin}/dnf" <<'EOF_DNF'
#!/usr/bin/env bash
set -euo pipefail
: "${MOCK_DNF_LOG:?}"
if [[ -n ${MOCK_FUSION_EVENTS:-} ]]; then
    printf '%s\0' dnf "$#" "$@" >>"${MOCK_FUSION_EVENTS}"
fi
printf '%q ' "$@" >>"${MOCK_DNF_LOG}"
printf '\n' >>"${MOCK_DNF_LOG}"
if [[ -n ${MOCK_FAIL_TRANSACTION:-} ]]; then
    case ${*: -1} in
        */rpmfusion-release.rpm) phase=fusion ;;
        */application.rpm) phase=application ;;
        unzip) phase=dependencies ;;
        *) exit 91 ;;
    esac
    printf 'transaction=%s\n' "${phase}" >>"${MOCK_STAGE_LOG}"
    if [[ ${phase} == "${MOCK_FAIL_TRANSACTION}" ]]; then
        printf 'injected=%s\n' "${phase}" >>"${MOCK_STAGE_LOG}"
        exit 73
    fi
fi
if [[ ${MOCK_APPLICATION_STAGE:-0} == 1 && ${*: -1} == */application.rpm ]]; then
    application_rpm=${*: -1}
    printf 'dnf-application-path=%s\ndnf-application-content=%s\n' \
        "${application_rpm}" "$(<"${application_rpm}")" >>"${MOCK_STAGE_LOG}"
fi
if [[ ${MOCK_RPMFUSION_STAGE_MUTATION:-0} == 1 && ${*: -1} == */rpmfusion-release.rpm ]]; then
    rpmfusion_rpm=${*: -1}
    printf 'rpmfusion-dnf-path=%s\nrpmfusion-dnf-content=%s\n' \
        "${rpmfusion_rpm}" "$(<"${rpmfusion_rpm}")" >>"${MOCK_STAGE_LOG}"
fi
EOF_DNF

    cat >"${mock_bin}/install" <<'EOF_INSTALL'
#!/usr/bin/env bash
set -euo pipefail
source_path=${*: -2:1}
destination_path=${*: -1}
/usr/bin/install "$@"
if [[ -n ${MOCK_FUSION_EVENTS:-} && ${destination_path##*/} == rpmfusion-release.rpm ]]; then
    printf '%s\n' "${destination_path}" >>"${MOCK_FUSION_EVENTS}.stage"
fi
if [[ ${MOCK_APPLICATION_STAGE:-0} == 1 ]]; then
    case ${source_path} in
        "${MOCK_ORIGINAL_RPM}")
            printf '%s\n' attacker-rpm >"${source_path}"
            ;;
        "${MOCK_ORIGINAL_KEY}")
            printf '%s\n' attacker-key >"${source_path}"
            ;;
    esac
    printf 'stage-copy-source=%s\nstage-copy-destination=%s\n' \
        "${source_path}" "${destination_path}" >>"${MOCK_STAGE_LOG}"
fi
if [[ ${MOCK_RPMFUSION_STAGE_MUTATION:-0} == 1 ]]; then
    case ${destination_path} in
        */rpmfusion-key.asc)
            printf '%s\n' attacker-rpmfusion-key >"${source_path}"
            ;;
        */rpmfusion-release.rpm)
            printf '%s\n' attacker-rpmfusion-rpm >"${source_path}"
            ;;
    esac
    # Read the path recorded by curl while the original is still available.
    case ${destination_path##*/} in
        rpmfusion-key.asc) source_role=key ;;
        rpmfusion-release.rpm) source_role=rpm ;;
        *) exit 70 ;;
    esac
    comparison=0
    cmp -s -- "${MOCK_RPMFUSION_ORIGINALS:?}/${source_role}.download" \
        "${MOCK_RPMFUSION_ORIGINALS}/${source_role}.expected" || comparison=$?
    if ((comparison > 1)); then
        : >"${MOCK_RPMFUSION_ORIGINALS:?}/${source_role}.error"
    fi
    printf '%d\n' "${comparison}" >>"${MOCK_RPMFUSION_ORIGINALS:?}/${source_role}"
    printf 'rpmfusion-stage-copy-source=%s\nrpmfusion-stage-copy-destination=%s\n' \
        "${source_path}" "${destination_path}" >>"${MOCK_STAGE_LOG}"
fi
EOF_INSTALL

    cat >"${mock_bin}/sudo" <<'EOF_SUDO'
#!/usr/bin/env bash
set -euo pipefail
if [[ -n ${MOCK_ROOT_COMMAND_LOG:-} ]]; then
    printf '%q ' "$@" >>"${MOCK_ROOT_COMMAND_LOG}"
    printf '\n' >>"${MOCK_ROOT_COMMAND_LOG}"
fi
exec "$@"
EOF_SUDO

    cat >"${mock_bin}/mktemp" <<'EOF_MKTEMP'
#!/usr/bin/env bash
set -euo pipefail
if [[ -n ${MOCK_ROOT_MKTEMP_LOG:-} ]]; then
    printf 'mktemp ' >>"${MOCK_ROOT_MKTEMP_LOG}"
    printf '%q ' "$@" >>"${MOCK_ROOT_MKTEMP_LOG}"
    printf '\n' >>"${MOCK_ROOT_MKTEMP_LOG}"
fi
exec /usr/bin/mktemp "$@"
EOF_MKTEMP

    chmod 0755 -- "${mock_bin}"/*
}

run_enable_rpm_fusion() {
    local library_copy=$1
    local mock_bin=$2
    shift 2

    # Each invocation is synchronous and owns a fresh trace in this suite's private root.
    : >"${TEST_ROOT}/fusion.events" || test_error 'Cannot initialize the RPM Fusion trace.'
    : >"${TEST_ROOT}/fusion.events.stage" || test_error 'Cannot initialize the RPM Fusion stage record.'
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    env \
        PATH="${mock_bin}:/usr/bin:/bin" \
        MOCK_FUSION_EVENTS="${TEST_ROOT}/fusion.events" \
        MOCK_FUSION_SIGNATURE=signed \
        MOCK_RPMKEYS_CHECK_FAIL=0 \
        MOCK_CURL_FAIL=0 MOCK_GPG_FAIL=0 \
        MOCK_DNF_LOG="${TEST_ROOT}/dnf.log" \
        MOCK_ROOT_COMMAND_LOG="${TEST_ROOT}/root-commands.log" \
        MOCK_STAGE_LOG="${TEST_ROOT}/stage.log" \
        "$@" \
        bash -c 'source "$1"; enable_rpm_fusion "$2"' \
        bash "${library_copy}" 45
}

# Compare the ordered transaction against the package copied by install, independently
# of the paths and flags observed in the rpmkeys and DNF calls.
assert_rpm_fusion_trace() {
    (($# == 1)) || test_error 'assert_rpm_fusion_trace requires one transaction phase.'
    local phase=$1 events="${TEST_ROOT}/fusion.events" comparison=0
    local package='' stage='' keyring='' signature=signed
    local -a isolated=() expected_trace=(query -qa --qf '%{NAME}:%{EPOCHNUM}:%{VERSION}:%{ARCH}\n' name=rpm name=rpmfusion-free-release)
    case ${phase} in
        curl) expected_trace+=(curl 22) ;;
        gpg) expected_trace+=(gpg 2) ;;
        none | unsigned | invalid | identity | install) ;;
        *) test_error 'Unknown RPM Fusion transaction phase.' ;;
    esac
    if [[ ${phase} != none && ${phase} != curl && ${phase} != gpg ]]; then
        package=$(<"${events}.stage") || test_error 'Cannot read the RPM Fusion stage record.'
        [[ ${package} =~ ^/tmp/yt-dlp-aria2-downloader-rpmfusion\.[[:alnum:]]{8}/rpmfusion-release\.rpm$ ]] \
            || fail 'RPM Fusion transaction requires one staged package.'
        stage=${package%/*}
        keyring="${stage}/rpmfusion-rpm-keyring"
        [[ ${phase} != unsigned ]] || signature=unsigned
        expected_trace+=(metadata "${signature}" "${package}")
    fi
    if [[ ${phase} == invalid || ${phase} == identity || ${phase} == install ]]; then
        isolated=(
            --define '_keyring fs'
            --define "_keyringpath ${keyring}"
            --define "_keyring_lockpath ${keyring}/.keyring.lock"
            --define "_rpmlock_path ${keyring}/.rpm.lock"
        )
        expected_trace+=(
            rpmkeys 10 "${isolated[@]}" --import "${stage}/rpmfusion-key.asc"
            rpmkeys 10 "${isolated[@]}" --checksig "${package}"
        )
    fi
    if [[ ${phase} == invalid ]]; then
        expected_trace+=(injected 1)
    elif [[ ${phase} == identity || ${phase} == install ]]; then
        expected_trace+=(identity -qp --qf '%{NAME}:%{EPOCHNUM}:%{VERSION}:%{ARCH}\n' -- "${package}")
    fi
    if [[ ${phase} == install ]]; then
        expected_trace+=(
            rpmkeys 2 --import "${stage}/rpmfusion-key.asc"
            dnf 4 install --assumeyes --setopt=localpkg_gpgcheck=True "${package}"
        )
    fi
    printf '%s\0' "${expected_trace[@]}" >"${events}.expected" || test_error 'Cannot record the RPM Fusion reference.'
    cmp -s -- "${events}.expected" "${events}" || comparison=$?
    ((comparison < 2)) || test_error "Cannot compare the RPM Fusion transaction (${phase})."
    ((comparison == 0)) || fail "Unexpected RPM Fusion transaction (${phase})."
}

# Verify the installed-package query and preserve the child's diagnostic channel.
assert_installed_rpm_fusion_release() {
    (($# == 5)) || test_error 'assert_installed_rpm_fusion_release requires a status, label, library, mock directory and identity.'
    local expected=$1 label=$2 library_copy=$3 mock_bin=$4 identity=$5
    local capture='' actual=0 comparison=0
    capture=$(mktemp -d -- "${TEST_ROOT}/installed-rpm-query.XXXXXXXX") \
        || test_error 'Cannot prepare the installed RPM Fusion query records.'
    printf '%s\0' -qa --qf '%{NAME}:%{EPOCHNUM}:%{VERSION}:%{ARCH}\n' name=rpm name=rpmfusion-free-release >"${capture}/expected" \
        || test_error 'Cannot prepare the installed RPM Fusion query reference.'
    : >"${capture}/query" || test_error 'Cannot prepare the installed RPM Fusion argument record.'
    {
        # shellcheck disable=SC2310 # The wrapper executes one env command whose status is captured here.
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
            MOCK_RPM_FUSION_INSTALLED=1 MOCK_INSTALLED_RPM_FUSION_ID="${identity}" \
            MOCK_INSTALLED_QUERY_LOG="${capture}/query" MOCK_CURL_FAIL=1 || actual=$?
    } >"${capture}/stdout" 2>"${capture}/stderr" || test_error 'Cannot capture the installed RPM Fusion command output.'
    assert_equals "${expected}" "${actual}" "${label}"
    assert_rpm_fusion_trace none
    cmp -s -- "${capture}/expected" "${capture}/query" || comparison=$?
    ((comparison < 2)) || test_error "${label}: cannot compare installed-release queries (command status ${actual})."
    ((comparison == 0)) || fail "${label}: expected one query for the installed RPM Fusion release."
    if ((expected == 65)); then
        # The private stderr capture belongs to the completed test command.
        # A failed read and a successful search with no matching line differ.
        comparison=0
        {
            # shellcheck disable=SC2310 # The helper returns its one grep command's status.
            _file_has_exact_line "${capture}/stderr" \
                "Error: installed RPM Fusion release package is outside the qualified contract: ${identity}" \
                || comparison=$?
        } 2>/dev/null || test_error "${label}: cannot start the installed-release stderr reader."
        case ${comparison} in
            0) ;;
            1) fail "${label}: expected the installed-release refusal reason on stderr." ;;
            *) test_error "${label}: cannot inspect the installed-release stderr (command status ${actual}, reader status ${comparison})." ;;
        esac
    fi
}

write_project_key_listing() {
    local path=$1
    local primary_validity=$2
    local primary_capabilities=$3
    local primary_fingerprint=$4
    local subkey_validity=$5
    local subkey_capabilities=$6
    local subkey_fingerprint=$7
    local extra_signing_subkey=${8:-false}

    {
        printf 'pub:%s:4096:1:0000000000000000:0:0:::::%s:\n' \
            "${primary_validity}" "${primary_capabilities}"
        printf 'fpr:::::::::%s:\n' "${primary_fingerprint}"
        printf 'sub:%s:4096:1:1111111111111111:0:0:::::%s:\n' \
            "${subkey_validity}" "${subkey_capabilities}"
        printf 'fpr:::::::::%s:\n' "${subkey_fingerprint}"
        if [[ ${extra_signing_subkey} == true ]]; then
            printf 'sub:-:4096:1:2222222222222222:0:0:::::s:\n'
            printf 'fpr:::::::::AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA:\n'
        fi
    } >"${path}"
}

run_project_key_validation() {
    local library_copy=$1
    local listing=$2

    local case_option=${3:-+O}

    bash "${case_option}" nocasematch -c '
        if [[ $3 == -O ]]; then
            shopt -q nocasematch || exit 70
        fi
        source "$1"
        listing=$(<"$2")
        validate_rpm_signing_certificate "$listing"
    ' bash "${library_copy}" "${listing}" "${case_option}"
}

# Status 65 has several causes. Drain both streams and keep the child status
# even when its output does not match. Only fixture labels and statuses may
# appear in failure reports. The text contract permits trailing empty lines.
assert_project_key_refusal() {
    (($# == 4)) || test_error 'assert_project_key_refusal requires a label, reason, library, and listing.'
    local label=$1
    local reason=$2
    local library_copy=$3
    local listing=$4
    local -a outcome=()

    # Bash can diagnose a signaled pipeline on its own stderr. Collect the two
    # statuses before allowing controlled diagnostics back onto that stream.
    {
        # shellcheck disable=SC2251,SC2310 # Capture both statuses. The runner's sole bash -c returns the validator's status.
        ! run_project_key_validation "${library_copy}" "${listing}" 2>&1 \
            | LC_ALL=C awk -v expected="Error: ${reason}" \
                'NR == 1 { matched = ($0 == expected); next }
                 length($0) != 0 { matched = 0 }
                 END { if (!matched) exit 3 }'
        outcome=("${PIPESTATUS[@]}")
    } 2>/dev/null
    # Status 3 is a completed comparison with differing output. Other reader
    # failures can affect the producer through its pipe, so report both states.
    if ((outcome[1] != 0 && outcome[1] != 3)); then
        test_error "${label}: observed command status ${outcome[0]}, diagnostic checker status ${outcome[1]}."
    fi
    if ((outcome[0] != 65)); then
        fail "${label}: expected status 65, got ${outcome[0]}, diagnostic checker status ${outcome[1]}."
    fi
    if ((outcome[1] != 0)); then
        fail "${label}: unexpected diagnostic at status 65."
    fi
}

run_application_stage_mutation() {
    local library_copy=$1
    local mock_bin=$2
    local source_rpm=$3
    local source_key=$4
    local application_version=''

    # shellcheck disable=SC2016 # APP_VERSION belongs to the sourced fixture.
    application_version=$(bash -c \
        'source "$1"; printf "%s\n" "${APP_VERSION}"' \
        bash "${library_copy}")

    env \
        PATH="${mock_bin}:/usr/bin:/bin" \
        MOCK_APPLICATION_STAGE=1 \
        MOCK_FEDORA_VERSION=45 MOCK_FAIL_TRANSACTION="${5:-}" \
        MOCK_APPLICATION_VERSION="${application_version}" \
        MOCK_DNF_LOG="${TEST_ROOT}/dnf.log" \
        MOCK_ORIGINAL_RPM="${source_rpm}" \
        MOCK_ORIGINAL_KEY="${source_key}" \
        MOCK_ROOT_COMMAND_LOG="${TEST_ROOT}/root-commands.log" \
        MOCK_ROOT_MKTEMP_LOG="${TEST_ROOT}/root-mktemp.log" \
        MOCK_STAGE_LOG="${TEST_ROOT}/stage.log" \
        bash -s -- "${library_copy}" "${source_rpm}" "${source_key}" <<'EOF_APPLICATION_STAGE'
source "$1"
if [[ -n ${MOCK_FAIL_TRANSACTION} ]]; then
    install_fedora "$2"
    exit 92
fi
trap cleanup EXIT
prepare_application_rpm "$2" "$3" signed false
install_application_rpm "${STAGED_APPLICATION_RPM}" signed
release_application_stage
EOF_APPLICATION_STAGE
}

test_staging_signal_registration() {
    local library_copy=$1
    local mock_bin=$2

    python3 -I -B - "${library_copy}" "${mock_bin}" "${TEST_ROOT}" <<'PY_STAGING_SIGNALS'
from pathlib import Path
import os
import re
import signal
import stat
import subprocess
import sys

library, mock_bin, root = map(Path, sys.argv[1:])
stage_names = r'''
source "$1"
letter=é
[[ ${#letter} == "$2" ]] || exit 80
for slot in application rpmfusion; do
    prefix="/tmp/yt-dlp-aria2-downloader-${slot}."
    root_stage_path_is_safe "${prefix}aB3dE6gH" || exit 81
    status=0
    root_stage_path_is_safe "${prefix}aB3dE6g${letter}" || status=$?
    [[ ${status} == 1 ]] || exit 82
    [[ ${#letter} == "$2" ]] || exit 83
done
'''
for locale_name, length in (('C', '2'), ('C.UTF-8', '1')):
    probe = subprocess.run(['bash', '-c', stage_names, 'bash', str(library), length],
                           env=dict(os.environ, LC_ALL=locale_name), capture_output=True,
                           timeout=10, check=False)
    if probe.returncode or probe.stdout or probe.stderr:
        raise RuntimeError(('staging suffix', locale_name, probe.returncode, probe.stderr))

body = r'''
source "$1"
case_root=$2
slot=$3
phase=$4
requested_signal=$5
if [[ ${phase} == cleanup-error ]]; then
    curl() { printf 'injected bootstrap network failure\n' >&2; return 22; }
fi
if [[ ${phase} == cleanup-error || ${phase} == root-cleanup-error ]]; then
    rm() {
        local LC_ALL=C identity=''
        local -a receipt=()
        mapfile -d '' -t receipt <"${case_root}/paths" || exit 98
        [[ $# == 3 && $1 == -rf && $2 == -- && ${3%/*} == "${case_root}" &&
            ${3##*/} =~ ^tmp\.[[:alnum:]]{10}$ && $3 == "${receipt[0]}" && -d $3 && ! -L $3 ]] || exit 98
        identity=$(LC_ALL=C stat -c '%d:%i' -- "$3") || exit 98
        [[ ${identity} == "${receipt[1]}" ]] || exit 98
        if [[ ${phase} == cleanup-error ]]; then
            printf 'injected bootstrap cleanup failure\n' >&2
            return 42
        fi
        command rm "$@" || exit 98
        printf '%s\0' local rm "$@" 0 >>"${case_root}/events" || exit 98
    }
fi
run_root() {
    if [[ ${phase} == root-cleanup-error ]]; then
        # The signature and DNF mocks only need names. Leave the /tmp stage
        # empty so the observer can recover its exact inode with rmdir.
        case $1 in
            install | mkdir) return 0 ;;
            chmod)
                if (($# == 5)); then return 0; fi
                ;;
            dnf)
                local result=0
                "$@" || result=$?
                printf '%s\0' "$@" "${result}" >>"${case_root}/events" || exit 98
                return "${result}"
                ;;
            rm)
                printf '%s\0' root "$@" 42 >>"${case_root}/events" || exit 98
                printf 'injected root cleanup failure\n' >&2
                return 42
                ;;
        esac
    fi
    if [[ $1 == mktemp && ${phase} == mktemp-error ]]; then
        return 1
    fi
    if [[ $1 == mktemp && ${phase} == unsafe-path ]]; then
        printf '%s\n' "${case_root}/foreign"
        return 0
    fi
    if [[ $1 == chmod && ${phase} == chmod-error ]]; then
        return 1
    fi
    if [[ $1 == chmod && ${phase} == registered ]]; then
        kill -s "${requested_signal}" -- "${BASHPID}"
    fi
    if [[ $1 == rm && ${phase} == repeat ]]; then
        kill -HUP -- "${BASHPID}"
    fi
    "$@"
}
mktemp() {
    local created='' identity=''
    if [[ ${slot} == bootstrap && $* == -d ]]; then
        case ${phase} in
            mktemp-error)
                printf 'injected bootstrap allocator failure\n' >&2
                printf '%s\n' "${case_root}/foreign"
                return 1
                ;;
            empty)
                printf 'injected empty bootstrap allocation\n' >&2
                return 0
                ;;
        esac
    fi
    created=$(command /usr/bin/mktemp "$@") || return $?
    if ! identity=$(LC_ALL=C stat -c '%d:%i' -- "${created}") ||
        ! printf '%s\0%s\0' "${created}" "${identity}" >>"${case_root}/paths"; then
        rmdir -- "${created}" || :
        return 74
    fi
    if [[ (${slot} == bootstrap && $* == -d) ||
        ($* == *"yt-dlp-aria2-downloader-${slot}."*) ]]; then
        if [[ ${phase} == acquisition || ${phase} == repeat ]]; then
            kill -s "${requested_signal}" -- "${stage_test_owner}"
        fi
    fi
    printf '%s\n' "${created}"
}
record_stage_owner() {
    if [[ ${BASH_COMMAND} == 'resolved_stage_path=$(run_root mktemp '* ||
        ${BASH_COMMAND} == 'pending_bootstrap=$(mktemp '* ]]; then
        stage_test_owner=${BASHPID}
    fi
}
set -T
trap record_stage_owner DEBUG
if [[ ${slot} == application ]]; then
    # Exercise the actual transaction traps without package operations.
    parse_fedora_arguments() { :; }
    require_fedora_installer_commands() { :; }
    initialize_fedora_paths() { :; }
    inspect_rpm_signature() { :; }
    resolve_rpm_signing_key() { :; }
    detect_supported_fedora() { :; }
    prepare_application_rpm() {
        create_root_stage application ROOT_APPLICATION_STAGE
        exit 99
    }
    install_fedora fixture.rpm
else
    ensure_rpm_fusion_bootstrap_tools() { :; }
    enable_rpm_fusion 45
fi
exit 99
'''


def inspect_stages(case, slot, phase):
    """Only direct children of the case and the requested /tmp stage are eligible."""
    try:
        raw = (case/'paths').read_bytes()
    except FileNotFoundError:
        raw = b''
    fields = raw.split(b'\0')
    if fields[-1] or len(fields) % 2 != 1:
        raise RuntimeError('truncated staging receipt')
    pending = []
    roles = []
    for path_bytes, identity in zip(fields[0:-1:2], fields[1::2], strict=True):
        path = Path(os.fsdecode(path_bytes))
        if (os.fsencode(path) != path_bytes or not re.fullmatch(rb'[0-9]+:[0-9]+', identity)):
            raise RuntimeError('malformed staging receipt')
        if path.parent == case and re.fullmatch(r'tmp\.[a-zA-Z0-9]{10}', path.name):
            roles.append('bootstrap')
        elif slot != 'bootstrap' and path.parent == Path('/tmp') and re.fullmatch(
                rf'yt-dlp-aria2-downloader-{slot}\.[a-zA-Z0-9]{{8}}', path.name):
            roles.append(slot)
        else:
            raise RuntimeError('foreign staging receipt')
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or f'{info.st_dev}:{info.st_ino}'.encode('ascii') != identity):
            raise RuntimeError('replaced staging directory')
        pending.append((path, info))
    expected = ['bootstrap'] if slot == 'rpmfusion' or (
        slot == 'bootstrap' and phase in ('acquisition', 'cleanup-error')) else []
    if slot != 'bootstrap' and phase not in ('mktemp-error', 'unsafe-path'):
        expected.append(slot)
    if roles != expected:
        raise RuntimeError(('staging acquisitions', roles, expected))
    return dict(zip(roles, fields[0:-1:2], strict=True)), pending


def remove_empty_stage(path, info):
    if not os.path.samestat(info, path.lstat()):
        raise RuntimeError('staging directory changed before recovery')
    path.rmdir()


for slot in ('application', 'rpmfusion', 'bootstrap'):
    phases = ('acquisition', 'mktemp-error', 'empty', 'cleanup-error') if slot == 'bootstrap' else (
        'acquisition', 'registered', 'repeat', 'chmod-error', 'mktemp-error', 'unsafe-path')
    if slot == 'rpmfusion':
        phases += ('root-cleanup-error',)
    for phase in phases:
        names = ('HUP', 'INT', 'TERM') if phase in ('acquisition', 'registered') else ('TERM',)
        if (slot == 'bootstrap' and phase != 'acquisition') or phase == 'root-cleanup-error':
            names = ('none',)
        for name in names:
            case = root / f'stage-{slot}-{phase}-{name}'
            case.mkdir()
            foreign = case/'foreign'
            foreign.mkdir()
            (foreign/'keep').write_text('unowned input\n')
            environment = dict(os.environ, PATH=f'{mock_bin}:/usr/bin:/bin', TMPDIR=str(case),
                               MOCK_DNF_LOG=str(case/'dnf'), MOCK_STAGE_LOG=str(case/'stage'),
                               MOCK_ROOT_COMMAND_LOG=str(case/'root-commands'))
            try:
                result = subprocess.run(['bash', '-c', body, 'bash', str(library), str(case), slot, phase, name],
                                        env=environment, capture_output=True, timeout=10, check=False)
                if phase == 'cleanup-error':
                    expected = 69
                    if result.stderr.splitlines() != [
                        b'injected bootstrap network failure',
                        b'Error: unable to download the RPM Fusion signing certificate.',
                        b'injected bootstrap cleanup failure',
                        b'Error: unable to remove the RPM Fusion verification directory.',
                    ]:
                        raise RuntimeError(('bootstrap double failure not observed', result.stderr))
                elif phase == 'root-cleanup-error':
                    expected = 70
                    if result.stderr.splitlines() != [
                        b'injected root cleanup failure',
                        b'Error: unable to remove root-owned RPM Fusion staging.',
                    ]:
                        raise RuntimeError(('root cleanup failure not observed', result.stderr))
                else:
                    expected = 70 if phase in ('chmod-error', 'mktemp-error', 'unsafe-path', 'empty') else 128 + getattr(signal, 'SIG'+name)
                if result.returncode != expected:
                    raise RuntimeError((slot, phase, name, result.returncode, expected, result.stderr))
                if slot == 'bootstrap' and phase in ('mktemp-error', 'empty'):
                    marker = (b'injected bootstrap allocator failure\n' if phase == 'mktemp-error'
                              else b'injected empty bootstrap allocation\n')
                    if (result.stderr.count(marker) != 1
                            or b'unable to create the RPM Fusion verification directory.' not in result.stderr):
                        raise RuntimeError(('bootstrap failure not observed', result.stderr))
                if (foreign/'keep').read_text() != 'unowned input\n':
                    raise RuntimeError((slot, phase, 'foreign path was changed'))
                stages, pending = inspect_stages(case, slot, phase)
                if phase == 'root-cleanup-error':
                    stage = stages['rpmfusion']
                    events = (
                        b'dnf', b'install', b'--assumeyes', b'--setopt=localpkg_gpgcheck=True',
                        stage + b'/rpmfusion-release.rpm', b'0',
                        b'root', b'rm', b'-rf', b'--', stage, b'42',
                        b'local', b'rm', b'-rf', b'--', stages['bootstrap'], b'0',
                    )
                    if (case/'events').read_bytes() != b'\0'.join(events) + b'\0':
                        raise RuntimeError('expected DNF success, root cleanup failure, then local cleanup')
                if phase in ('cleanup-error', 'root-cleanup-error'):
                    if len(pending) != 1 or os.fsencode(pending[0][0]) != stages[slot]:
                        raise RuntimeError('only the recorded failed removal may leave a directory')
                    remove_empty_stage(*pending[0])
                elif pending:
                    raise RuntimeError((slot, phase, name, 'orphan staging'))
            except BaseException as failure:
                # The outer fixture owns the case. Never recursively remove a
                # path derived from child output, even during timeout recovery.
                try:
                    _, pending = inspect_stages(case, slot, phase)
                    for path, info in pending:
                        if path.parent == Path('/tmp'):
                            remove_empty_stage(path, info)
                except (OSError, RuntimeError) as secondary:
                    failure.add_note(f'Staging recovery failed: {secondary}')
                raise

# Check EXIT status and cleanup ownership without allocating a stage.
cleanup_probe = r'''
source "$1"
root_result=$2
local_result=$3
remove_root_stage() {
    [[ $# == 1 && $1 == synthetic-root ]] || exit 98
    printf 'root\n'
    return "${root_result}"
}
rm() {
    [[ $# == 3 && $1 == -rf && $2 == -- && $3 == synthetic-local ]] || exit 98
    printf 'local\n'
    return "${local_result}"
}
# Model a TERM request at the start of EXIT. Check removals as well as
# status 143. The registered phase exercises the actual signal traps.
case $5 in
    application)
        ROOT_APPLICATION_STAGE=synthetic-root
        trap 'request_shutdown 143; cleanup' EXIT ;;
    fusion)
        root_stage=synthetic-root
        bootstrap_root=synthetic-local
        trap 'request_shutdown 143 fusion; cleanup_rpm_fusion "$root_stage" "$bootstrap_root"' EXIT ;;
    normal) trap 'cleanup_rpm_fusion synthetic-root synthetic-local' EXIT ;;
    *) exit 98 ;;
esac
exit "$4"
'''
both = b'root\nlocal\n'
for owner, initial, privileged, local, expected, removals, diagnostic in (
    ('normal', 0, 0, 42, 70, both, b'Error: unable to remove the RPM Fusion verification directory.\n'),
    ('normal', 73, 42, 0, 73, both, b'Error: unable to remove root-owned RPM Fusion staging.\n'),
    ('application', 73, 0, 0, 143, b'root\n', b''),
    ('fusion', 73, 0, 0, 143, both, b''),
):
    result = subprocess.run(['bash', '-c', cleanup_probe, 'bash', str(library.absolute()),
                             str(privileged), str(local), str(initial), owner],
                            cwd=root, capture_output=True, timeout=10, check=False)
    if (result.returncode, result.stdout, result.stderr) != (expected, removals, diagnostic):
        raise RuntimeError(('staging cleanup', owner, initial, result.returncode, result.stdout, result.stderr))
print('Fedora staging acquisition, registration, repeated signals, chmod and cleanup failures passed.')
PY_STAGING_SIGNALS
}

test_application_stage_retry() {
    local library_copy=$1
    local stage="${TEST_ROOT}/application-stage"
    local failure='Error: unable to remove root-owned application staging.'
    local retry_status='' diagnostic=''

    for retry_status in 0 9; do
        assert_status_split 70 "application staging retry status ${retry_status}" \
            bash -s -- "${library_copy}" "${stage}" "${retry_status}" <<'EOF_STAGE_RETRY'
source "$1"
ROOT_APPLICATION_STAGE=$2
retry_status=$3
attempt=0
remove_root_stage() {
    printf '%s\n' "$1"
    attempt=$((attempt + 1))
    if ((attempt == 1)); then return 7; fi
    return "$retry_status"
}
trap cleanup EXIT
release_application_stage
exit 91
EOF_STAGE_RETRY
        assert_equals "${stage}"$'\n'"${stage}" "${ASSERT_STDOUT}" 'retry the same staging path once'
        diagnostic=${failure}
        if ((retry_status != 0)); then
            diagnostic+=$'\n'"Warning: unable to remove root-owned application staging: ${stage}"
        fi
        assert_equals "${diagnostic}" "${ASSERT_STDERR}" 'report a remaining directory only after a failed retry'
    done
}

test_runtime_version_report() {
    local library_copy=$1
    local root="${TEST_ROOT}/version probes"
    local mode='' expected=0 diagnostic='' reported_version='' expected_calls=''

    mkdir -- "${root}"
    # Redirect only the two installed paths in this copy. The runtime
    # manager returns the names of shell functions in the child below.
    # shellcheck disable=SC2016 # The child supplies the private directory.
    sed -e 's|^readonly PRIVATE_DIR=.*|readonly PRIVATE_DIR="$2"|' \
        -e 's|/usr/bin/yt-dlp-aria2-downloader --version|fixture_application --version|' \
        "${library_copy}" >"${root}/report.sh"
    cat >"${root}/runtime-manager.sh" <<'EOF_VERSION_MANAGER'
#!/usr/bin/env bash
if [[ $# == 1 && $1 == update ]]; then
    printf 'update %s\n' "${YTDLP_ARIA2_YTDLP_CHANNEL:?}" >&3 || exit 92
    if [[ ${FIXTURE_REPORT_MODE:?} == runtime-update ]]; then
        printf 'fixture update error\n' >&2
        exit 23
    fi
    exit 0
fi
[[ $# == 2 && $1 == path ]] || exit 92
printf 'path %s\n' "$2" >&3 || exit 92
case ${FIXTURE_REPORT_MODE:?}:$2 in
    missing-ytdlp-path:yt-dlp | missing-deno-path:deno) exit 1 ;;
esac
case $2 in
    yt-dlp) printf '%s\n' fixture_ytdlp ;;
    deno) printf '%s\n' fixture_deno ;;
    *) exit 92 ;;
esac
case ${FIXTURE_REPORT_MODE}:$2 in
    failed-ytdlp-path:yt-dlp | failed-deno-path:deno)
        printf 'fixture path error\n' >&2
        if [[ $2 == yt-dlp ]]; then exit 23; fi
        exit 73
        ;;
esac
EOF_VERSION_MANAGER
    chmod 0600 -- "${root}/runtime-manager.sh"
    # shellcheck disable=SC2016 # The child receives the fixture directory as $2.
    assert_status_split 65 'the installed runtime manager is not executable' \
        bash -c 'source "$1"; update_managed_runtimes ytdlp_version deno_version' \
        bash "${root}/report.sh" "${root}"
    assert_equals '' "${ASSERT_STDOUT}" 'no runtime update when the manager cannot run'
    assert_equals "Error: runtime manager is missing or not executable: ${root}/runtime-manager.sh" \
        "${ASSERT_STDERR}" 'non-executable runtime manager diagnostic'
    chmod 0700 -- "${root}/runtime-manager.sh"
    for mode in success nightly runtime-update missing-ytdlp-path missing-deno-path failed-ytdlp-path failed-deno-path \
        failed-ytdlp failed-deno empty-ytdlp empty-deno \
        empty-application empty-ffmpeg empty-aria2 \
        failed-application failed-ffmpeg failed-aria2; do
        diagnostic=''
        case ${mode} in
            success | nightly) expected=0 ;;
            runtime-update)
                expected=23
                diagnostic=$'fixture update error\n'
                diagnostic+='Error: unable to prepare the managed yt-dlp and Deno runtimes after package installation.'
                ;;
            missing-ytdlp-path | failed-ytdlp-path)
                expected=1
                diagnostic='Error: unable to locate the managed yt-dlp runtime.'
                if [[ ${mode} == failed-ytdlp-path ]]; then
                    expected=23
                    diagnostic=$'fixture path error\n'"${diagnostic}"
                fi
                ;;
            missing-deno-path | failed-deno-path)
                expected=1
                diagnostic='Error: unable to locate the managed Deno runtime.'
                if [[ ${mode} == failed-deno-path ]]; then
                    expected=73
                    diagnostic=$'fixture path error\n'"${diagnostic}"
                fi
                ;;
            empty-ytdlp | failed-ytdlp)
                expected=65
                [[ ${mode} != failed-ytdlp ]] || expected=23
                diagnostic='Error: unable to read the managed yt-dlp version.'
                ;;
            empty-deno | failed-deno)
                expected=65
                [[ ${mode} != failed-deno ]] || expected=23
                diagnostic='Error: unable to read the managed Deno version.'
                ;;
            empty-application | failed-application)
                expected=65
                diagnostic='Error: unable to read the installed application version.'
                ;;
            empty-ffmpeg | failed-ffmpeg)
                expected=65
                diagnostic='Error: unable to read the installed FFmpeg version.'
                ;;
            empty-aria2 | failed-aria2)
                expected=65
                diagnostic='Error: unable to read the installed aria2 version.'
                ;;
            *) test_error "Unknown version probe case: ${mode}" ;;
        esac
        printf 'not started\n' >"${root}/calls"
        assert_status_split "${expected}" "runtime version report ${mode}" \
            bash -s -- "${root}/report.sh" "${root}" "${mode}" <<'EOF_VERSION_REPORT'
source "$1"
[[ ${PRIVATE_DIR} == "$2" ]] || exit 91
mode=$3
export FIXTURE_REPORT_MODE="${mode}"
export YTDLP_ARIA2_YTDLP_CHANNEL=stable
[[ ${mode} != nightly ]] || YTDLP_ARIA2_YTDLP_CHANNEL=nightly
exec 3>"$2/calls"
fixture_application() {
    printf 'application\n' >&3
    [[ $mode == empty-application ]] && return 0
    printf 'fixture application\n'
    [[ ${mode} != failed-application ]] || return 23
}
ffmpeg() {
    printf 'ffmpeg\n' >&3
    if [[ $mode == empty-ffmpeg ]]; then
        printf '\nother details\n'
        return 0
    fi
    printf 'fixture ffmpeg\n'
    [[ ${mode} != failed-ffmpeg ]] || return 23
}
aria2c() {
    printf 'aria2\n' >&3
    [[ $mode == empty-aria2 ]] && return 0
    printf 'fixture aria2\n'
    [[ ${mode} != failed-aria2 ]] || return 23
}
fixture_ytdlp() {
    printf 'yt-dlp\n' >&3
    [[ ${LC_ALL:-} == C && ${YTDLP_NO_PLUGINS:-} == 1 && $# == 4 && $1 == --ignore-config &&
        $2 == --no-plugin-dirs && $3 == --no-update && $4 == --version ]] || return 93
    [[ ${mode} == empty-ytdlp ]] && return 0
    if [[ ${YTDLP_ARIA2_YTDLP_CHANNEL} == nightly ]]; then
        printf '2026.01.01.215500\n'
    else
        printf '2026.01.01\n'
    fi
    [[ ${mode} != failed-ytdlp ]] || return 23
}
fixture_deno() {
    printf 'deno\n' >&3
    [[ ${LC_ALL:-} == C && $# == 1 && $1 == --version ]] || return 94
    if [[ ${mode} == empty-deno ]]; then
        printf '\nengine details\n'
        return 0
    fi
    printf 'deno 2.0.0\nengine details\n'
    [[ ${mode} != failed-deno ]] || return 23
}
update_managed_runtimes ytdlp_version deno_version
report_fedora_installation 'RPM Fusion' "${ytdlp_version}" "${deno_version}"
EOF_VERSION_REPORT
        expected_calls='update stable'
        [[ ${mode} != nightly ]] || expected_calls='update nightly'
        case ${mode} in
            runtime-update) : ;;
            *-ytdlp-path) expected_calls+=$'\npath yt-dlp' ;;
            *-deno-path) expected_calls+=$'\npath yt-dlp\npath deno' ;;
            *)
                expected_calls+=$'\npath yt-dlp\npath deno\nyt-dlp'
                [[ ${mode} == *-ytdlp ]] || expected_calls+=$'\ndeno'
                ;;
        esac
        case ${mode} in
            success | nightly | *-aria2) expected_calls+=$'\napplication\nffmpeg\naria2' ;;
            *-ffmpeg) expected_calls+=$'\napplication\nffmpeg' ;;
            *-application) expected_calls+=$'\napplication' ;;
            runtime-update | *-path | *-ytdlp | *-deno) : ;;
            *) test_error "Unknown probe sequence: ${mode}" ;;
        esac
        assert_equals "${expected_calls}" "$(<"${root}/calls")" "runtime update, path and probe order (${mode})"
        if [[ ${mode} == success || ${mode} == nightly ]]; then
            reported_version=2026.01.01
            [[ ${mode} != nightly ]] || reported_version+=.215500
            assert_equals 'Installing/updating verified yt-dlp and Deno runtimes for the current user...' \
                "${ASSERT_STDOUT%%$'\n'*}" 'channel-neutral runtime announcement'
            assert_text_contains "${ASSERT_STDOUT}" $'\n'"${reported_version}"$'\ndeno 2.0.0\n' 'initial runtime versions'
            assert_text_contains "${ASSERT_STDOUT}" "yt-dlp      : ${reported_version}"$'\nDeno        : deno 2.0.0' 'reported versions'
            assert_text_contains "${ASSERT_STDOUT}" $'FFmpeg      : fixture ffmpeg\nFFmpeg package vendor: RPM Fusion\n' \
                'distinguish the invoked FFmpeg from the installed package vendor'
            assert_text_not_contains "${ASSERT_STDOUT}" 'engine details' 'Deno version first line only'
        elif [[ ${mode} == runtime-update || ${mode} == *-path ]]; then
            assert_equals 'Installing/updating verified yt-dlp and Deno runtimes for the current user...' \
                "${ASSERT_STDOUT}" "no version or success after a manager failure (${mode})"
        elif [[ ${mode} == *-application || ${mode} == *-ffmpeg || ${mode} == *-aria2 ]]; then
            assert_text_contains "${ASSERT_STDOUT}" 'deno 2.0.0' 'both managed probes completed before the report'
            assert_text_not_contains "${ASSERT_STDOUT}" 'Installation completed successfully.' 'no incomplete version report'
        else
            assert_text_not_contains "${ASSERT_STDOUT}" 'Installation completed successfully.' 'no premature success'
            assert_text_not_contains "${ASSERT_STDOUT}" 'deno 2.0.0' 'no failed or unprobed Deno version'
            if [[ ${mode} == *-ytdlp ]]; then
                assert_text_not_contains "${ASSERT_STDOUT}" '2026.01.01' 'no failed yt-dlp version'
            fi
        fi
        assert_equals "${diagnostic}" "${ASSERT_STDERR}" "runtime probe diagnostic ${mode}"
    done
}

test_required_package_queries() {
    local library_copy=$1
    local trace="${TEST_ROOT}/required-queries"
    local variant='' mode='' expected=0 diagnostic='' queries=''

    for variant in yt-dlp-aria2-downloader-gui ffmpeg vendor other-vendor missing-command \
        yt-dlp-aria2-downloader-gui:stderr ffmpeg:stderr; do
        mode=${variant%:stderr}
        case ${mode} in
            yt-dlp-aria2-downloader-gui)
                expected=1
                queries=${mode}
                diagnostic="Error: unable to confirm installed package ${mode}."
                ;;
            ffmpeg)
                expected=2
                queries=$'yt-dlp-aria2-downloader-gui\nffmpeg'
                diagnostic='Error: unable to confirm installed package ffmpeg.'
                ;;
            vendor)
                expected=23
                queries=$'yt-dlp-aria2-downloader-gui\nffmpeg\nffmpeg-free\nvendor'
                diagnostic=$'fixture rpm failure\nError: unable to query the installed ffmpeg vendor.'
                ;;
            other-vendor | missing-command)
                expected=65
                queries=$'yt-dlp-aria2-downloader-gui\nffmpeg\nffmpeg-free\nvendor'
                if [[ ${mode} == other-vendor ]]; then
                    diagnostic='Error: ffmpeg is not provided by RPM Fusion: vendor=Other'
                else
                    diagnostic='Error: cannot find required command after installation: ffmpeg'
                fi
                ;;
            *) test_error "Unknown required package query: ${mode}" ;;
        esac
        if [[ ${variant} == *:stderr ]]; then
            diagnostic=$'fixture rpm failure\n'"${diagnostic}"
        fi
        assert_status_split "${expected}" "failed post-install query ${variant}" \
            bash -s -- "${library_copy}" "${trace}" "${variant}" <<'EOF_REQUIRED_QUERIES'
source "$1"
exec 3>"$2"
failed_query=${3%:stderr}
variant=$3
rpm() {
    if [[ $# == 2 && $1 == -q ]]; then
        printf '%s\n' "$2" >&3
        if [[ $2 == "$failed_query" ]]; then
            if [[ $variant == *:stderr ]]; then printf 'fixture rpm failure\n' >&2; fi
            [[ $2 == ffmpeg ]] && return 2
            printf 'fixture package missing\n'
            return 1
        fi
        return 0
    fi
    if [[ $# == 5 && $1 == -qa && $5 == name=ffmpeg-free ]]; then
        printf 'ffmpeg-free\n' >&3
        printf 'rpm:0:6.1.0:x86_64\n'
        return 0
    fi
    [[ $# == 4 && $1 == -q && $2 == --qf && $3 == '%{VENDOR}\n' && $4 == ffmpeg ]] || return 92
    printf 'vendor\n' >&3
    if [[ $variant == other-vendor ]]; then
        printf 'Other\n'
        return 0
    fi
    printf 'RPM Fusion\n'
    [[ $variant != missing-command ]] || return 0
    printf 'fixture rpm failure\n' >&2
    return 23
}
if [[ $variant == missing-command ]]; then
    unset -f ffmpeg
    PATH=$2.empty
fi
validate_installed_system vendor
exit 93
EOF_REQUIRED_QUERIES
        assert_equals "${queries}" "$(<"${trace}")" "stop at failed query ${variant}"
        assert_equals '' "${ASSERT_STDOUT}" "no success after failed query ${variant}"
        assert_equals "${diagnostic}" "${ASSERT_STDERR}" "post-install query diagnostic ${variant}"
    done
}

test_installed_package_queries() {
    local library_copy=$1 mock_bin=$2 mode
    local expected=0 reason=''
    for mode in error empty truncated missing-witness duplicate repeated; do
        expected=65
        reason='incomplete installed package query for rpmfusion-free-release.'
        if [[ ${mode} == error ]]; then
            expected=69
            reason='unable to query installed package rpmfusion-free-release.'
        fi
        assert_status_split "${expected}" "installed query refuses ${mode}" \
            run_enable_rpm_fusion "${library_copy}" "${mock_bin}" "MOCK_INSTALLED_RESULT=${mode}"
        assert_equals "Error: ${reason}" "${ASSERT_STDERR}" "installed query diagnostic (${mode})"
        assert_rpm_fusion_trace none
    done

    # Test the pre-transaction decision and the independent post-install query.
    # Refuse any attempt to run DNF after a failed query.
    local trace="${TEST_ROOT}/free-query"
    local phase='' comparison=0
    for phase in install_media_dependencies validate_installed_system; do
        : >"${trace}"
        # shellcheck disable=SC2016 # The child receives the selected phase as $2.
        assert_status_split 69 "failed ffmpeg-free query in ${phase}" \
            env PATH="${mock_bin}:/usr/bin:/bin" MOCK_INSTALLED_RESULT=error MOCK_FUSION_EVENTS="${trace}" \
            bash -c 'source "$1"; run_root() { exit 91; }; if [[ $2 == validate_installed_system ]]; then "$2" vendor; else "$2"; fi' \
            bash "${library_copy}" "${phase}"
        assert_equals 'Error: unable to query installed package ffmpeg-free.' "${ASSERT_STDERR}" \
            "ffmpeg-free query diagnostic (${phase})"
        printf '%s\0' query -qa --qf '%{NAME}:%{EPOCHNUM}:%{VERSION}:%{ARCH}\n' name=rpm name=ffmpeg-free \
            >"${trace}.expected"
        comparison=0
        cmp -s -- "${trace}.expected" "${trace}" || comparison=$?
        ((comparison < 2)) || test_error "Cannot read the ffmpeg-free query (${phase})."
        ((comparison == 0)) || fail "expected one exact ffmpeg-free query (${phase})"
    done
    # shellcheck disable=SC2016 # Check the would-be DNF arguments without invoking DNF.
    assert_status_split 0 'installed ffmpeg-free requires replacement' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_FREE_INSTALLED=1 \
        bash -c 'source "$1"
            run_root() {
                [[ $# == 6 && $1 == dnf && $2 == swap && $3 == --assumeyes &&
                    $4 == --allowerasing && $5 == ffmpeg-free && $6 == ffmpeg ]] || exit 92
                printf "%s\n" swap-requested
            }
            install_media_dependencies' bash "${library_copy}"
    assert_equals $'Replacing Fedora ffmpeg-free with RPM Fusion ffmpeg...\nswap-requested' "${ASSERT_STDOUT}" \
        'installed ffmpeg-free swap action'
    # shellcheck disable=SC2016 # The child checks the complete argument list without running DNF.
    assert_status_split 0 'absent ffmpeg-free requires all media dependencies' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_FREE_INSTALLED=0 \
        bash -c 'source "$1"
            run_root() {
                [[ $# == 11 && $1 == dnf && $2 == install && $3 == --assumeyes &&
                    $4 == --allowerasing && $5 == ffmpeg && $6 == aria2 && $7 == python3 &&
                    $8 == zenity && $9 == curl && ${10} == gnupg2 && ${11} == unzip ]] || exit 92
                printf "%s\n" install-requested
            }
            install_media_dependencies' bash "${library_copy}"
    assert_equals $'Installing RPM Fusion ffmpeg and required system dependencies...\ninstall-requested' \
        "${ASSERT_STDOUT}" 'absent ffmpeg-free install action'
    assert_equals '' "${ASSERT_STDERR}" 'no warning on the dependency install path'
    # shellcheck disable=SC2016 # Bind the result variable only in the fixture.
    assert_status_split 65 'remaining ffmpeg-free prevents success' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_FREE_INSTALLED=1 \
        bash -c 'source "$1"; validate_installed_system vendor' bash "${library_copy}"
    assert_equals 'Error: ffmpeg-free is still installed.' "${ASSERT_STDERR}" \
        'post-transaction ffmpeg-free diagnostic'
}

test_fedora_arguments() {
    local library_copy=$1
    local path=''
    local -a arguments=(--allow-unsigned-dev)

    while ((${#arguments[@]} <= 2)); do
        # shellcheck disable=SC2016 # Parse in the child without starting the installer.
        assert_status_split 2 'development option requires an RPM argument' \
            bash -c 'source "$1"; shift; parse_fedora_arguments allow path "$@"' \
            bash "${library_copy}" "${arguments[@]}"
        assert_text_contains "${ASSERT_STDERR}" 'Usage:' 'missing development RPM usage'
        assert_equals '' "${ASSERT_STDOUT}" 'missing development RPM produces no result'
        arguments+=(--allow-unsigned-dev)
    done
    for path in -name.rpm ./-name.rpm ./--allow-unsigned-dev; do
        assert_status_split 0 'a leading dash in a package path is preserved' \
            bash -s -- "${library_copy}" "${path}" <<'EOF_FEDORA_ARGUMENTS'
source "$1"
parse_fedora_arguments allow path "$2"
[[ $allow == false && $path == "$2" ]] || exit 91
parse_fedora_arguments allow path --allow-unsigned-dev "$2"
[[ $allow == true && $path == "$2" ]] || exit 92
EOF_FEDORA_ARGUMENTS
        assert_equals '' "${ASSERT_STDERR}" 'valid package path has no diagnostic'
    done
}

test_missing_sudo() {
    local library_copy=$1
    local tools="${TEST_ROOT}/no-sudo"
    local present="${TEST_ROOT}/present.rpm"
    local name='' path=''

    # Only command availability is under test. No executable can stage a package.
    mkdir -- "${tools}"
    assert_status_split 69 'platform refusal precedes the command check' \
        bash -s -- "${library_copy}" "${tools}" <<'EOF_PLATFORM_FIRST'
source "$1"
export PATH="$2"
detect_supported_fedora() { exit 69; }
initialize_fedora_paths() { exit 91; }
install_fedora absent.rpm
EOF_PLATFORM_FIRST
    assert_equals '' "${ASSERT_STDERR}" 'no missing tool diagnostic before platform check'
    assert_equals '' "${ASSERT_STDOUT}" 'no preparation before platform check'

    for name in awk chmod dnf install mkdir mktemp rm rpm rpmkeys; do
        ln -s -- /usr/bin/false "${tools}/${name}"
    done
    assert_status_split 127 'realpath is checked before sudo' \
        bash -s -- "${library_copy}" "${tools}" <<'EOF_REALPATH_FIRST'
source "$1"
export PATH="$2"
require_fedora_installer_commands
EOF_REALPATH_FIRST
    assert_equals 'Error: required installer command is absent: realpath' \
        "${ASSERT_STDERR}" 'report the first missing command'
    assert_equals '' "${ASSERT_STDOUT}" 'missing realpath prevents preparation'
    ln -s -- /usr/bin/false "${tools}/realpath"
    : >"${present}"
    for path in "${present}" "${TEST_ROOT}/missing.rpm"; do
        assert_status_split 127 'missing sudo precedes RPM path resolution' \
            bash -s -- "${library_copy}" "${tools}" "${path}" <<'EOF_MISSING_SUDO'
source "$1"
export PATH="$2"
detect_supported_fedora() { printf -v "$1" '%s' 45; }
initialize_fedora_paths() { exit 91; }
install_fedora "$3"
EOF_MISSING_SUDO
        assert_equals 'Error: required installer command is absent: sudo' \
            "${ASSERT_STDERR}" 'missing sudo diagnostic'
        assert_equals '' "${ASSERT_STDOUT}" 'missing sudo prevents preparation'
    done
}

test_installer_account() {
    local mock_bin=$1
    local expected=69 diagnostic='Error: installation requires Fedora 45 x86_64.'
    local variant=''
    local -a arguments=()

    if ((UID == 0 || EUID == 0)); then
        expected=77
        diagnostic='Error: Run install-fedora.sh as a regular user without sudo. The installer invokes sudo for system operations.'
    fi
    for variant in release development; do
        arguments=()
        if [[ ${variant} == development ]]; then
            arguments+=(--allow-unsigned-dev)
        fi
        arguments+=("${TEST_ROOT}/absent.rpm")
        : >"${TEST_ROOT}/entry-sudo.log"
        assert_status_split "${expected}" "${variant} installer checks identity before platform" \
            env PATH="${mock_bin}:/usr/bin:/bin" MOCK_KERNEL_ARCH=other MOCK_FEDORA_VERSION=45 \
            MOCK_ROOT_COMMAND_LOG="${TEST_ROOT}/entry-sudo.log" HOME="${TEST_ROOT}" \
            bash "${PROJECT_DIR}/src/install-fedora.sh" "${arguments[@]}"
        assert_equals "${diagnostic}" "${ASSERT_STDERR}" "${variant} installer refusal"
        assert_equals '' "${ASSERT_STDOUT}" "${variant} must not start installation"
        [[ -f ${TEST_ROOT}/entry-sudo.log && ! -s ${TEST_ROOT}/entry-sudo.log ]] \
            || fail "${variant} attempted a privileged operation during admission."
    done
}

main() {
    local library_copy=''
    local mock_bin=''
    local project_key_listing=''
    local source_rpm=''
    local source_key=''
    local staged_rpm_path=''
    local staged_key_path=''
    local staged_rpmfusion_path=''
    local quoted_rpm='' quoted_key='' imported_key=''
    local rpmfusion_originals='' source_role='' comparison=0
    local path_case=''

    for command_name in bash chmod cmp ln mktemp python3 rm rmdir sed stat; do
        require_test_command "${command_name}"
    done

    TEST_ROOT=$(mktemp -d)
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    library_copy="${TEST_ROOT}/install-fedora-library.sh"
    mock_bin="${TEST_ROOT}/bin"
    : >"${TEST_ROOT}/dnf.log"
    prepare_fixture "${library_copy}" "${mock_bin}"
    test_application_stage_retry "${library_copy}"
    test_runtime_version_report "${library_copy}"
    test_fedora_arguments "${library_copy}"
    test_missing_sudo "${library_copy}"
    test_required_package_queries "${library_copy}"
    test_installed_package_queries "${library_copy}" "${mock_bin}"
    # A terminal LF in a symlink target must not select its RPM sibling.
    path_case=${TEST_ROOT}/$'path\n'
    mkdir -- "${path_case}"
    printf 'ordinary\n' >"${path_case}/candidate.rpm"
    printf 'other\n' >"${path_case}/candidate.rpm"$'\n'
    ln -s -- $'candidate.rpm\n' "${path_case}/alias.rpm"
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 64 'a non-RPM symlink target keeps its terminal newline' \
        bash -c 'source "$1"; initialize_fedora_paths "$2" resolved; if [[ ${resolved} -ef $3 ]]; then exit 91; fi; exit 92' \
        bash "${library_copy}" "${path_case}/alias.rpm" "${path_case}/candidate.rpm"
    [[ ${ASSERT_OUTPUT} == 'Error: not an RPM file: '* ]] \
        || fail 'The resolved RPM name must fail the suffix check.'
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 0 'a valid RPM below a directory ending in LF stays usable' \
        bash -c 'source "$1"; initialize_fedora_paths "$2" resolved; [[ ${resolved} -ef $2 ]] && printf resolved' \
        bash "${library_copy}" "${path_case}/candidate.rpm"
    assert_equals resolved "${ASSERT_OUTPUT}" 'valid resolved RPM identity'
    mkdir -- "${path_case}/directory.rpm"
    ln -s -- directory.rpm "${path_case}/directory-link.rpm"
    ln -s -- candidate.rpm "${path_case}/package-link.rpm"
    # shellcheck disable=SC2016 # Resolve the fixture path in the child.
    assert_status_split 64 'an RPM suffix on a directory does not make it a package' \
        bash -c 'source "$1"; initialize_fedora_paths "$2" resolved' \
        bash "${library_copy}" "${path_case}/directory-link.rpm"
    assert_equals '' "${ASSERT_STDOUT}" 'no result for an RPM directory'
    assert_text_contains "${ASSERT_STDERR}" 'Error: not an RPM file: ' 'RPM file type diagnostic'
    assert_text_contains "${ASSERT_STDERR}" '/directory.rpm' 'name the resolved directory'
    # shellcheck disable=SC2016 # Compare the resolved target in the child.
    assert_status_split 0 'a link to a regular RPM file remains valid' \
        bash -c 'source "$1"; initialize_fedora_paths "$2" resolved; [[ ${resolved} -ef $3 ]]' \
        bash "${library_copy}" "${path_case}/package-link.rpm" "${path_case}/candidate.rpm"
    assert_equals '' "${ASSERT_STDERR}" 'no diagnostic for a regular RPM target'
    test_staging_signal_registration "${library_copy}" "${mock_bin}"

    assert_status 0 'authenticated RPM Fusion bootstrap' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}"
    assert_rpm_fusion_trace install
    : >"${TEST_ROOT}/stage.log"
    rpmfusion_originals=$(mktemp -d -- "${TEST_ROOT}/rpmfusion-originals.XXXXXXXX") \
        || test_error 'Cannot create private RPM Fusion comparison records.'
    for source_role in key rpm; do
        : >"${rpmfusion_originals}/${source_role}" \
            || test_error 'Cannot prepare a private RPM Fusion comparison record.'
        printf '%s\n' "attacker-rpmfusion-${source_role}" >"${rpmfusion_originals}/${source_role}.expected" \
            || test_error 'Cannot prepare a private RPM Fusion comparison reference.'
    done
    printf '0\n' >"${rpmfusion_originals}/matched" \
        || test_error 'Cannot prepare a private RPM Fusion comparison reference.'
    assert_status 0 'RPM Fusion root staging survives source replacement' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
        MOCK_RPMFUSION_STAGE_MUTATION=1 MOCK_RPMFUSION_ORIGINALS="${rpmfusion_originals}"
    assert_rpm_fusion_trace install
    for source_role in key rpm; do
        [[ ! -e ${rpmfusion_originals}/${source_role}.error ]] \
            || test_error "RPM Fusion ${source_role} original comparison failed."
        comparison=0
        cmp -s -- "${rpmfusion_originals}/${source_role}" "${rpmfusion_originals}/matched" || comparison=$?
        ((comparison < 2)) || test_error "RPM Fusion ${source_role} replacement evidence is unreadable."
        ((comparison == 0)) || fail "RPM Fusion ${source_role} original replacement was not observed exactly once."
    done
    assert_file_contains "${TEST_ROOT}/stage.log" \
        'rpmfusion-system-import-content=fixture-key' \
        'RPM Fusion system import consumes the staged verified certificate'
    assert_file_contains "${TEST_ROOT}/stage.log" \
        'rpmfusion-gpg-content=fixture-key' \
        'RPM Fusion fingerprint inspection consumes the staged certificate'
    assert_file_contains "${TEST_ROOT}/stage.log" \
        'rpmfusion-isolated-check-content=fixture-rpm' \
        'RPM Fusion isolated verification consumes the staged package'
    assert_file_contains "${TEST_ROOT}/stage.log" \
        'rpmfusion-dnf-content=fixture-rpm' \
        'RPM Fusion DNF consumes the staged verified package'
    staged_rpmfusion_path=$(sed -n 's/^rpmfusion-dnf-path=//p' \
        "${TEST_ROOT}/stage.log")
    [[ ${staged_rpmfusion_path} == /tmp/yt-dlp-aria2-downloader-rpmfusion.*/rpmfusion-release.rpm ]] \
        || fail 'RPM Fusion DNF did not use root staging.'
    imported_key=$(sed -n 's/^rpmfusion-system-import-path=//p' "${TEST_ROOT}/stage.log") \
        || test_error 'Cannot inspect the RPM Fusion system import.'
    [[ ${imported_key} == "${staged_rpmfusion_path%/*}/rpmfusion-key.asc" ]] \
        || fail 'RPM Fusion system import did not use the staged certificate.'
    [[ ! -e ${staged_rpmfusion_path%/*} ]] \
        || fail 'root-owned RPM Fusion staging survived successful installation.'
    assert_installed_rpm_fusion_release 0 'qualified installed RPM Fusion release is accepted' \
        "${library_copy}" "${mock_bin}" rpmfusion-free-release:0:45:noarch
    local wrong_id=''
    for wrong_id in rpmfusion-nonfree-release:0:45:noarch rpmfusion-free-release:1:45:noarch \
        rpmfusion-free-release:0:46:noarch rpmfusion-free-release:0:45:x86_64; do
        assert_installed_rpm_fusion_release 65 "wrong installed identity (${wrong_id})" \
            "${library_copy}" "${mock_bin}" "${wrong_id}"
        assert_status_split 65 "wrong downloaded identity (${wrong_id})" \
            run_enable_rpm_fusion "${library_copy}" "${mock_bin}" MOCK_RPM_FUSION_ID="${wrong_id}"
        assert_equals "Error: unexpected RPM Fusion bootstrap package: ${wrong_id}" \
            "${ASSERT_STDERR}" 'RPM Fusion identity refusal reason'
        assert_rpm_fusion_trace identity
    done

    assert_status_split 65 'wrong RPM Fusion fingerprint is rejected' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
        MOCK_GPG_FINGERPRINT=0000000000000000000000000000000000000000
    assert_equals \
        'Error: unexpected RPM Fusion bootstrap certificate: count=1 fingerprint=0000000000000000000000000000000000000000 validity=-' \
        "${ASSERT_STDERR}" 'RPM Fusion fingerprint refusal reason'
    assert_rpm_fusion_trace none
    assert_status_split 65 'revoked RPM Fusion certificate is rejected' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
        MOCK_GPG_VALIDITY=r
    assert_equals \
        'Error: unexpected RPM Fusion bootstrap certificate: count=1 fingerprint=E9A491A3DE247814E7E067EAE06F8ECDD651FF2E validity=r' \
        "${ASSERT_STDERR}" 'RPM Fusion revocation refusal reason'
    assert_rpm_fusion_trace none
    assert_status_split 65 'RPM Fusion bootstrap refuses missing OpenPGP metadata' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
        MOCK_FUSION_SIGNATURE=unsigned
    assert_equals 'Error: RPM Fusion bootstrap package has no OpenPGP signature.' "${ASSERT_STDERR}" \
        'unsigned RPM Fusion refusal reason'
    assert_rpm_fusion_trace unsigned

    assert_status_split 65 'RPM Fusion bootstrap rejects a failing isolated signature check' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
        MOCK_RPMKEYS_CHECK_FAIL=1
    assert_equals 'Error: RPM OpenPGP signature verification failed against the isolated pinned certificate.' \
        "${ASSERT_STDERR}" \
        'invalid RPM Fusion signature refusal reason'
    assert_rpm_fusion_trace invalid
    assert_status_split 69 'RPM Fusion network failure is bounded' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
        MOCK_CURL_FAIL=1
    assert_equals \
        'Error: unable to download the RPM Fusion signing certificate.' \
        "${ASSERT_STDERR}" 'RPM Fusion download refusal reason'
    assert_rpm_fusion_trace curl
    assert_status_split 65 'unreadable RPM Fusion certificate is rejected' \
        run_enable_rpm_fusion "${library_copy}" "${mock_bin}" \
        MOCK_GPG_FAIL=1
    assert_equals \
        'Error: unable to inspect the RPM signing public certificate.' \
        "${ASSERT_STDERR}" 'RPM Fusion certificate inspection refusal reason'
    assert_rpm_fusion_trace gpg
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 0 'the Fedora 45 bootstrap is admitted' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_FEDORA_VERSION=45 \
        bash -c 'source "$1"; detect_supported_fedora version; [[ ${version} == 45 ]]' \
        bash "${library_copy}"
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 69 'Fedora 44 is outside the installation contract' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_FEDORA_VERSION=44 \
        bash -c 'source "$1"; detect_supported_fedora version' bash "${library_copy}"
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 69 'Fedora 45 with a non-x86_64 RPM architecture is refused' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_FEDORA_VERSION=45 MOCK_RPM_ARCH=other \
        bash -c 'source "$1"; detect_supported_fedora version' bash "${library_copy}"
    # Exercise platform admission independently of the public UID check, even
    # in the root container. A missing RPM makes doing any package work fatal.
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 69 'transaction refuses a non-x86_64 kernel before opening the package' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_FEDORA_VERSION=45 MOCK_KERNEL_ARCH=other \
        bash -c 'source "$1"; install_fedora "$2"' bash "${library_copy}" "${TEST_ROOT}/absent.rpm"
    test_installer_account "${mock_bin}"
    assert_status 69 'media provisioning rejects a different kernel architecture before download' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_KERNEL_ARCH=other \
        bash "${PROJECT_DIR}/scripts/ci-fedora-media.sh"
    assert_status 69 'media provisioning rejects an incompatible RPM architecture before download' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_RPM_ARCH=other \
        bash "${PROJECT_DIR}/scripts/ci-fedora-media.sh"
    mkdir -m 700 -- "${TEST_ROOT}/wrong-architecture"
    printf '%s\n' verified-rpm >"${TEST_ROOT}/wrong-architecture/application.rpm"
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 65 'the staged application RPM must actually identify as x86_64' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_PACKAGE_ARCH=noarch \
        bash -c 'source "$1"; run_root() { "$@"; }; export MOCK_APPLICATION_VERSION=$APP_VERSION; validate_rpm_identity "$2"' \
        bash "${library_copy}" "${TEST_ROOT}/wrong-architecture/application.rpm"
    [[ ${ASSERT_OUTPUT} == 'Error: unexpected Fedora 45 x86_64 application RPM identity.' ]] \
        || fail 'Wrong architecture did not reach the application RPM identity check.'
    # shellcheck disable=SC2016 # Positional parameters belong to bash -c.
    assert_status 69 'a preinstalled repository cannot admit an unqualified Fedora release' \
        env PATH="${mock_bin}:/usr/bin:/bin" MOCK_RPM_FUSION_INSTALLED=1 \
        bash -c 'source "$1"; enable_rpm_fusion 44' bash "${library_copy}"

    project_key_listing="${TEST_ROOT}/project-key.colons"
    write_project_key_listing "${project_key_listing}" - c \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        - s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_status 0 'project RPM certificate policy accepts the pinned key' \
        run_project_key_validation "${library_copy}" "${project_key_listing}"

    # Uppercase S describes the usable signing subkey, not a signing primary.
    write_project_key_listing "${project_key_listing}" - cSC \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        - s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_status 0 'aggregate signing capability under inherited nocasematch' \
        run_project_key_validation "${library_copy}" "${project_key_listing}" -O

    write_project_key_listing "${project_key_listing}" - c \
        0000000000000000000000000000000000000000 \
        - s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_project_key_refusal 'project RPM certificate rejects a wrong primary' \
        'unexpected RPM signing primary fingerprint: 0000000000000000000000000000000000000000' \
        "${library_copy}" "${project_key_listing}"
    write_project_key_listing "${project_key_listing}" e c \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        - s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_project_key_refusal 'project RPM certificate rejects an expired primary' \
        'the pinned RPM signing primary certificate is revoked or expired.' \
        "${library_copy}" "${project_key_listing}"
    write_project_key_listing "${project_key_listing}" r c \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        - s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_project_key_refusal 'project RPM certificate rejects a revoked primary' \
        'the pinned RPM signing primary certificate is revoked or expired.' \
        "${library_copy}" "${project_key_listing}"
    write_project_key_listing "${project_key_listing}" - cs \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        - s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_project_key_refusal 'project RPM certificate rejects primary signing' \
        'the pinned RPM primary certificate must remain certification-only.' \
        "${library_copy}" "${project_key_listing}"
    write_project_key_listing "${project_key_listing}" - c \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        e s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_project_key_refusal 'project RPM certificate rejects an expired signing subkey' \
        'the pinned RPM certificate must contain exactly one usable signing subkey; found 0.' \
        "${library_copy}" "${project_key_listing}"
    write_project_key_listing "${project_key_listing}" - c \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        r s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245
    assert_project_key_refusal 'project RPM certificate rejects a revoked signing subkey' \
        'the pinned RPM certificate must contain exactly one usable signing subkey; found 0.' \
        "${library_copy}" "${project_key_listing}"
    write_project_key_listing "${project_key_listing}" - c \
        7B54065FE061E78ED2C96252E3BE996196ABEA7F \
        - s 1F5B769CE48A08AAC0A7D9DDECC9894B41830245 true
    assert_project_key_refusal 'project RPM certificate rejects an extra signing subkey' \
        'the pinned RPM certificate must contain exactly one usable signing subkey; found 2.' \
        "${library_copy}" "${project_key_listing}"

    source_rpm="${TEST_ROOT}/application.rpm"
    source_key="${TEST_ROOT}/RPM-GPG-KEY-OscarFrog"
    local phase='' events='' expected='' status=0
    for phase in fusion dependencies import application; do
        printf '%s\n' verified-rpm >"${source_rpm}"
        printf '%s\n' verified-key >"${source_key}"
        : >"${TEST_ROOT}/stage.log"
        status=73
        [[ ${phase} != import ]] || status=74
        assert_status_split "${status}" "transaction failure during ${phase}" \
            run_application_stage_mutation \
            "${library_copy}" "${mock_bin}" "${source_rpm}" "${source_key}" "${phase}"
        events=$(sed -n '/^isolated-check-content=/p; /^transaction=/p; /^system-import-content=/p; /^injected=/p' \
            "${TEST_ROOT}/stage.log") || test_error 'Cannot read the staged transaction log.'
        expected=$'isolated-check-content=verified-rpm\ntransaction=fusion'
        if [[ ${phase} != fusion ]]; then
            expected+=$'\ntransaction=dependencies'
        fi
        if [[ ${phase} == application || ${phase} == import ]]; then
            expected+=$'\nsystem-import-content=verified-key'
        fi
        if [[ ${phase} == application ]]; then
            expected+=$'\ntransaction=application'
        fi
        assert_equals "${expected}"$'\n'"injected=${phase}" "${events}" \
            "system import follows successful dependency installation (${phase})"
        assert_text_contains "${ASSERT_STDERR}" 'RPM Fusion setup was attempted. Any imported key and repository changes are not rolled back.' \
            "repository warning (${phase})"
        if [[ ${phase} != fusion ]]; then
            assert_text_contains "${ASSERT_STDERR}" 'system package changes are not rolled back' "package warning (${phase})"
        fi
        if [[ ${phase} == application || ${phase} == import ]]; then
            assert_text_contains "${ASSERT_STDERR}" 'OscarFrog signing key may remain' 'application signing key warning'
        else
            assert_text_not_contains "${ASSERT_STDERR}" 'OscarFrog' 'no application key change before import'
        fi
        staged_rpm_path=$(sed -n 's/^isolated-check-path=//p' "${TEST_ROOT}/stage.log")
        [[ ${staged_rpm_path} == /tmp/yt-dlp-aria2-downloader-application.*/application.rpm &&
            ! -e ${staged_rpm_path%/*} ]] || fail "staging cleanup after ${phase}"
    done
    printf '%s\n' verified-rpm >"${source_rpm}"
    printf '%s\n' verified-key >"${source_key}"
    : >"${TEST_ROOT}/root-commands.log"
    : >"${TEST_ROOT}/root-mktemp.log"
    : >"${TEST_ROOT}/stage.log"
    assert_status 0 'root staging remains bound to verified bytes after source mutation' \
        run_application_stage_mutation \
        "${library_copy}" "${mock_bin}" "${source_rpm}" "${source_key}"
    assert_file_contains "${source_rpm}" attacker-rpm \
        'source RPM was replaced after its root-owned copy'
    assert_file_contains "${source_key}" attacker-key \
        'source key was replaced after its root-owned copy'
    assert_file_contains "${TEST_ROOT}/stage.log" \
        'system-import-content=verified-key' \
        'system key import consumes the staged verified certificate'
    assert_file_contains "${TEST_ROOT}/stage.log" \
        'isolated-check-content=verified-rpm' \
        'isolated RPM verification consumes the staged verified package'
    assert_file_contains "${TEST_ROOT}/stage.log" \
        'dnf-application-content=verified-rpm' \
        'DNF consumes the staged verified package'
    # These two logs serialize each argument with Bash %q. The rpmkeys mock
    # independently checks the arguments forwarded by the sudo fixture.
    printf -v quoted_rpm '%q' "${source_rpm}"
    printf -v quoted_key '%q' "${source_key}"
    assert_file_not_contains "${TEST_ROOT}/dnf.log" "${quoted_rpm}" \
        'DNF never reopens the mutable source RPM path'
    assert_file_not_contains "${TEST_ROOT}/root-commands.log" \
        "rpmkeys --import ${quoted_key}" \
        'system key import never reopens the mutable source key path'
    staged_key_path=$(sed -n 's/^system-import-path=//p' \
        "${TEST_ROOT}/stage.log")
    staged_rpm_path=$(sed -n 's/^dnf-application-path=//p' \
        "${TEST_ROOT}/stage.log")
    [[ ${staged_key_path} == /tmp/yt-dlp-aria2-downloader-application.*/signing-key.asc ]] \
        || fail 'system key import did not use root staging.'
    [[ ${staged_rpm_path} == /tmp/yt-dlp-aria2-downloader-application.*/application.rpm ]] \
        || fail 'DNF did not use root staging.'
    [[ ! -e ${staged_rpm_path%/*} ]] \
        || fail 'root-owned application staging survived successful installation.'
    assert_file_contains "${TEST_ROOT}/root-mktemp.log" \
        'mktemp -d --tmpdir=/tmp yt-dlp-aria2-downloader-application.XXXXXXXX' \
        'application staging directory is created through the privileged boundary'

    printf '%s\n' 'Fedora bootstrap authentication integration passed.'
}

main "$@"
