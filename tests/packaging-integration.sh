#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/packaging-integration.sh
# Purpose     : Validate the staged package install tree.
# ==============================================================================

set -Eeuo pipefail
umask 077

script=${BASH_SOURCE[0]}
[[ ${script} == /* ]] || script="${PWD}/${script}"
SCRIPT_DIR=$(cd -P -- "${script%/*}" && pwd -P)
readonly SCRIPT_DIR
# Remove the fixed tests component without trimming the parent name.
PROJECT_DIR=${SCRIPT_DIR%/*}
readonly PROJECT_DIR
# Resolve the assertion library relative to this test script.
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/assert.sh
source "${SCRIPT_DIR}/lib/assert.sh"
# Exercise the same helper contract in staging and installed RPM lifecycles.
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/package-lifecycle.sh
source "${SCRIPT_DIR}/lib/package-lifecycle.sh"

for command_name in desktop-file-validate readlink stat; do
    command -v "${command_name}" >/dev/null 2>&1 || {
        printf 'Error: required command is absent: %s\n' "${command_name}" >&2
        exit 127
    }
done

version_output=$("${PROJECT_DIR}/src/download-video.sh" --version)
version=${version_output##* }
[[ ${version} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] \
    || fail "Invalid project version: ${version}"

root=''
suite_complete=false
exit_status=0
stage_signal=0
checks_active=false

# shellcheck disable=SC2329 # Invoked by the HUP, INT and TERM traps.
record_staging_signal() {
    local frame
    for frame in "${FUNCNAME[@]:1}"; do
        if builtin test "${frame}" = record_staging_signal; then
            return 0
        fi
    done
    ((stage_signal == 0)) || return 0
    stage_signal=$1
    # wait -p sets this variable when it has acquired the child's result.
    # An error already acquired takes priority when the next command saves it.
    if [[ -v completed_pid && ${result_saved:-false} == false ]]; then
        return 0
    fi
    exit_status=$((exit_status != 0 ? exit_status : stage_signal))
    if [[ ${checks_active} == true && -n ${root} ]]; then
        mkdir -- "${root}/.stop-staging-checks" 2>/dev/null || {
            (printf '%s\n' 'Error: unable to notify the package staging checks.' >&2) || :
        }
    fi
}

cleanup() {
    exit_status=$((exit_status != 0 ? exit_status : stage_signal))
    if ((exit_status == 0)) && [[ ${suite_complete} != true ]]; then
        exit_status=$((exit_status != 0 ? exit_status : 1))
        (printf '%s\n' 'Error: package staging checks ended before completion.' >&2) || :
    fi
    [[ -z ${root} ]] || rm -rf -- "${root}" 2>/dev/null || {
        exit_status=$((exit_status != 0 ? exit_status : $?))
        (printf '%s\n' 'Error: unable to remove the package staging directory.' >&2) || :
    }
    # The stage is settled. Seal the verdict before writing its public record.
    trap '' HUP INT TERM
    if ((exit_status == 0)); then
        printf 'Packaging integration tests passed.\n' || exit_status=$?
    fi
    exit "${exit_status}"
}

test_rpm_transaction_routing() {
    local kind=''
    local script=''

    for kind in lifecycle upgrade; do
        script="packaging/rpm/test-package-${kind}.sh"
        assert_file_contains "${PROJECT_DIR}/.github/workflows/packages.yml" \
            "bash ${script} --allow-unsigned-dev" "RPM ${kind} opts in for PR packages"
        assert_file_not_contains "${PROJECT_DIR}/.github/workflows/release.yml" \
            "bash ${script} --allow-unsigned-dev" "RPM ${kind} keeps release signature verification"
    done
    # shellcheck disable=SC2016 # Literal old-package call must never inherit the development flag.
    assert_file_contains "${PROJECT_DIR}/packaging/rpm/test-package-upgrade.sh" \
        'package_test_install_rpm "${OLD_PACKAGE}" false' 'previous immutable RPM always requires its signature'
}

test_rpm_first_install_cleanup() {
    local driver="${root}/cleanup-driver.sh" journal="${root}/cleanup-events"
    local phase='' script='' scenario='' expected='' code=0
    local empty_bin="${root}/empty-bin"
    local name=yt-dlp-aria2-downloader-gui diagnostic=''
    local cleanup_message='Error: unable to remove the private RPM stage (status 43).'
    local -a scenarios=()

    # Run the actual callers with errexit, their exit traps and a private empty PATH.
    # A failed transaction and a failed stage cleanup can return the same status.
    mkdir -- "${empty_bin}"
    for phase in install_initial_rpm reinstall_and_remove_rpm install_previous_rpm; do
        script=lifecycle
        [[ ${phase} != install_previous_rpm ]] || script=upgrade
        sed -n -e '/^cleanup() {$/,/^}$/p' -e "/^${phase}() {$/,/^}$/p" \
            "${PROJECT_DIR}/packaging/rpm/test-package-${script}.sh" >"${driver}"
        cat >>"${driver}" <<'RPM_CLEANUP'
set -Eeuo pipefail
source "$1"
phase=$2 scenario=$3 journal=$4
PACKAGE_NAME=$5
PROJECT_DIR=/fixture PACKAGE_PATH=fixture.rpm OLD_PACKAGE=fixture.rpm
identity=${PACKAGE_NAME}-1.2.3-1.fc45.x86_64
WORK_DIR='' ALLOW_UNSIGNED_DEV=false package_installed=false
package_runtime_fixture_cleanup() { :; }
mktemp() { printf '/fixture/stage\n'; }
mkdir() { :; }
install() { :; }
rpmkeys() { :; }
rpm() {
    case $1 in
        -qa)
            [[ $# == 6 && $2 == --qf && $3 == '%{NAME}\n' && $4 == -- && $5 == rpm && $6 == "$PACKAGE_NAME" && ${LC_ALL:-} == C ]] || return 92
            case $scenario in
                present) printf 'rpm\n%s\n' "$PACKAGE_NAME" ;;
                partial) printf 'rpm\n'; return 66 ;;
                absence-stderr) printf 'rpm\n' >&2 ;;
                absence-split) printf rpm; printf '\n' >&2 ;;
                truncated) printf rpm ;;
                empty) return 0 ;;
                *) printf 'rpm\n' ;;
            esac ;;
        -qp)
            if [[ $3 == *NEVRA* ]]; then printf '%s %s\n' "$PACKAGE_NAME" "$identity"
            else printf 'signed\n'; fi ;;
        -q)
            case $scenario in
                changed) printf 'other\n' ;;
                identity-stderr) printf '%s\n' "$identity" >&2 ;;
                identity-split) printf '%s' "$identity"; printf '\n' >&2 ;;
                identity-stderr-lf) printf '%s\n' "$identity"; printf '\n' >&2 ;;
                identity-truncated) printf '%s' "$identity" ;;
                identity-extra-lf) printf '%s\n\n' "$identity" ;;
                *) printf '%s\n' "$identity" ;;
            esac ;;
        *) return 93 ;;
    esac
}
rm() { printf 'stage\n' >>"$journal"; return 43; }
dnf() {
    printf '%s\n' "$1" >>"$journal"
    case $1 in
        install) [[ $scenario != failed ]] || return 43 ;;
        remove) [[ $# == 3 && $2 == --assumeyes && $3 == "$identity" ]] || printf 'wrong target\n' >>"$journal"
                return 37 ;;
        *) return 94 ;;
    esac
}
trap cleanup EXIT
"$phase"
RPM_CLEANUP
        scenarios=(installed failed changed present partial truncated empty)
        # One caller covers the shared reader's stream and record boundaries.
        if [[ ${phase} == install_initial_rpm ]]; then
            scenarios+=(absence-stderr absence-split identity-stderr identity-split
                identity-stderr-lf identity-truncated identity-extra-lf)
        fi
        for scenario in "${scenarios[@]}"; do
            code=43
            diagnostic=${cleanup_message}
            expected=$'install\nstage'
            case ${scenario} in
                failed) : ;;
                changed | identity-*) diagnostic+=$'\nError: unable to confirm the installed test RPM for cleanup.' ;;
                installed) expected+=$'\nremove' ;;
                present | partial | truncated | empty | absence-*)
                    expected=stage
                    code=65
                    diagnostic="Error: unable to confirm absence of RPM ${name}."
                    if [[ ${scenario} == partial ]]; then
                        code=66
                    elif [[ ${scenario} == present ]]; then
                        diagnostic="Error: ${name} is already installed."
                    fi
                    diagnostic+=$'\n'${cleanup_message}
                    ;;
                *) fail "Unknown RPM cleanup scenario: ${scenario}" ;;
            esac
            : >"${journal}"
            assert_status_split "${code}" "${phase} ${scenario}" \
                env -i PATH="${empty_bin}" /usr/bin/bash --noprofile --norc "${driver}" \
                "${SCRIPT_DIR}/lib/package-lifecycle.sh" "${phase}" "${scenario}" "${journal}" "${name}"
            assert_equals '' "${ASSERT_STDOUT}" 'RPM cleanup has no result data'
            assert_equals "${diagnostic}" "${ASSERT_STDERR}" "${phase} ${scenario} diagnostics"
            assert_equals "${expected}" "$(<"${journal}")" "${phase} ${scenario} cleanup order and ownership"
        done
    done
}

assert_rpm_absence_case() {
    local phase=$1 stage=$2 scenario=$3 code=$4 events=$5 diagnostic=${6:-}
    local journal="${root}/absence-events" label="${stage} ${scenario}"

    : >"${journal}"
    assert_status_split "${code}" "${label}" \
        env -i PATH="${root}/absence-bin" /usr/bin/bash --noprofile --norc "${root}/absence-driver.sh" \
        "${SCRIPT_DIR}/lib/package-lifecycle.sh" "${phase}" "${stage}" "${scenario}" "${journal}"
    assert_equals '' "${ASSERT_STDOUT}" "${label} output"
    assert_equals "${diagnostic}" "${ASSERT_STDERR}" "${label} diagnostic"
    assert_equals "${events}" "$(<"${journal}")" "${label} order"
}

test_rpm_absence_checks() {
    local driver="${root}/absence-driver.sh" phase script stage present events
    local -a stages

    # Reject an incomplete answer before preparation or any check of the removed files.
    mkdir -- "${root}/absence-bin"
    for phase in validate_rpm_initial_state validate_rpm_upgrade_initial_state remove_rpm remove_upgraded_rpm; do
        script=lifecycle
        [[ ${phase} != *upgrade* ]] || script=upgrade
        sed -n -e '/^cleanup() {$/,/^}$/p' -e "/^${phase}() {$/,/^}$/p" \
            "${PROJECT_DIR}/packaging/rpm/test-package-${script}.sh" >"${driver}"
        cat >>"${driver}" <<'RPM_ABSENCE'
set -Eeuo pipefail
source "$1"
phase=$2 stage=$3 scenario=$4 journal=$5 PACKAGE_NAME=fixture
WORK_DIR='' package_installed=false
package_runtime_fixture_cleanup() { :; }
note() { printf '%s\n' "$1" >>"$journal"; }
dnf() {
    note remove
    if [[ $scenario == refused ]]; then
        [[ ! -v retried ]] || return 41
        retried=yes
        return 37
    fi
}
assert_runtime_removed() { note runtime; [[ $scenario != runtime ]] || return 33; }
assert_rpm_payload_absent() { note paths; return 39; }
assert_package_paths_absent() { note paths; return 39; }
rpm() {
    note query
    [[ $# == 6 && $1 == -qa && $2 == --qf && $3 == '%{NAME}\n' && $4 == -- && $5 == rpm && $6 == "$PACKAGE_NAME" ]] || return 92
    [[ $package_installed == false && ${LC_ALL:-} == C ]] || return 93
    if [[ $scenario == present ]]; then printf '%s\n' "$PACKAGE_NAME"; fi
    printf 'rpm\n'
    [[ $scenario != partial ]] || return 66
}
if [[ $phase == remove_* ]]; then
    package_installed=true
    trap cleanup EXIT
fi
"$phase" "$stage"
RPM_ABSENCE
        case ${phase} in
            validate_rpm_initial_state)
                stages=(before)
                present='fixture is already installed.'
                ;;
            validate_rpm_upgrade_initial_state)
                stages=(upgrade)
                present='fixture must not be installed before the upgrade test.'
                ;;
            remove_rpm) stages=('initial removal' 'reinstall/removal') ;;
            remove_upgraded_rpm) stages=('upgrade/removal') ;;
            *) fail "Unknown RPM phase: ${phase}" ;;
        esac
        for stage in "${stages[@]}"; do
            events=query
            if [[ ${phase} == remove_* ]]; then
                present="RPM remains installed after ${stage}."
                events=$'remove\nquery'
                if [[ ${phase} == remove_upgraded_rpm ]]; then
                    events=$'remove\nruntime\nquery'
                    assert_rpm_absence_case "${phase}" "${stage}" runtime 33 $'remove\nruntime'
                fi
                assert_rpm_absence_case "${phase}" "${stage}" refused 37 $'remove\nremove'
                assert_rpm_absence_case "${phase}" "${stage}" paths 39 "${events}"$'\npaths'
            else
                assert_rpm_absence_case "${phase}" "${stage}" absent 0 query
            fi
            assert_rpm_absence_case "${phase}" "${stage}" partial 66 "${events}" \
                'Error: unable to confirm absence of RPM fixture.'
            assert_rpm_absence_case "${phase}" "${stage}" present 65 "${events}" "Error: ${present}"
        done
    done
}

test_rpm_build_target_refusal() {
    local target=''
    local probe_status
    local probe_dir="${root}/rpm-build-target"
    local probe_receipt="${probe_dir}/query"

    mkdir -p -- "${probe_dir}"
    cat >"${probe_dir}/rpm" <<'RPM_PROBE'
#!/usr/bin/env bash
[[ $# == 2 && $1 == --eval && $2 == '%{?fedora} %{?dist} %{_arch} %{_target_cpu}' ]] || exit 99
printf '%s\n' "${FIXTURE_RPM_TARGET}" || exit 98
printf '%s %s\n' "${FIXTURE_RPM_TARGET}" "${FIXTURE_RPM_STATUS}" >>"${FIXTURE_RPM_RECEIPT}" || exit 98
exit "${FIXTURE_RPM_STATUS}"
RPM_PROBE
    chmod 700 -- "${probe_dir}/rpm"
    for target in '44 .fc44 x86_64 x86_64' '44 .fc45 x86_64 x86_64' '45 .fc44 x86_64 x86_64' \
        '45 .fc45 other x86_64' '45 .fc45 x86_64 other' '45 .fc45 x86_64 x86_64'; do
        probe_status=0
        [[ ${target} != '45 .fc45 x86_64 x86_64' ]] || probe_status=1
        : >"${probe_receipt}"
        assert_status_split 69 "RPM builder rejects target ${target} with probe status ${probe_status}" \
            env PATH="${probe_dir}:${PATH}" FIXTURE_RPM_TARGET="${target}" \
            FIXTURE_RPM_STATUS="${probe_status}" FIXTURE_RPM_RECEIPT="${probe_receipt}" \
            bash "${PROJECT_DIR}/packaging/rpm/build-rpm.sh" "${version}" "${probe_dir}/dist"
        assert_file_has_line "${probe_receipt}" "${target} ${probe_status}" 'RPM builder used the selected probe'
        assert_text_contains "${ASSERT_STDERR}" 'the RPM build requires a native Fedora 45 x86_64 buildroot' \
            'RPM builder reports the native target refusal'
        [[ ! -e ${probe_dir}/dist && ! -L ${probe_dir}/dist ]] || fail 'Rejected buildroot left an output path'
    done
}

test_rpm_workspace_refusal() {
    local probe="${root}/rpm-workspace.sh"
    local ordinary='/fixture/nom ordinaire/tmp.abc'
    local workspace=$'/fixture/build\npart/tmp.fixture'
    local expected="${root}/rpm-expected"
    local receipt="${root}/rpm-cleanup"

    # Exercise the allocation and EXIT trap without invoking the RPM toolchain.
    sed -n '/^cleanup() {$/,/^}$/p; /^initialize_rpm_workspace() {$/,/^}$/p' \
        "${PROJECT_DIR}/packaging/rpm/build-rpm.sh" >"${probe}"
    cat >>"${probe}" <<'RPM_WORKSPACE'
set -Eeuo pipefail
PATH=/dev/null
workspace=$1
mktemp() { printf '%s\n' "${workspace:-${TMPDIR}/tmp.fixture}"; }
rm_status=${2:-0}
rm() { printf '%s\0' "$#" "$@" >&3; return "${rm_status}"; }
[[ ${3:-} != closed ]] || exec 2>&-
initialize_rpm_workspace
RPM_WORKSPACE
    assert_status_split 0 'RPM builder accepts an ordinary workspace' \
        bash "${probe}" "${ordinary}" 3>/dev/null
    assert_status 0 'RPM builder resolves a relative TMPDIR before allocation' \
        env TMPDIR=work bash "${probe}" '' 3>"${receipt}"
    printf '%s\0' 3 -rf -- "${PWD}/work/tmp.fixture" >"${expected}"
    cmp -s -- "${expected}" "${receipt}" || fail 'RPM builder must keep the original working directory'
    assert_status_split 65 'RPM builder rejects a newline in the allocated path' \
        bash "${probe}" "${workspace}" 3>"${receipt}"
    assert_equals '' "${ASSERT_STDOUT}" 'no RPM output on workspace refusal'
    assert_equals 'Error: the RPM build directory must not contain a newline. Check TMPDIR.' \
        "${ASSERT_STDERR}" 'RPM builder reports the workspace refusal'
    printf '%s\0' 3 -rf -- "${workspace}" >"${expected}"
    cmp -s -- "${expected}" "${receipt}" || fail 'RPM builder must clean only the allocated path once'
    assert_status 65 'RPM workspace refusal survives a closed stderr' \
        bash "${probe}" "${workspace}" 0 closed 3>/dev/null
    assert_status 65 'RPM workspace refusal takes precedence over cleanup failure' \
        bash "${probe}" "${workspace}" 7 3>/dev/null
    assert_status 7 'RPM cleanup failure is reported after success' \
        bash "${probe}" "${ordinary}" 7 3>/dev/null
}

test_rpm_version_check() {
    local stage="${root}/rpm-version"
    local spec="${PROJECT_DIR}/packaging/rpm/yt-dlp-aria2-downloader-gui.spec"
    local probe="${stage}/usr/bin/yt-dlp-aria2-downloader"
    local desktop='yt-dlp-aria2-downloader.desktop'

    mkdir -p -- "${stage}/usr/bin" "${stage}/usr/share/applications"
    cp -- "${PROJECT_DIR}/packaging/${desktop}" "${stage}/usr/share/applications/"
    # Exercise the spec's check phase without requiring rpm-build in FULL.
    # Only the numeric version is interpolated. The private root is the cwd.
    sed -n '/^%check$/,/^%post$/{
        /^%check$/d
        /^%post$/d
        s|%{buildroot}|.|g
        s|%{_bindir}|/usr/bin|g
        s|%{_datadir}|/usr/share|g
        s|%{version}|'"${version}"'|g
        p
    }' "${spec}" >"${stage}/check.sh"
    cat >"${probe}" <<'RPM_VERSION'
#!/bin/sh
[ "$#" -eq 1 ] && [ "$1" = --version ] || exit 98
printf 'yt-dlp-aria2-downloader version %s\n' "${FIXTURE_VERSION}" || exit 99
exit "${FIXTURE_STATUS}"
RPM_VERSION
    chmod 700 -- "${probe}"
    assert_status 0 'RPM check accepts the expected version on success' \
        env -C "${stage}" FIXTURE_VERSION="${version}" FIXTURE_STATUS=0 /bin/sh -e check.sh
    assert_status 1 'RPM check rejects a different version on success' \
        env -C "${stage}" FIXTURE_VERSION="${version}.0" FIXTURE_STATUS=0 /bin/sh -e check.sh
    assert_status 73 'RPM check rejects correct output followed by failure' \
        env -C "${stage}" FIXTURE_VERSION="${version}" FIXTURE_STATUS=73 /bin/sh -e check.sh
}

test_rejected_private_directories() {
    local invalid_private_dir=''
    local invalid_root=''

    for invalid_private_dir in \
        '/usr/' \
        '/usr/.' \
        '/usr/..' \
        '/usr' \
        '/usr/lib/'$'a\nb' \
        '/usr/lib/'$'a\rb' \
        '/usr//lib/yt-dlp-aria2-downloader' \
        '/usr/lib/yt-dlp-aria2-downloader/' \
        '/usr/lib/../lib/yt-dlp-aria2-downloader' \
        '/opt/yt-dlp-aria2-downloader' \
        'usr/lib/yt-dlp-aria2-downloader'; do
        invalid_root="${root}/invalid-${RANDOM}-${RANDOM}"
        assert_status_split 2 "install-tree rejects PRIVATE_DIR ${invalid_private_dir}" \
            bash "${PROJECT_DIR}/packaging/install-tree.sh" "${invalid_root}" "${version}" "${invalid_private_dir}"
        assert_text_contains "${ASSERT_STDERR}" 'Error: invalid PRIVATE_DIR.' 'install-tree reports the invalid private directory'
        [[ ! -e ${invalid_root} && ! -L ${invalid_root} ]] \
            || fail "Rejected PRIVATE_DIR left a staging path: ${invalid_private_dir}"
    done

    # A case-insensitive pattern match would build launchers for a different root.
    invalid_root="${root}/case-sensitive-prefix"
    assert_status_split 2 'install-tree keeps the private prefix case-sensitive' \
        bash -O nocasematch "${PROJECT_DIR}/packaging/install-tree.sh" "${invalid_root}" "${version}" /uSr/lib/app
    assert_equals 'Error: invalid PRIVATE_DIR.' "${ASSERT_STDERR}" 'install-tree rejects a mixed-case prefix'
    [[ ! -e ${invalid_root} && ! -L ${invalid_root} ]] || fail 'Mixed-case prefix left a staging path.'
}

test_install_tree_source_identity() {
    local source_dir="${root}/source"$'\n'
    local stage="${root}/unexpected-stage"
    local search=''

    # Only the intended source contains the first input. A wrong parent
    # fails on that file, not on the deliberately absent second one.
    mkdir -p -- "${source_dir}/packaging" "${source_dir}/src" "${root}/source/packaging"
    cp -- "${PROJECT_DIR}/packaging/install-tree.sh" "${source_dir}/packaging/"
    : >"${source_dir}/src/download-video.sh"
    for search in '' . "${root}/source"; do
        assert_status_split 66 'install-tree resolves its own source root' \
            env -C "${source_dir}" "CDPATH=${search}" bash packaging/install-tree.sh \
            "${stage}" "${version}" /usr/libexec/yt-dlp-aria2-downloader
        assert_equals 'Error: required packaging input is absent: src/download-video-gui.sh' \
            "${ASSERT_STDERR}" 'only the second input is missing'
        [[ ! -e ${stage} && ! -L ${stage} ]] || fail 'Incomplete source created a staging directory.'
    done
}

test_rpm_path_identity() {
    local project="${root}/rpm-project"$'\n'
    local script='packaging/rpm/paths.sh'
    local search='' phase=''
    local -a probe=(env -C "${project}" HOME="${project}" bash "${script}")

    mkdir -p -- "${project}/packaging/rpm" "${project}/tests/lib" "${project}/out"
    : >"${project}/tests/lib/package-lifecycle.sh"
    : >"${project}/tests/lib/package-runtime-preservation.sh"
    : >"${project}/old.rpm"
    : >"${project}/new.rpm"
    : >"${project}/old.rpm"$'\n'
    ln -s -- $'old.rpm\n' "${project}/alias.rpm"

    # Keep the relative script location. Only the path helpers run.
    sed -n '/^initialize_rpm_.*_paths() {$/,/^}$/p; /^initialize_rpm_output_directory() {$/,/^}$/p' \
        "${PROJECT_DIR}/packaging/rpm/"{build-rpm,test-package-lifecycle,test-package-upgrade}.sh >"${project}/${script}"
    cat >>"${project}/${script}" <<'RPM_PATHS'
set -Eeuo pipefail
CDPATH=$1
case $2 in
    build)
        initialize_rpm_build_paths
        OUTPUT_DIR=$'out\n'
        initialize_rpm_output_directory
        [[ ${RESOLVED_OUTPUT_DIR} -ef ${OUTPUT_DIR} ]]
        ;;
    lifecycle)
        PACKAGE_INPUT=$3
        initialize_rpm_lifecycle_paths
        [[ ${PACKAGE_PATH} -ef $3 ]]
        ;;
    upgrade)
        OLD_INPUT=$3
        NEW_INPUT=$4
        initialize_rpm_upgrade_paths
        [[ ${OLD_PACKAGE} -ef $3 && ${NEW_PACKAGE} -ef $4 ]]
        ;;
esac
[[ ${PROJECT_DIR} == /* && ${PROJECT_DIR} -ef . ]]
RPM_PATHS
    for search in '' .; do
        for phase in build lifecycle upgrade; do
            assert_status 0 "RPM ${phase} preserves path identity with CDPATH='${search}'" \
                "${probe[@]}" "${search}" "${phase}" old.rpm new.rpm
        done
    done
    assert_status 2 'RPM lifecycle rejects a target ending in LF' \
        "${probe[@]}" '' lifecycle alias.rpm
    assert_status 2 'RPM upgrade rejects a previous target ending in LF' \
        "${probe[@]}" '' upgrade alias.rpm new.rpm
    assert_status 2 'RPM upgrade rejects a current target ending in LF' \
        "${probe[@]}" '' upgrade old.rpm alias.rpm
}

test_alternate_private_directory() {
    local alternate_root="${root}/libexec-case"

    bash "${PROJECT_DIR}/packaging/install-tree.sh" \
        "${alternate_root}" "${version}" \
        '/usr/libexec/yt-dlp-aria2-downloader' >/dev/null
    assert_link_target \
        "${alternate_root}/usr/bin/yt-dlp-aria2-downloader" \
        '../libexec/yt-dlp-aria2-downloader/download-video.sh' \
        'packaged CLI libexec symlink target'
    assert_link_target \
        "${alternate_root}/usr/bin/yt-dlp-aria2-downloader-gui" \
        '../libexec/yt-dlp-aria2-downloader/download-video-gui.sh' \
        'packaged GUI libexec symlink target'
    assert_packaged_executables \
        "${alternate_root}/usr/libexec/yt-dlp-aria2-downloader"
    assert_package_helper_behavior \
        "${alternate_root}/usr/bin/yt-dlp-aria2-downloader"
}

assert_packaged_executables() {
    local private_dir=$1
    local executable

    for executable in \
        download-video.sh \
        download-video-gui.sh \
        progress-monitor.sh \
        runtime-manager.sh \
        package-user-cleanup.sh; do
        [[ -f ${private_dir}/${executable} && -x ${private_dir}/${executable} && ! -L ${private_dir}/${executable} ]] \
            || fail "Missing packaged executable: ${executable}"
        assert_path_mode "${private_dir}/${executable}" 755 \
            "${executable} permissions"
    done

    local private_aria2_helper="${private_dir}/private-aria2-plan.py"
    local track_helper
    local -a expected_track_helpers=(private-art-tracks.py private-art-media.py private-art-subtitle.py)
    local -a installed_track_helpers=("${private_dir}"/private-art*.py)
    # This prefix also matches the obsolete spellings. Equal cardinality plus
    # every exact current filename excludes old modules and compatibility aliases.
    ((${#installed_track_helpers[@]} == ${#expected_track_helpers[@]})) \
        || fail 'Package must contain exactly the three current track helper modules.'
    for track_helper in "${expected_track_helpers[@]}"; do
        [[ -f ${private_dir}/${track_helper} && ! -L ${private_dir}/${track_helper} ]] \
            || fail 'Missing or unsafe packaged track helper.'
        assert_path_mode "${private_dir}/${track_helper}" 644 "${track_helper} permissions"
        python3 -I -B "${private_dir}/${track_helper}" --help >/dev/null \
            || fail 'Installed track helper cannot run independently.'
    done
    [[ -f ${private_dir}/private-process-supervisor.py &&
        ! -L ${private_dir}/private-process-supervisor.py ]] \
        || fail 'Missing or unsafe packaged process supervisor.'
    assert_path_mode "${private_dir}/private-process-supervisor.py" 644 \
        'private-process-supervisor.py permissions'
    [[ -f ${private_dir}/private-process-signals.sh && ! -L ${private_dir}/private-process-signals.sh ]] \
        || fail 'Missing or unsafe packaged signal library.'
    assert_path_mode "${private_dir}/private-process-signals.sh" 644 'signal library permissions'
    local private_launcher_helper="${private_dir}/private-launcher-manager.py"
    [[ -f ${private_aria2_helper} &&
        ! -L ${private_aria2_helper} &&
        ! -x ${private_aria2_helper} ]] \
        || fail 'Missing or unsafe packaged private aria2 helper.'
    assert_path_mode "${private_aria2_helper}" 644 \
        'private-aria2-plan.py permissions'

    [[ ! -e ${private_launcher_helper} && ! -L ${private_launcher_helper} ]] \
        || fail 'System package contains the portable-only launcher helper.'
}

assert_packaged_entrypoints() {
    local packaged_version

    packaged_version=$(
        "${root}/usr/bin/yt-dlp-aria2-downloader" --version
    )
    assert_link_target \
        "${root}/usr/bin/yt-dlp-aria2-downloader" \
        '../lib/yt-dlp-aria2-downloader/download-video.sh' \
        'packaged CLI symlink target'
    assert_link_target \
        "${root}/usr/bin/yt-dlp-aria2-downloader-gui" \
        '../lib/yt-dlp-aria2-downloader/download-video-gui.sh' \
        'packaged GUI symlink target'
    assert_equals "yt-dlp-aria2-downloader version ${version}" \
        "${packaged_version}" 'packaged CLI version'
}

assert_packaged_desktop_entry() {
    local desktop_file="${root}/usr/share/applications/yt-dlp-aria2-downloader.desktop"
    local launcher='/usr/bin/yt-dlp-aria2-downloader-gui'
    local field

    desktop-file-validate --no-hints "${desktop_file}"
    for field in "Exec=${launcher}" "TryExec=${launcher}" 'Icon=yt-dlp-aria2-downloader'; do
        grep -Fxq -- "${field}" "${desktop_file}" || fail "Missing exact desktop entry: ${field}"
    done
    [[ -x ${root}${launcher} ]] || fail 'Packaged desktop launcher is not executable.'
}

assert_packaged_assets() {
    local private_dir=$1
    local icon_file="${root}/usr/share/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg"
    local document document_path key_file

    [[ -f ${icon_file} && ! -L ${icon_file} ]] \
        || fail 'Missing packaged application icon.'
    assert_path_mode "${icon_file}" 644 'packaged icon permissions'

    for document in README.md README.fr.md CHANGELOG.md; do
        document_path="${root}/usr/share/doc/yt-dlp-aria2-downloader-gui/${document}"
        [[ -f ${document_path} && ! -L ${document_path} ]] \
            || fail "Missing packaged document: ${document}"
        assert_path_mode "${document_path}" 644 "${document} permissions"
    done

    for document in README.md README.fr.md; do
        document_path="${root}/usr/share/doc/yt-dlp-aria2-downloader-gui/${document}"
        assert_file_not_contains "${document_path}" '](TESTING.md)' \
            "${document} has no broken installed TESTING link"
        assert_file_not_contains "${document_path}" '](LICENSE)' \
            "${document} has no broken installed LICENSE link"
    done
    assert_file_contains \
        "${root}/usr/share/doc/yt-dlp-aria2-downloader-gui/README.md" \
        'For a launcher installed from a portable ZIP or Git checkout' \
        'English source-tree uninstall command is explicitly qualified'
    assert_file_contains \
        "${root}/usr/share/doc/yt-dlp-aria2-downloader-gui/README.fr.md" \
        'Pour un lanceur installé depuis une archive ZIP portable ou un checkout Git' \
        'French source-tree uninstall command is explicitly qualified'

    assert_package_paths_absent RPM 'package staging' \
        "${root}/usr/share/doc/yt-dlp-aria2-downloader-gui/tests" \
        "${root}/usr/share/doc/yt-dlp-aria2-downloader-gui/docs" \
        "${private_dir}/install-gui.sh"
    key_file="${private_dir}/keys/yt-dlp-public.key"
    [[ -f ${key_file} && ! -L ${key_file} ]] \
        || fail 'Package tree is missing the yt-dlp signing key.'
    assert_path_mode "${key_file}" 644 \
        'packaged yt-dlp signing-key permissions'
}

test_packaged_install_tree() {
    local private_dir="${root}/usr/lib/yt-dlp-aria2-downloader"

    bash "${PROJECT_DIR}/packaging/install-tree.sh" \
        "${root}" "${version}" '/usr/lib/yt-dlp-aria2-downloader'
    assert_packaged_executables "${private_dir}"
    assert_packaged_entrypoints
    assert_packaged_desktop_entry
    assert_packaged_assets "${private_dir}"
    assert_package_helper_behavior "${root}/usr/bin/yt-dlp-aria2-downloader"
}

run_staging_checks() {
    local -r stage_stop_record="${root}/.stop-staging-checks"
    # The owner alone removes the stage. Its stop record binds cancellation to
    # this worker without signaling a numeric PID after it may have exited.
    set -eT
    trap 'if [[ -e ${stage_stop_record} || -L ${stage_stop_record} ]]; then exit 125; fi' DEBUG
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    test_rpm_build_target_refusal
    test_rpm_workspace_refusal
    test_rpm_transaction_routing
    test_rpm_first_install_cleanup
    test_rpm_absence_checks
    test_rpm_version_check
    test_rejected_private_directories
    test_install_tree_source_identity
    test_rpm_path_identity
    test_alternate_private_directory
    test_packaged_install_tree
    mkdir -- "${root}/.staging-checks-complete"
}

main() {
    local worker completed_pid raw_status result_saved=false
    trap 'record_staging_signal 129' HUP
    trap 'record_staging_signal 130' INT
    trap 'record_staging_signal 143' TERM
    if ((stage_signal == 0)); then
        root=$(
            trap '' HUP INT TERM
            exec mktemp -d
        ) || exit "$((exit_status != 0 ? exit_status : $?))"
    fi
    checks_active=true
    if ((stage_signal == 0)); then
        # Explicit stdin preserves both an open stream and an already closed fd.
        run_staging_checks <&0 &
        worker=$!
        while [[ ! -v completed_pid ]]; do
            raw_status=0
            wait -p completed_pid "${worker}" || raw_status=$?
            if [[ ! -v completed_pid ]] && ((raw_status <= 128)); then
                (printf '%s\n' 'Error: staging child wait failed; retaining its private directory.' >&2) || :
                exit "$((exit_status != 0 ? exit_status : 70))"
            fi
        done
        exit_status=$((exit_status != 0 ? exit_status : raw_status != 0 ? raw_status : stage_signal))
        result_saved=true
        if [[ -d ${root}/.staging-checks-complete && ! -L ${root}/.staging-checks-complete ]]; then
            suite_complete=true
        fi
    fi
    checks_active=false
    cleanup
}

main "$@"
