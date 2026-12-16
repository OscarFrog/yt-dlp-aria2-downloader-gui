#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : packaging/install-tree.sh
# Purpose     : Assemble the packaged application tree under a staging DESTDIR.
# ==============================================================================

set -Eeuo pipefail
umask 022

readonly PACKAGE_NAME='yt-dlp-aria2-downloader-gui'

# A failed diagnostic must not turn a staging refusal into a write error.
install_tree_error() {
    (printf '%s\n' "$2" >&2) || :
    exit "$1"
}

valid_staging_dir() {
    local path=$1
    local rest=''
    local component=''

    [[ ${path} == /* &&
        ${path} != / &&
        ${path} != */ &&
        ${path} != *$'\n'* &&
        ${path} != *$'\r'* ]] || return 1

    rest=${path#/}
    while [[ -n ${rest} ]]; do
        if [[ ${rest} == */* ]]; then
            component=${rest%%/*}
            rest=${rest#*/}
        else
            component=${rest}
            rest=''
        fi

        [[ -n ${component} &&
            ${component} != . &&
            ${component} != .. ]] || return 1
    done

    return 0
}

valid_private_dir() {
    local path=$1
    local rest=''
    local component=''

    [[ ${path} == /usr/* &&
        ${path} != /usr/ &&
        ${path} != */ &&
        ${path} != *$'\n'* &&
        ${path} != *$'\r'* ]] || return 1

    rest=${path#/usr/}
    while [[ -n ${rest} ]]; do
        if [[ ${rest} == */* ]]; then
            component=${rest%%/*}
            rest=${rest#*/}
        else
            component=${rest}
            rest=''
        fi

        [[ -n ${component} &&
            ${component} != . &&
            ${component} != .. ]] || return 1
    done

    return 0
}

parse_install_tree_arguments() {
    if (($# != 3)); then
        install_tree_error 2 "Usage: ${0##*/} DESTDIR VERSION PRIVATE_DIR"
    fi

    readonly DESTDIR=$1
    readonly VERSION=$2
    readonly PRIVATE_DIR=$3
}

validate_install_tree_arguments() {
    # These predicates are intentionally handled as validation branches.
    # shellcheck disable=SC2310
    valid_staging_dir "${DESTDIR}" \
        || install_tree_error 2 'Error: DESTDIR must be an absolute canonical staging path.'
    # shellcheck disable=SC2310
    valid_private_dir "${PRIVATE_DIR}" || install_tree_error 2 'Error: invalid PRIVATE_DIR.'
    [[ ${VERSION} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || install_tree_error 2 'Error: invalid version.'
}

require_install_tree_commands() {
    local command_name=''
    local kernel_arch='' rpm_arch=''

    if ! grep -Eqx 'ID=(fedora|"fedora")' /etc/os-release \
        || ! grep -Eqx 'VERSION_ID=(45|"45")' /etc/os-release \
        || ! kernel_arch=$(uname -m) || ! rpm_arch=$(rpm -E '%{_arch}') \
        || [[ ${kernel_arch} != x86_64 || ${rpm_arch} != x86_64 ]]; then
        install_tree_error 69 'Error: staging requires Fedora 45 x86_64.'
    fi

    for command_name in install ln pwd; do
        command -v "${command_name}" >/dev/null 2>&1 \
            || install_tree_error 127 "Error: required command is absent: ${command_name}"
    done
}

initialize_install_tree_paths() {
    local script=${BASH_SOURCE[0]}

    # Absolute cd ignores CDPATH. Protect the physical source name from
    # command substitution stripping trailing newlines along with pwd's LF.
    [[ ${script} == /* ]] || script="${PWD}/${script}"
    PROJECT_DIR=$(cd -P -- "${script%/*}/.." && pwd -P && printf '.')
    PROJECT_DIR=${PROJECT_DIR%$'\n.'}
    readonly PROJECT_DIR

    PRIVATE_TARGET="${DESTDIR}${PRIVATE_DIR}"
    readonly PRIVATE_TARGET
    BIN_DIR="${DESTDIR}/usr/bin"
    readonly BIN_DIR
    APPLICATIONS_DIR="${DESTDIR}/usr/share/applications"
    readonly APPLICATIONS_DIR
    ICON_DIR="${DESTDIR}/usr/share/icons/hicolor/scalable/apps"
    readonly ICON_DIR
    DOC_DIR="${DESTDIR}/usr/share/doc/${PACKAGE_NAME}"
    readonly DOC_DIR
    MAN1_DIR="${DESTDIR}/usr/share/man/man1"
    readonly MAN1_DIR
}

validate_packaging_inputs() {
    local required_file=''

    for required_file in \
        download-video.sh \
        download-video-gui.sh \
        progress-monitor.sh \
        runtime-manager.sh \
        private-aria2-plan.py \
        private-art-tracks.py \
        private-art-media.py \
        private-art-subtitle.py \
        private-process-signals.sh \
        private-process-supervisor.py \
        packaging/package-user-cleanup.sh \
        README.md \
        README.fr.md \
        CHANGELOG.md \
        packaging/yt-dlp-aria2-downloader.desktop \
        packaging/icons/yt-dlp-aria2-downloader.svg \
        packaging/keys/yt-dlp-public.key \
        packaging/man/yt-dlp-aria2-downloader.1 \
        packaging/man/yt-dlp-aria2-downloader-gui.1; do
        [[ -f ${PROJECT_DIR}/${required_file} ]] \
            || install_tree_error 66 "Error: required packaging input is absent: ${required_file}"
    done
}

install_private_payload() {
    install -d -m 0755 -- "${PRIVATE_TARGET}" "${PRIVATE_TARGET}/keys"
    install -m 0755 -- \
        "${PROJECT_DIR}/download-video.sh" \
        "${PROJECT_DIR}/download-video-gui.sh" \
        "${PROJECT_DIR}/progress-monitor.sh" \
        "${PROJECT_DIR}/runtime-manager.sh" \
        "${PROJECT_DIR}/packaging/package-user-cleanup.sh" \
        "${PRIVATE_TARGET}/"
    install -m 0644 -- "${PROJECT_DIR}/private-aria2-plan.py" \
        "${PRIVATE_TARGET}/private-aria2-plan.py"
    install -m 0644 -- "${PROJECT_DIR}/private-art-tracks.py" \
        "${PROJECT_DIR}/private-art-media.py" \
        "${PROJECT_DIR}/private-art-subtitle.py" "${PRIVATE_TARGET}/"
    install -m 0644 -- "${PROJECT_DIR}/private-process-signals.sh" \
        "${PROJECT_DIR}/private-process-supervisor.py" "${PRIVATE_TARGET}/"
    install -m 0644 -- "${PROJECT_DIR}/packaging/keys/yt-dlp-public.key" \
        "${PRIVATE_TARGET}/keys/yt-dlp-public.key"
}

install_shared_payload() {
    install -d -m 0755 -- \
        "${APPLICATIONS_DIR}" "${ICON_DIR}" "${DOC_DIR}" "${MAN1_DIR}"
    install -m 0644 -- \
        "${PROJECT_DIR}/README.md" \
        "${PROJECT_DIR}/README.fr.md" \
        "${PROJECT_DIR}/CHANGELOG.md" \
        "${DOC_DIR}/"
    install -m 0644 -- \
        "${PROJECT_DIR}/packaging/yt-dlp-aria2-downloader.desktop" \
        "${APPLICATIONS_DIR}/yt-dlp-aria2-downloader.desktop"
    install -m 0644 -- \
        "${PROJECT_DIR}/packaging/icons/yt-dlp-aria2-downloader.svg" \
        "${ICON_DIR}/yt-dlp-aria2-downloader.svg"
    install -m 0644 -- \
        "${PROJECT_DIR}/packaging/man/yt-dlp-aria2-downloader.1" \
        "${PROJECT_DIR}/packaging/man/yt-dlp-aria2-downloader-gui.1" \
        "${MAN1_DIR}/"
}

install_package_launchers() {
    local relative_private="../${PRIVATE_DIR#/usr/}"

    install -d -m 0755 -- "${BIN_DIR}"
    ln -s -- "${relative_private}/download-video.sh" \
        "${BIN_DIR}/yt-dlp-aria2-downloader"
    ln -s -- "${relative_private}/download-video-gui.sh" \
        "${BIN_DIR}/yt-dlp-aria2-downloader-gui"
}

main() {
    parse_install_tree_arguments "$@"
    validate_install_tree_arguments
    require_install_tree_commands
    initialize_install_tree_paths
    validate_packaging_inputs
    install_private_payload
    install_shared_payload
    install_package_launchers

    printf 'Installed package tree for version %s under %s\n' \
        "${VERSION}" "${DESTDIR}"
}

main "$@"
