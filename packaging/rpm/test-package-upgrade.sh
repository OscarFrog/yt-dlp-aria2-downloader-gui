#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : packaging/rpm/test-package-upgrade.sh
# Purpose     : Validate RPM upgrades from the previous immutable release.
# ==============================================================================

set -Eeuo pipefail
umask 077

readonly PACKAGE_NAME='yt-dlp-aria2-downloader-gui'

package_installed=false

cleanup() {
    if [[ ${package_installed} == true ]]; then
        dnf remove --assumeyes "${PACKAGE_NAME}" >/dev/null 2>&1 || true
    fi
    package_runtime_fixture_cleanup
}

parse_rpm_upgrade_arguments() {
    local version=''

    local allow_unsigned=false

    if [[ ${1:-} == --allow-unsigned-dev ]]; then
        allow_unsigned=true
        shift
    fi
    readonly ALLOW_UNSIGNED_DEV=${allow_unsigned}
    if (($# != 4)); then
        printf 'Usage: %s [--allow-unsigned-dev] OLD.rpm NEW.rpm OLD_VERSION NEW_VERSION\n' \
            "${0##*/}" >&2
        exit 2
    fi
    readonly OLD_INPUT=$1
    readonly NEW_INPUT=$2
    readonly OLD_VERSION=$3
    readonly NEW_VERSION=$4

    for version in "${OLD_VERSION}" "${NEW_VERSION}"; do
        [[ ${version} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
            printf 'Error: invalid package version: %s\n' "${version}" >&2
            exit 2
        }
    done
}

require_rpm_upgrade_environment() {
    local command_name=''

    ((EUID == 0)) || {
        printf 'Error: RPM upgrade test must run as root.\n' >&2
        exit 77
    }
    for command_name in \
        desktop-file-validate dnf grep mkdir mktemp realpath rm rmdir \
        install rpm rpmkeys sha256sum tar; do
        command -v "${command_name}" >/dev/null 2>&1 || {
            printf 'Error: required command is absent: %s\n' \
                "${command_name}" >&2
            exit 127
        }
    done
}

initialize_rpm_upgrade_paths() {
    local script=${BASH_SOURCE[0]}

    if ! OLD_PACKAGE=$(realpath -e -- "${OLD_INPUT}" && printf '.'); then
        printf 'Error: unable to resolve previous RPM package: %s\n' \
            "${OLD_INPUT}" >&2
        exit 2
    fi
    OLD_PACKAGE=${OLD_PACKAGE%$'\n.'}
    readonly OLD_PACKAGE
    if ! NEW_PACKAGE=$(realpath -e -- "${NEW_INPUT}" && printf '.'); then
        printf 'Error: unable to resolve current RPM package: %s\n' \
            "${NEW_INPUT}" >&2
        exit 2
    fi
    NEW_PACKAGE=${NEW_PACKAGE%$'\n.'}
    readonly NEW_PACKAGE
    [[ -f ${OLD_PACKAGE} && ${OLD_PACKAGE} == *.rpm ]] || {
        printf 'Error: previous package is not a regular RPM file: %s\n' \
            "${OLD_PACKAGE}" >&2
        exit 2
    }
    [[ -f ${NEW_PACKAGE} && ${NEW_PACKAGE} == *.rpm ]] || {
        printf 'Error: current package is not a regular RPM file: %s\n' \
            "${NEW_PACKAGE}" >&2
        exit 2
    }

    if [[ -z ${HOME:-} || ${HOME} != /* ]]; then
        printf 'Error: HOME must be an absolute path for the upgrade test.\n' >&2
        exit 64
    fi
    DATA_HOME=${XDG_DATA_HOME:-${HOME}/.local/share}
    if [[ ${DATA_HOME} != /* ]]; then
        DATA_HOME="${HOME}/.local/share"
    fi
    readonly DATA_HOME
    RUNTIME_ROOT="${DATA_HOME}/yt-dlp-aria2-downloader/runtime"
    readonly RUNTIME_ROOT

    # Ignore CDPATH and preserve trailing newlines in the physical project path.
    [[ ${script} == /* ]] || script="${PWD}/${script}"
    PROJECT_DIR=$(cd -P -- "${script%/*}/../.." && pwd -P && printf '.')
    PROJECT_DIR=${PROJECT_DIR%$'\n.'}
    readonly PROJECT_DIR
    # shellcheck source=tests/lib/package-lifecycle.sh
    source "${PROJECT_DIR}/tests/lib/package-lifecycle.sh"
    # shellcheck source=tests/lib/package-runtime-preservation.sh
    source "${PROJECT_DIR}/tests/lib/package-runtime-preservation.sh"
}

validate_rpm_upgrade_initial_state() {
    if rpm -q "${PACKAGE_NAME}" >/dev/null 2>&1; then
        printf 'Error: %s must not be installed before the upgrade test.\n' \
            "${PACKAGE_NAME}" >&2
        exit 65
    fi
}

initialize_rpm_upgrade_cleanup() {
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
}

assert_installed_rpm_version() {
    local expected_version=$1
    local stage=$2
    local installed_package_version=''

    installed_package_version=$(rpm -q --qf '%{VERSION}\n' "${PACKAGE_NAME}") || {
        printf 'Error: unable to read installed RPM version during %s.\n' \
            "${stage}" >&2
        return 65
    }
    if [[ ${installed_package_version} != "${expected_version}" ]]; then
        printf 'Error: unexpected installed RPM version during %s: %s (expected %s).\n' \
            "${stage}" "${installed_package_version}" "${expected_version}" >&2
        return 65
    fi
    assert_package_cli_version RPM "${expected_version}" "${stage}"
}

install_previous_rpm() {
    package_test_install_rpm "${OLD_PACKAGE}" false
    package_installed=true
    assert_installed_rpm_version \
        "${OLD_VERSION}" 'previous package installation'
    assert_runtime_preserved 'installation of previous package'
}

upgrade_rpm_package() {
    package_test_install_rpm "${NEW_PACKAGE}" "${ALLOW_UNSIGNED_DEV}"
    assert_current_rpm_installed "${PACKAGE_NAME}" "${NEW_VERSION}"
    assert_installed_rpm_version "${NEW_VERSION}" 'package upgrade'
    assert_runtime_preserved 'package upgrade'
    assert_common_package_payload RPM
    [[ -x /usr/libexec/yt-dlp-aria2-downloader/runtime-manager.sh ]] || {
        printf '%s\n' 'Error: upgraded RPM runtime manager is absent.' >&2
        exit 65
    }
}

remove_upgraded_rpm() {
    dnf remove --assumeyes "${PACKAGE_NAME}"
    package_installed=false
    assert_runtime_removed 'final package removal'
    if rpm -q "${PACKAGE_NAME}" >/dev/null 2>&1; then
        printf 'Error: RPM remains installed after upgrade/removal.\n' >&2
        exit 65
    fi
    assert_package_paths_absent RPM 'upgrade removal' \
        '/usr/libexec/yt-dlp-aria2-downloader' \
        "/usr/share/doc/${PACKAGE_NAME}" \
        "/usr/share/licenses/${PACKAGE_NAME}"
}

main() {
    parse_rpm_upgrade_arguments "$@"
    require_rpm_upgrade_environment
    initialize_rpm_upgrade_paths
    validate_rpm_upgrade_initial_state
    initialize_rpm_upgrade_cleanup
    package_runtime_fixture_prepare \
        "package-upgrade-preservation:${OLD_VERSION}->${NEW_VERSION}"
    install_previous_rpm
    upgrade_rpm_package
    remove_upgraded_rpm

    printf 'RPM upgrade passed: %s -> %s.\n' "${OLD_VERSION}" "${NEW_VERSION}"
}

main "$@"
