#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : scripts/ci-fedora-media.sh
# Purpose     : Provision authenticated Fedora 45 media tools for isolated CI jobs.
# ==============================================================================

set -Eeuo pipefail

provision_media() (
    local kernel_arch='' rpm_arch=''
    # shellcheck source=/dev/null
    source /etc/os-release
    if [[ ${ID:-} != fedora || ${VERSION_ID:-} != 45 ]] \
        || ! kernel_arch=$(uname -m) || ! rpm_arch=$(rpm -E '%{_arch}') \
        || [[ ${kernel_arch} != x86_64 || ${rpm_arch} != x86_64 ]]; then
        printf '%s\n' 'Error: media provisioning requires Fedora 45 x86_64.' >&2
        exit 69
    fi
    umask 077

    readonly rpmfusion_fingerprint=E9A491A3DE247814E7E067EAE06F8ECDD651FF2E
    readonly rpmfusion_id=rpmfusion-free-release:0:45:noarch
    bootstrap_dir=$(mktemp -d)
    trap 'rm -rf -- "${bootstrap_dir}"' EXIT
    gpg_home="${bootstrap_dir}/gnupg"
    key_listing="${bootstrap_dir}/key-listing"
    rpm_keyring="${bootstrap_dir}/rpm-keyring"
    mkdir -m 700 -- "${gpg_home}" "${rpm_keyring}"

    local -a fedora=(--repo=fedora --repo=updates)
    local -a media_repos=("${fedora[@]}" --repo=rpmfusion-free --repo=rpmfusion-free-updates)
    # install alone can retain older tools from the pinned container image.
    dnf distro-sync --assumeyes --refresh --best "${fedora[@]}"
    dnf install --assumeyes "${fedora[@]}" \
        ca-certificates cargo curl findutils gawk gcc git gnupg2 grep gzip procps-ng \
        python3 python3-pip rpm rust sed tar unzip util-linux

    curl --disable --fail --location --proto '=https' --tlsv1.2 \
        --retry 3 --retry-all-errors \
        --output "${bootstrap_dir}/RPM-GPG-KEY-rpmfusion-free-fedora-2020" \
        'https://download1.rpmfusion.org/free/fedora/RPM-GPG-KEY-rpmfusion-free-fedora-2020'
    curl --disable --fail --location --proto '=https' --tlsv1.2 \
        --retry 3 --retry-all-errors \
        --output "${bootstrap_dir}/rpmfusion-free-release-45.noarch.rpm" \
        'https://download1.rpmfusion.org/free/fedora/rpmfusion-free-release-45.noarch.rpm'

    gpg --homedir "${gpg_home}" --batch --no-options \
        --with-colons --show-keys --fingerprint \
        "${bootstrap_dir}/RPM-GPG-KEY-rpmfusion-free-fedora-2020" \
        >"${key_listing}"

    primary_count=$(
        awk -F: '$1 == "pub" { count++ } END { print count + 0 }' \
            "${key_listing}"
    )
    primary_fingerprint=$(
        awk -F: \
            '$1 == "pub" { want=1; next }
         want && $1 == "fpr" {
           print toupper($10)
           exit
         }' \
            "${key_listing}"
    )
    if [[ ${primary_count} != 1 ||
        ${primary_fingerprint} != "${rpmfusion_fingerprint}" ]]; then
        printf 'Error: unexpected RPM Fusion bootstrap key: count=%s fingerprint=%s\n' \
            "${primary_count}" "${primary_fingerprint:-<missing>}" >&2
        exit 65
    fi

    signature_state=$(
        LC_ALL=C rpm -qp --qf '%|OPENPGP?{signed}:{unsigned}|\n' \
            -- "${bootstrap_dir}/rpmfusion-free-release-45.noarch.rpm"
    )
    if [[ ${signature_state} != signed ]]; then
        printf 'Error: RPM Fusion bootstrap package has no OpenPGP signature.\n' >&2
        exit 65
    fi

    rpmkeys \
        --define "_keyring fs" \
        --define "_keyringpath ${rpm_keyring}" \
        --define "_keyring_lockpath ${rpm_keyring}/.keyring.lock" \
        --define "_rpmlock_path ${rpm_keyring}/.rpm.lock" \
        --import "${bootstrap_dir}/RPM-GPG-KEY-rpmfusion-free-fedora-2020"
    rpmkeys \
        --define "_keyring fs" \
        --define "_keyringpath ${rpm_keyring}" \
        --define "_keyring_lockpath ${rpm_keyring}/.keyring.lock" \
        --define "_rpmlock_path ${rpm_keyring}/.rpm.lock" \
        --checksig "${bootstrap_dir}/rpmfusion-free-release-45.noarch.rpm"

    resolved_id=$(
        LC_ALL=C rpm -qp --qf '%{NAME}:%{EPOCHNUM}:%{VERSION}:%{ARCH}\n' \
            "${bootstrap_dir}/rpmfusion-free-release-45.noarch.rpm"
    )
    if ! builtin test "${resolved_id}" = "${rpmfusion_id}"; then
        printf 'Error: unexpected RPM Fusion bootstrap package: %s\n' \
            "${resolved_id}" >&2
        exit 65
    fi

    rpmkeys --import "${bootstrap_dir}/RPM-GPG-KEY-rpmfusion-free-fedora-2020"
    dnf install --assumeyes --setopt=localpkg_gpgcheck=True "${fedora[@]}" \
        "${bootstrap_dir}/rpmfusion-free-release-45.noarch.rpm"
    dnf install --assumeyes "${media_repos[@]}" --best aria2 ffmpeg
    dnf distro-sync --assumeyes "${media_repos[@]}" --best aria2 ffmpeg
)

media_identity_error() {
    # Preserve the verification status even when the log sink is closed.
    (printf 'Error: %s\n' "$1" >&2) || :
}

verify_media() {
    local tool path package nevra origin version reported
    for tool in ffmpeg ffprobe; do
        path=$(type -P "${tool}")
        package=$(rpm -qf --qf '%{NAME}' -- "${path}")
        if [[ ${package} != ffmpeg ]]; then
            media_identity_error "${tool} comes from RPM package ${package}, expected ffmpeg."
            return 65
        fi
        nevra=$(rpm -qf --qf '%{NEVRA}' -- "${path}")
        version=$(rpm -qf --qf '%{VERSION}' -- "${path}")
        origin=$(dnf repoquery --installed --queryformat '%{from_repo}' "${nevra}")
        case ${origin} in
            rpmfusion-free | rpmfusion-free-updates) ;;
            *)
                media_identity_error "unapproved origin for ${nevra}: ${origin}"
                return 65
                ;;
        esac
        reported=$("${path}" -version | awk 'NR == 1 { version=$3 } END { print version }')
        case ${reported} in
            "${version}" | "${version}"-* | "${version}"+* | "${version}"~*) ;;
            *)
                media_identity_error "${tool} reports ${reported}, RPM version is ${version}."
                return 65
                ;;
        esac
        printf '%s: %s; RPM %s; repository %s\n' "${tool}" "${reported}" "${nevra}" "${origin}"
    done
}

main() {
    if (($# != 0)); then
        printf 'Usage: scripts/ci-fedora-media.sh\n' >&2
        return 64
    fi

    provision_media
    verify_media
}

main "$@"
