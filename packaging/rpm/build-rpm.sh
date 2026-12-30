#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : packaging/rpm/build-rpm.sh
# Purpose     : Build the Fedora RPM package.
# ==============================================================================

set -Eeuo pipefail
umask 022

readonly PACKAGE_NAME='yt-dlp-aria2-downloader-gui'

work_dir=''

cleanup() {
    local status=$? cleanup_status=0

    if [[ -n ${work_dir} ]]; then
        rm -rf -- "${work_dir}" || cleanup_status=$?
    fi
    exit "$((status != 0 ? status : cleanup_status))"
}

parse_rpm_build_arguments() {
    if (($# < 1 || $# > 2)); then
        printf 'Usage: %s VERSION [OUTPUT_DIR]\n' "${0##*/}" >&2
        exit 2
    fi

    readonly VERSION=$1
    readonly OUTPUT_DIR=${2:-dist}
    [[ ${VERSION} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
        printf 'Error: invalid package version: %s\n' "${VERSION}" >&2
        exit 2
    }
}

require_rpm_build_commands() {
    local command_name=''
    local build_target=''
    local kernel_arch=''

    if ! grep -Eqx 'ID=(fedora|"fedora")' /etc/os-release \
        || ! grep -Eqx 'VERSION_ID=(45|"45")' /etc/os-release \
        || ! kernel_arch=$(uname -m) || [[ ${kernel_arch} != x86_64 ]]; then
        printf '%s\n' 'Error: builds require Fedora 45 x86_64.' >&2
        exit 69
    fi

    command -v rpm >/dev/null 2>&1 || {
        printf '%s\n' 'Error: required command is absent: rpm' >&2
        exit 127
    }
    # The spec derives its Release suffix from the actual RPM buildroot.
    if ! build_target=$(LC_ALL=C rpm --eval '%{?fedora} %{?dist} %{_arch} %{_target_cpu}') \
        || [[ ${build_target} != '45 .fc45 x86_64 x86_64' ]]; then
        printf '%s\n' 'Error: the RPM build requires a native Fedora 45 x86_64 buildroot.' >&2
        exit 69
    fi

    for command_name in \
        basename cmp cp cpio desktop-file-validate find git gzip mkdir \
        mktemp realpath rm rpm2cpio rpmbuild stat; do
        command -v "${command_name}" >/dev/null 2>&1 || {
            printf 'Error: required command is absent: %s\n' \
                "${command_name}" >&2
            exit 127
        }
    done
}

initialize_rpm_build_paths() {
    local script=${BASH_SOURCE[0]}

    # Ignore CDPATH and preserve trailing newlines in the physical project path.
    [[ ${script} == /* ]] || script="${PWD}/${script}"
    PROJECT_DIR=$(cd -P -- "${script%/*}/../.." && pwd -P && printf '.')
    PROJECT_DIR=${PROJECT_DIR%$'\n.'}
    readonly PROJECT_DIR
}

validate_rpm_source_tree() {
    local source_status=''
    local source_version_output=''
    local source_version=''

    if ! source_status=$(
        git -C "${PROJECT_DIR}" status --porcelain=v1 --untracked-files=normal
    ); then
        printf 'Error: unable to inspect the package source worktree.\n' >&2
        exit 65
    fi
    if [[ -n ${source_status} ]]; then
        printf '%s\n' \
            'Error: package sources contain uncommitted changes.' >&2
        printf '%s\n' \
            'Commit the intended release changes before building a package.' >&2
        exit 65
    fi

    if ! source_version_output=$("${PROJECT_DIR}/src/download-video.sh" --version); then
        printf 'Error: unable to read the source-tree version.\n' >&2
        exit 65
    fi
    source_version=${source_version_output##* }
    if [[ ${source_version} != "${VERSION}" ]]; then
        printf 'Error: source version does not match requested package version.\n' >&2
        printf 'Source:    %s\n' "${source_version_output}" >&2
        printf 'Requested: %s\n' "${VERSION}" >&2
        exit 65
    fi
}

initialize_rpm_output_directory() {
    mkdir -p -- "${OUTPUT_DIR}"
    RESOLVED_OUTPUT_DIR=$(realpath -m -- "${OUTPUT_DIR}" && printf '.')
    RESOLVED_OUTPUT_DIR=${RESOLVED_OUTPUT_DIR%$'\n.'}
    readonly RESOLVED_OUTPUT_DIR
}

initialize_rpm_workspace() {
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    # Git and the RPM build phases change directories after allocation.
    if [[ -n ${TMPDIR:-} && ${TMPDIR} != /* ]]; then
        export TMPDIR="${PWD}/${TMPDIR}"
    fi
    work_dir=$(mktemp -d)
    readonly work_dir
    # rpmbuild reads _topdir only up to the first newline.
    if [[ ${work_dir} == *$'\n'* ]]; then
        (printf '%s\n' 'Error: the RPM build directory must not contain a newline. Check TMPDIR.' >&2) || :
        exit 65
    fi
}

prepare_rpmbuild_tree() {
    local output_variable=$1
    local prepared_topdir="${work_dir}/rpmbuild"

    mkdir -p -- \
        "${prepared_topdir}/BUILD" "${prepared_topdir}/BUILDROOT" \
        "${prepared_topdir}/RPMS" "${prepared_topdir}/SOURCES" \
        "${prepared_topdir}/SPECS" "${prepared_topdir}/SRPMS"
    # RPM otherwise creates its phase scripts outside the private build workspace.
    mkdir -m 0700 -- "${prepared_topdir}/TMP"
    printf -v "${output_variable}" '%s' "${prepared_topdir}"
}

build_rpm_payload() {
    local topdir=$1

    git -C "${PROJECT_DIR}" archive \
        --format=tar.gz \
        --prefix="${PACKAGE_NAME}-${VERSION}/" \
        --output="${topdir}/SOURCES/${PACKAGE_NAME}-${VERSION}.tar.gz" \
        HEAD
    cp -- "${PROJECT_DIR}/packaging/rpm/${PACKAGE_NAME}.spec" \
        "${topdir}/SPECS/"

    rpmbuild -bb \
        --define "_topdir ${topdir}" \
        --define '_tmppath %{_topdir}/TMP' \
        --define "_rpmformat 4" \
        --define "project_version ${VERSION}" \
        "${topdir}/SPECS/${PACKAGE_NAME}.spec"
}

publish_rpm_artifact() {
    local topdir=$1
    local output_variable=$2
    local rpm_list_file="${work_dir}/rpm-files"
    local rpm_name=''
    local published_rpm=''
    local -a rpm_files=()

    find "${topdir}/RPMS" -type f -name '*.rpm' -print0 >"${rpm_list_file}"
    mapfile -d '' -t rpm_files <"${rpm_list_file}"
    ((${#rpm_files[@]} == 1)) || {
        printf 'Error: expected one RPM, found %d.\n' \
            "${#rpm_files[@]}" >&2
        exit 65
    }
    rpm_name=$(basename -- "${rpm_files[0]}")
    published_rpm="${RESOLVED_OUTPUT_DIR}/${rpm_name}"
    cp -- "${rpm_files[0]}" "${published_rpm}"
    printf -v "${output_variable}" '%s' "${published_rpm}"
}

validate_rpm_artifact() {
    local rpm_path=$1
    local package_format=''
    local package_name=''
    local extracted="${work_dir}/extracted"
    local license_mode=''
    local license_path="${extracted}/usr/share/licenses/${PACKAGE_NAME}/LICENSE"
    local packaged_version=''

    if ! package_format=$(
        LC_ALL=C rpm -qp --qf '%{rpmformat}\n' -- "${rpm_path}"
    ); then
        printf 'Error: unable to determine the generated RPM package format.\n' >&2
        exit 65
    fi

    if [[ ${package_format} != 4 ]]; then
        printf 'Error: generated RPM uses unexpected package format: %s\n' \
            "${package_format}" >&2
        printf 'Expected RPM package format: 4\n' >&2
        exit 65
    fi

    package_name=$(LC_ALL=C rpm -qp --qf '%{NEVRA}.rpm' -- "${rpm_path}")
    if [[ ${package_name} != "${PACKAGE_NAME}-${VERSION}-1.fc45.x86_64.rpm" ||
        ${rpm_path##*/} != "${package_name}" ]]; then
        printf 'Error: unexpected Fedora 45 RPM identity: %s\n' "${package_name}" >&2
        exit 65
    fi

    rpm -qpi -- "${rpm_path}"
    rpm -qpl -- "${rpm_path}"
    rpm -qpR -- "${rpm_path}"

    # cpio may finish at TRAILER!!! before rpm2cpio writes all padding.
    rpm2cpio "${rpm_path}" >"${work_dir}/payload.cpio" || return $?
    mkdir -p -- "${extracted}"
    (
        cd -- "${extracted}" || exit $?
        cpio -idm --quiet
    ) <"${work_dir}/payload.cpio" || return $?
    if [[ ! -f ${license_path} || -L ${license_path} ]] \
        || ! license_mode=$(stat -c '%a' -- "${license_path}") \
        || [[ ${license_mode} != 644 ]] \
        || ! cmp -s -- "${PROJECT_DIR}/LICENSE" "${license_path}"; then
        printf '%s\n' 'Error: invalid packaged license or permissions.' >&2
        return 65
    fi
    packaged_version=$(
        "${extracted}/usr/bin/yt-dlp-aria2-downloader" --version
    )
    [[ ${packaged_version} == "yt-dlp-aria2-downloader version ${VERSION}" ]]
    desktop-file-validate --no-hints \
        "${extracted}/usr/share/applications/yt-dlp-aria2-downloader.desktop"
    [[ -f ${extracted}/usr/share/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg ]]

    printf 'RPM package created: %s\n' "${rpm_path}"
}

main() {
    local topdir=''
    local rpm_path=''

    parse_rpm_build_arguments "$@"
    require_rpm_build_commands
    initialize_rpm_build_paths
    validate_rpm_source_tree
    initialize_rpm_output_directory
    initialize_rpm_workspace
    prepare_rpmbuild_tree topdir
    build_rpm_payload "${topdir}"
    publish_rpm_artifact "${topdir}" rpm_path
    validate_rpm_artifact "${rpm_path}"
}

main "$@"
