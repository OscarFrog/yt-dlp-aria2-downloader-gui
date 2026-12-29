#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/package-user-cleanup-integration.sh
# Purpose     : Validate safe cleanup of package-owned per-user data.
# ==============================================================================

set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
PROJECT_DIR=$(cd -- "${SCRIPT_DIR}/.." && pwd -P)
readonly SCRIPT_DIR PROJECT_DIR
readonly HELPER="${PROJECT_DIR}/packaging/package-user-cleanup.sh"
readonly APP_ID='yt-dlp-aria2-downloader'
readonly SENTINEL='.package-runtime-owner-v1'
readonly MARKER='.package-runtime-data-home-v1'

root=''

# Resolve the assertion library relative to this test script.
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/assert.sh
source "${SCRIPT_DIR}/lib/assert.sh"

cleanup() {
    if [[ -n ${root} ]]; then
        rm -rf -- "${root}" || true
    fi
}

# Assign the terminal entry's device, inode and mode to the caller's variable.
# Only ENOENT establishes absence. A dangling link still occupies the name.
cleanup_test_path_identity() {
    local output_name=$1 path=$2 observed=''
    observed=$(
        python3 -IB - "${path}" <<'PY_CLEANUP_IDENTITY'
import os
import sys

try:
    entry = os.lstat(sys.argv[1])
except FileNotFoundError:
    print('absent')
except OSError:
    raise SystemExit(2) from None
else:
    print(f'{entry.st_dev}:{entry.st_ino}:{entry.st_mode}')
PY_CLEANUP_IDENTITY
    ) || test_error 'Cannot inspect the cleanup fixture entry.'
    [[ ${observed} == absent || ${observed} =~ ^[0123456789]+:[0123456789]+:[0123456789]+$ ]] \
        || test_error 'Invalid cleanup fixture identity.'
    printf -v "${output_name}" '%s' "${observed}"
}

assert_absent() {
    local path=$1 identity=''
    cleanup_test_path_identity identity "${path}"
    [[ ${identity} == absent ]] || fail "path should have been removed: ${path}"
}

assert_present() {
    local path=$1
    [[ -e ${path} || -L ${path} ]] \
        || fail "path should have been preserved: ${path}"
}

write_valid_sentinel() {
    local base=$1
    local home=$2
    local sentinel="${base}/${APP_ID}/${SENTINEL}"

    mkdir -p -- "${base}/${APP_ID}"
    chmod 700 -- "${base}/${APP_ID}"
    printf 'app=%s\nuid=%s\nhome=%s\ndata=%s\n' \
        "${APP_ID}" "${EUID}" "${home}" "${base}" >"${sentinel}"
    chmod 600 -- "${sentinel}"
}

write_historical_portable_desktop() {
    local desktop_path=$1
    local exec_path=$2
    local icon_name=$3
    local comment_schema=$4

    mkdir -p -- "${desktop_path%/*}"
    {
        printf '%s\n' \
            '[Desktop Entry]' \
            'Type=Application' \
            'Version=1.0' \
            'Name=yt-dlp aria2 downloader'
        case ${comment_schema} in
            french)
                printf '%s\n' \
                    'Comment=Télécharger une vidéo ou extraire une piste audio'
                ;;
            english)
                printf '%s\n' \
                    'Comment=Download a video or extract an audio track'
                ;;
            bilingual)
                printf '%s\n' \
                    'Comment=Download a video or extract an audio track' \
                    'Comment[fr]=Télécharger une vidéo ou extraire une piste audio'
                ;;
            *) fail "unknown historical desktop comment schema: ${comment_schema}" ;;
        esac
        printf '%s\n' \
            "Exec=\"${exec_path}\"" \
            "Icon=${icon_name}" \
            'Terminal=false' \
            'Categories=AudioVideo;' \
            'StartupNotify=true'
    } >"${desktop_path}"
    chmod 644 -- "${desktop_path}"
}

write_portable_desktop() {
    local desktop_path=$1
    local data_home=$2
    local icon_name=$3

    write_historical_portable_desktop \
        "${desktop_path}" "${data_home}/${APP_ID}/launch" \
        "${icon_name}" bilingual
}

build_direct_target_with_byte_length() {
    local output_variable=$1
    local home=$2
    local target_length=$3
    local suffix='/download-video-gui.sh'
    local padding_length=0
    local padding=''
    local target=''
    local LC_ALL=C

    padding_length=$((target_length - ${#home} - 1 - ${#suffix}))
    ((padding_length > 0)) \
        || fail "unable to build a ${target_length}-byte target below: ${home}"
    printf -v padding '%*s' "${padding_length}" ''
    padding=${padding// /x}
    target="${home}/${padding}${suffix}"
    ((${#target} == target_length)) \
        || fail "direct target has ${#target} bytes instead of ${target_length}"
    printf -v "${output_variable}" '%s' "${target}"
}

require_cleanup_test_environment() {
    local command_name=''

    for command_name in \
        bash chmod cmp cp grep ln mkdir mktemp python3 readlink rm sed stat touch; do
        require_test_command "${command_name}"
    done
    [[ -x ${HELPER} ]] || fail "cleanup helper is not executable: ${HELPER}"
}

# Close the only reader before exec so a broken pipe is deterministic.
check_cleanup_broken_pipe() {
    python3 -IB - "${HELPER}" "$@" <<'PY_CLEANUP_PIPE'
import os
import subprocess
import sys

helper, channel, mode, home, expected = sys.argv[1:]
if channel not in ("stdout", "stderr"):
    raise SystemExit("unknown cleanup channel")
reader, writer = os.pipe()
try:
    os.close(reader)
    child = subprocess.run(
        ["bash", helper, mode, home], stdin=subprocess.DEVNULL,
        stdout=writer if channel == "stdout" else subprocess.PIPE,
        stderr=writer if channel == "stderr" else subprocess.PIPE,
        timeout=15, check=False,
    )
finally:
    os.close(writer)
if child.returncode != int(expected):
    raise SystemExit(f"{mode} on broken {channel}: got {child.returncode}, expected {expected}")
if (channel == "stderr" and (b"Warning:" in child.stdout or b"\x1b" in child.stdout)) or (
    channel == "stdout" and b"\x1b" in child.stderr
):
    raise SystemExit("invalid cleanup diagnostic on the surviving channel")
PY_CLEANUP_PIPE
}

test_legacy_portable_launcher_migration() {
    local home="${root}/home-launcher-migration"
    local data_home="${home}/.local/share"
    local desktop_path="${data_home}/applications/${APP_ID}.desktop"
    local launcher_dir="${data_home}/${APP_ID}"
    local launcher_target="${home}/portable-gui.sh"
    local retained_target=''

    mkdir -p -- "${launcher_dir}"
    printf '%s\n' '#!/usr/bin/env bash' 'exit 0' >"${launcher_target}"
    chmod 755 -- "${launcher_target}"
    ln -s -- "${launcher_target}" "${launcher_dir}/launch"
    write_portable_desktop \
        "${desktop_path}" "${data_home}" video-x-generic

    assert_status_split 0 'legacy launcher migration completes' \
        bash "${HELPER}" --user-home-migrate-launcher "${home}"
    assert_equals "Removed obsolete launcher override: ${desktop_path}" \
        "${ASSERT_STDOUT}" 'migration announcement on stdout'
    assert_equals '' "${ASSERT_STDERR}" 'no warning on an exact legacy match'
    assert_absent "${desktop_path}"
    write_portable_desktop \
        "${desktop_path}" "${data_home}" video-x-generic
    assert_status_split 0 'migration with a trailing HOME separator' \
        bash "${HELPER}" --user-home-migrate-launcher "${home}/"
    assert_absent "${desktop_path}"
    assert_equals "Removed obsolete launcher override: ${desktop_path}" \
        "${ASSERT_STDOUT}" 'canonical migration announcement'
    assert_equals '' "${ASSERT_STDERR}" 'no warning with a trailing separator'
    ln -s -- "${home}" "${home}-alias"
    write_portable_desktop \
        "${desktop_path}" "${home}-alias/.local/share" video-x-generic
    assert_status_split 0 'migration rejects a linked HOME with a trailing slash' \
        bash "${HELPER}" --user-home-migrate-launcher "${home}-alias/"
    assert_equals "Warning: refusing launcher migration through a symbolic-link HOME: ${home}-alias" \
        "${ASSERT_STDERR}" 'migration checks the normalized HOME itself'
    assert_equals '' "${ASSERT_STDOUT}" 'no migration through a linked HOME'
    assert_present "${desktop_path}"
    write_portable_desktop \
        "${desktop_path}" "${data_home}" video-x-generic
    check_cleanup_broken_pipe stdout --user-home-migrate-launcher "${home}" 0
    assert_absent "${desktop_path}"
    assert_present "${launcher_dir}/launch"
    assert_present "${launcher_target}"
    retained_target=$(readlink -- "${launcher_dir}/launch")
    assert_equals "${launcher_target}" "${retained_target}" \
        'legacy launcher migration preserves the portable target link'
}

test_historical_direct_launcher_migration() {
    local schema=''
    local home=''
    local data_home=''
    local desktop_path=''
    local direct_target=''
    local desktop_size=''

    for schema in french english bilingual; do
        home="${root}/home-direct-${schema}"
        data_home="${home}/.local/share"
        desktop_path="${data_home}/applications/${APP_ID}.desktop"
        if [[ ${schema} == french ]]; then
            # The French-only schema contributes 221 bytes outside its Exec
            # target, so an 81-byte path recreates the reported 302-byte file.
            build_direct_target_with_byte_length direct_target "${home}" 81
        else
            direct_target="${home}/source-${schema}/download-video-gui.sh"
        fi
        write_historical_portable_desktop \
            "${desktop_path}" "${direct_target}" \
            video-x-generic "${schema}"

        if [[ ${schema} == french ]]; then
            desktop_size=$(stat -c '%s' -- "${desktop_path}")
            assert_equals 302 "${desktop_size}" \
                'French direct-Exec historical desktop fixture size'
        fi

        env BASHOPTS=nocasematch bash "${HELPER}" --user-home-migrate-launcher "${home}"
        assert_absent "${desktop_path}"
    done
}

test_direct_launcher_migration_rejects_ambiguous_exec() {
    local case_name=''
    local home=''
    local desktop_path=''
    local direct_target=''

    for case_name in wrong-basename noncanonical escaped-metacharacter wrong-case; do
        home="${root}/home-ambiguous-direct-${case_name}"
        desktop_path="${home}/.local/share/applications/${APP_ID}.desktop"
        case ${case_name} in
            wrong-basename)
                direct_target="${home}/source/not-the-gui.sh"
                ;;
            wrong-case)
                direct_target="${home}/source/DOWNLOAD-VIDEO-GUI.SH"
                ;;
            noncanonical)
                direct_target="${home}/source/../download-video-gui.sh"
                ;;
            escaped-metacharacter)
                direct_target="${home}/source%%unsafe/download-video-gui.sh"
                ;;
            *) fail "unknown ambiguous direct-Exec case: ${case_name}" ;;
        esac
        write_historical_portable_desktop \
            "${desktop_path}" "${direct_target}" video-x-generic french

        env BASHOPTS=nocasematch bash "${HELPER}" --user-home-migrate-launcher "${home}"
        assert_present "${desktop_path}"
    done
}

test_launcher_migration_preserves_nonlegacy_candidates() {
    local current_home="${root}/home-current-launcher"
    local current_data="${current_home}/.local/share"
    local current_desktop="${current_data}/applications/${APP_ID}.desktop"
    local modified_home="${root}/home-modified-launcher"
    local modified_data="${modified_home}/.local/share"
    local modified_desktop="${modified_data}/applications/${APP_ID}.desktop"
    local modified_pin="${root}/modified-desktop.pin"
    local saved_contents="${root}/modified-desktop.contents"
    local before='' after='' status=0
    local mode_home="${root}/home-mode-modified-launcher"
    local mode_data="${mode_home}/.local/share"
    local mode_desktop="${mode_data}/applications/${APP_ID}.desktop"
    local symlink_home="${root}/home-symlink-launcher"
    local symlink_data="${symlink_home}/.local/share"
    local symlink_desktop="${symlink_data}/applications/${APP_ID}.desktop"
    local symlink_target="${root}/symlink-launcher-target.desktop"
    local directory_home="${root}/home-directory-launcher"
    local directory_desktop="${directory_home}/.local/share/applications/${APP_ID}.desktop"
    local outside_home="${root}/home-outside-direct-launcher"
    local outside_data="${outside_home}/.local/share"
    local outside_desktop="${outside_data}/applications/${APP_ID}.desktop"
    local outside_target="${root}/outside-source/download-video-gui.sh"
    local fault='' failed_home='' failed_data='' failed_desktop='' receipt=''
    local source_copy="${root}/migration-source.sh"

    write_portable_desktop \
        "${current_desktop}" "${current_data}" "${APP_ID}"
    bash "${HELPER}" --user-home-migrate-launcher "${current_home}"
    assert_present "${current_desktop}"

    write_portable_desktop \
        "${modified_desktop}" "${modified_data}" video-x-generic
    printf '%s\n' 'X-User-Modified=true' >>"${modified_desktop}"
    # Keep the original inode alive and save its bytes independently before
    # migration. Both fixture references live outside the home under test.
    ln -PT -- "${modified_desktop}" "${modified_pin}" \
        || test_error 'Cannot pin the modified desktop fixture.'
    cp -T -- "${modified_pin}" "${saved_contents}" \
        || test_error 'Cannot save the modified desktop fixture.'
    cleanup_test_path_identity before "${modified_pin}"
    [[ ${before} != absent ]] || test_error 'Pinned desktop entry disappeared.'
    bash "${HELPER}" --user-home-migrate-launcher "${modified_home}"
    cleanup_test_path_identity after "${modified_desktop}"
    [[ ${before} == "${after}" ]] || fail 'Migration replaced or changed the modified desktop entry.'
    cmp -s -- "${modified_pin}" "${saved_contents}" || status=$?
    case ${status} in
        0) ;;
        1) fail 'Migration changed the modified desktop contents.' ;;
        *) test_error "Cannot compare the modified desktop contents (status ${status})." ;;
    esac

    write_portable_desktop \
        "${mode_desktop}" "${mode_data}" video-x-generic
    chmod 600 -- "${mode_desktop}"
    bash "${HELPER}" --user-home-migrate-launcher "${mode_home}"
    assert_present "${mode_desktop}"

    write_portable_desktop \
        "${symlink_target}" "${symlink_data}" video-x-generic
    mkdir -p -- "${symlink_desktop%/*}"
    ln -s -- "${symlink_target}" "${symlink_desktop}"
    bash "${HELPER}" --user-home-migrate-launcher "${symlink_home}"
    assert_present "${symlink_desktop}"
    assert_present "${symlink_target}"

    mkdir -p -- "${directory_desktop}/keep"
    touch -- "${directory_desktop}/keep/value"
    bash "${HELPER}" --user-home-migrate-launcher "${directory_home}"
    assert_present "${directory_desktop}/keep/value"

    write_historical_portable_desktop \
        "${outside_desktop}" "${outside_target}" video-x-generic french
    bash "${HELPER}" --user-home-migrate-launcher "${outside_home}"
    assert_present "${outside_desktop}"

    sed '$d' "${HELPER}" >"${source_copy}"
    for fault in writer assignment fallback compare; do
        failed_home="${root}/home-${fault}"
        failed_data="${failed_home}/.local/share"
        failed_desktop="${failed_data}/applications/${APP_ID}.desktop"
        receipt="${root}/${fault}.receipt"
        if [[ ${fault} == fallback || ${fault} == compare ]]; then
            write_historical_portable_desktop \
                "${failed_desktop}" "${failed_home}/source/download-video-gui.sh" \
                video-x-generic english
        else
            write_portable_desktop "${failed_desktop}" "${failed_data}" video-x-generic
        fi
        if [[ ${fault} == assignment ]]; then
            sed -i 's/^Exec=.*/Exec=/' "${failed_desktop}"
            grep -Fxq 'Exec=' "${failed_desktop}" || test_error 'Missing empty Exec fixture.'
        fi
        ln -PT -- "${failed_desktop}" "${receipt}.pin"
        cp -T -- "${failed_desktop}" "${receipt}.bytes"
        printf '%s\n' "${fault}" >"${receipt}.expected"

        # shellcheck disable=SC2016 # Inject only in the isolated helper shell.
        assert_status_split 0 "migration skips an unverified reference (${fault})" \
            bash -c '
                source "$1" || exit 78
                fault=$2
                receipt=$3
                printf() {
                    if [[ $fault == assignment && ${1-} == -v && ${2-} == stable_desktop_exec ]]; then
                        builtin printf "%s\n" assignment >>"$receipt" || return 75
                        return 74
                    fi
                    if [[ ( $fault == writer || $fault == fallback ) && ! -e $receipt && ${*: -1} == StartupNotify=true ]]; then
                        builtin printf "$@" || return 75
                        builtin printf "%s\n" "$fault" >>"$receipt" || return 75
                        return 74
                    fi
                    builtin printf "$@"
                }
                cmp() {
                    if [[ $fault == compare && ! -e $receipt ]]; then
                        local result=0
                        command cmp "$@" || result=$?
                        [[ $result == 1 ]] || return 78
                        builtin printf "%s\n" compare >>"$receipt" || return 75
                        return 2
                    fi
                    command cmp "$@"
                }
                migrate_legacy_portable_launcher "$4"
            ' bash "${source_copy}" "${fault}" "${receipt}" "${failed_home}"
        cmp -s -- "${receipt}.expected" "${receipt}" || fail "Missing or repeated ${fault} injection."
        [[ ! -L ${failed_desktop} && ${failed_desktop} -ef ${receipt}.pin ]] \
            || fail "Migration lost the desktop entry after ${fault} failure."
        cmp -s -- "${failed_desktop}" "${receipt}.bytes" \
            || fail "Migration altered the desktop contents after ${fault} failure."
    done
}

initialize_cleanup_test_workspace() {
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    root=$(mktemp -d)
    readonly root
}

test_valid_custom_xdg_cleanup() {
    local home="${root}/home-valid"
    local default_data="${home}/.local/share"
    local custom_data="${root}/custom-valid"
    local app_root="${default_data}/${APP_ID}"
    local marker="${app_root}/${MARKER}"
    local removed=''

    mkdir -p \
        "${default_data}/${APP_ID}/runtime/default-probe" \
        "${default_data}/yt-dlp-aria2-downloader-gui" \
        "${default_data}/applications" \
        "${default_data}/icons/hicolor/scalable/apps" \
        "${home}/.config/yt-dlp-aria2-downloader-gui" \
        "${home}/.config/autostart" \
        "${home}/.local/state/yt-dlp-aria2-downloader-gui" \
        "${home}/.cache/yt-dlp-aria2-downloader-gui" \
        "${custom_data}/${APP_ID}/runtime/custom-probe" \
        "${custom_data}/yt-dlp-aria2-downloader-gui"
    touch \
        "${default_data}/applications/yt-dlp-aria2-downloader-gui.desktop" \
        "${default_data}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader-gui.svg" \
        "${default_data}/icons/hicolor/scalable/apps/${APP_ID}.svg" \
        "${home}/.config/autostart/yt-dlp-aria2-downloader-gui.desktop" \
        "${home}/yt-dlp-aria2-downloader-gui-NOTES.txt"
    printf '%s\n' "${custom_data}" >"${marker}"
    chmod 600 -- "${marker}"
    write_valid_sentinel "${custom_data}" "${home}"
    ln -s -- "${PROJECT_DIR}/src/download-video-gui.sh" "${app_root}/launch"
    write_portable_desktop \
        "${default_data}/applications/${APP_ID}.desktop" \
        "${default_data}" video-x-generic

    bash "${HELPER}" --user-home "${home}"

    for removed in \
        "${default_data}/${APP_ID}/runtime" \
        "${default_data}/yt-dlp-aria2-downloader-gui" \
        "${default_data}/applications/yt-dlp-aria2-downloader-gui.desktop" \
        "${default_data}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader-gui.svg" \
        "${home}/.config/yt-dlp-aria2-downloader-gui" \
        "${home}/.config/autostart/yt-dlp-aria2-downloader-gui.desktop" \
        "${home}/.local/state/yt-dlp-aria2-downloader-gui" \
        "${home}/.cache/yt-dlp-aria2-downloader-gui" \
        "${custom_data}/${APP_ID}/runtime" \
        "${custom_data}/yt-dlp-aria2-downloader-gui" \
        "${custom_data}/${APP_ID}/${SENTINEL}" \
        "${marker}"; do
        assert_absent "${removed}"
    done
    [[ -L ${app_root}/launch ]] \
        || fail 'portable launch link was removed unexpectedly'
    assert_present "${default_data}/applications/${APP_ID}.desktop"
    assert_present \
        "${default_data}/icons/hicolor/scalable/apps/${APP_ID}.svg"
    [[ -f ${home}/yt-dlp-aria2-downloader-gui-NOTES.txt ]] \
        || fail 'similarly named unrelated file was removed unexpectedly'

    mkdir -p -- "${app_root}/runtime/another-probe"
    assert_status_split 0 'cleanup with a trailing HOME separator' \
        bash "${HELPER}" --user-home "${home}/"
    assert_absent "${app_root}/runtime"
    assert_present "${app_root}/launch"
    assert_present "${home}/yt-dlp-aria2-downloader-gui-NOTES.txt"

    # A direct user invocation can inherit options that the RPM worker clears.
    local icons="${default_data}/icons/hicolor/scalable/apps"
    local hidden="${default_data}/icons/hicolor/.cache/apps/yt-dlp-aria2-downloader-gui.svg"
    mkdir -p -- "${hidden%/*}"
    touch -- "${hidden}"
    touch -- "${icons}/yt-dlp-aria2-downloader-gui.svg" "${icons}/YT-DLP-ARIA2-DOWNLOADER-GUI.svg"
    env SHELLOPTS=noglob BASHOPTS=nocaseglob:failglob:dotglob bash "${HELPER}" --user-home "${home}"
    assert_absent "${icons}/yt-dlp-aria2-downloader-gui.svg"
    assert_present "${icons}/YT-DLP-ARIA2-DOWNLOADER-GUI.svg"
    assert_present "${hidden}"
    touch -- "${icons}/yt-dlp-aria2-downloader-gui.svg"
    env GLOBIGNORE='*.svg' bash "${HELPER}" --user-home "${home}"
    assert_absent "${icons}/yt-dlp-aria2-downloader-gui.svg"
    assert_present "${hidden}"
}

test_forged_marker_preservation() {
    local home="${root}/home-forged-marker"
    local default_data="${home}/.local/share"
    local marker="${default_data}/${APP_ID}/${MARKER}"
    local foreign_data="${root}/foreign-data"

    mkdir -p \
        "${default_data}/${APP_ID}/runtime/default" \
        "${foreign_data}/${APP_ID}/runtime/valuable"
    touch "${foreign_data}/${APP_ID}/runtime/valuable/keep"
    printf '%s\n' "${foreign_data}" >"${marker}"
    chmod 600 -- "${marker}"

    bash "${HELPER}" --user-home "${home}"
    assert_absent "${default_data}/${APP_ID}/runtime"
    assert_present "${foreign_data}/${APP_ID}/runtime/valuable/keep"
}

test_default_data_alias_diagnostic() {
    local home="${root}/home-data-alias"
    local physical="${root}/data-alias"
    local marker="${physical}/${APP_ID}/${MARKER}"
    local traced="${root}/cleanup-alias.sh"
    local visits="${root}/alias-visits"

    mkdir -p -- "${home}/.local" "${physical}/${APP_ID}/runtime/default"
    ln -s -- "${physical}" "${home}/.local/share"
    printf '%s\n' original >"${physical}/independent.txt"
    printf '%s\n' "${physical}" >"${marker}"
    chmod 600 -- "${marker}"
    # A second visit can be silent once the first has removed the runtime.
    # shellcheck disable=SC2016 # Record the argument in the helper, not the test.
    sed '/^cleanup_registered_data_home() {$/a\    printf "%s\\n" "${1}" >&3 || exit 91' "${HELPER}" >"${traced}"
    assert_status_split 0 'a second name for the default data directory' \
        bash "${traced}" --user-home "${home}" 3>"${visits}"
    assert_file_text_lf "${visits}" "${home}/.local/share" \
        'cleanup visits only the default directory and visits it once' \
        'could not compare cleanup visits'
    assert_text_contains "${ASSERT_STDERR}" \
        'already covered by the default data directory' \
        'an alias of the default directory is handled there'
    assert_text_not_contains "${ASSERT_STDERR}" "preserving: ${physical}" \
        'cleanup must not promise to preserve the default runtime'
    assert_absent "${physical}/${APP_ID}/runtime"
    assert_absent "${marker}"
    assert_link_target "${home}/.local/share" "${physical}" 'default data alias'
    assert_file_text_lf "${physical}/independent.txt" original \
        'independent file changed' 'cannot compare independent file'
}

test_owned_default_data_alias() {
    local home="${root}/home-owned-alias"
    local physical="${root}/owned-alias"
    local marker="${physical}/${APP_ID}/${MARKER}"

    mkdir -p -- "${home}/.local" "${physical}/${APP_ID}/runtime/default"
    ln -s -- "${physical}" "${home}/.local/share"
    printf '%s\n' original >"${physical}/independent.txt"
    printf '%s\n' "${physical}" >"${marker}"
    chmod 600 -- "${marker}"
    write_valid_sentinel "${physical}" "${home}"

    # Both names are eligible. Check the final state independently of visit count.
    assert_status_split 0 'a verified alias of the default data directory' \
        bash "${HELPER}" --user-home "${home}"
    assert_equals '' "${ASSERT_STDERR}" 'no warning for a verified default data alias'
    assert_absent "${physical}/${APP_ID}/runtime"
    assert_absent "${physical}/${APP_ID}/${SENTINEL}"
    assert_absent "${marker}"
    assert_link_target "${home}/.local/share" "${physical}" 'verified default data alias'
    assert_file_text_lf "${physical}/independent.txt" original \
        'independent file changed' 'cannot compare independent file'
}

test_multiline_marker_rejection() {
    local home="${root}/home-multiline"
    local default_data="${home}/.local/share"
    local marker="${default_data}/${APP_ID}/${MARKER}"
    local custom_data="${root}/custom-multiline"
    local sentinel="${custom_data}/${APP_ID}/${SENTINEL}"

    mkdir -p \
        "${default_data}/${APP_ID}" \
        "${custom_data}/${APP_ID}/runtime/valuable"
    touch "${custom_data}/${APP_ID}/runtime/valuable/keep"
    write_valid_sentinel "${custom_data}" "${home}"
    printf '%s\n%s\n' \
        "${custom_data}" "${root}/unexpected-second-line" >"${marker}"
    chmod 600 -- "${marker}"

    bash "${HELPER}" --user-home "${home}"
    assert_present "${custom_data}/${APP_ID}/runtime/valuable/keep"
    assert_absent "${marker}"

    # A NUL can hide a suffix from the Bash variable while the preceding
    # bytes still name a genuine registered runtime.
    mkdir -p -- "${default_data}/${APP_ID}"
    printf '%s\0foreign\n' "${custom_data}" >"${marker}"
    chmod 600 -- "${marker}"
    assert_status_split 0 'binary marker does not authorize removal' \
        bash "${HELPER}" --user-home "${home}"
    assert_text_contains "${ASSERT_STDERR}" \
        "ignoring invalid or multi-line runtime location marker: ${marker}" \
        'binary marker rejected before resolving custom data'
    assert_absent "${marker}"
    assert_present "${custom_data}/${APP_ID}/runtime/valuable/keep"

    mkdir -p -- "${default_data}/${APP_ID}"
    printf '%s\n' "${custom_data}" >"${marker}"
    chmod 600 -- "${marker}"
    printf 'app=%s\nuid=%s\0foreign\nhome=%s\ndata=%s\n' \
        "${APP_ID}" "${EUID}" "${home}" "${custom_data}" >"${sentinel}"
    assert_status_split 0 'binary sentinel does not authorize removal' \
        bash "${HELPER}" --user-home "${home}"
    assert_text_contains "${ASSERT_STDERR}" \
        "custom runtime marker lacks a matching ownership sentinel; preserving: ${custom_data}" \
        'valid marker requires a complete ownership record'
    assert_absent "${marker}"
    assert_present "${sentinel}"
    assert_present "${custom_data}/${APP_ID}/runtime/valuable/keep"
}

test_symlinked_sentinel_rejection() {
    local home="${root}/home-symlink-sentinel"
    local default_data="${home}/.local/share"
    local marker="${default_data}/${APP_ID}/${MARKER}"
    local custom_data="${root}/custom-symlink-sentinel"
    local external_sentinel="${root}/external-sentinel"

    mkdir -p \
        "${default_data}/${APP_ID}" \
        "${custom_data}/${APP_ID}/runtime/valuable"
    touch "${custom_data}/${APP_ID}/runtime/valuable/keep"
    printf 'app=%s\nuid=%s\nhome=%s\ndata=%s\n' \
        "${APP_ID}" "${EUID}" "${home}" "${custom_data}" \
        >"${external_sentinel}"
    chmod 600 -- "${external_sentinel}"
    ln -s -- "${external_sentinel}" \
        "${custom_data}/${APP_ID}/${SENTINEL}"
    printf '%s\n' "${custom_data}" >"${marker}"
    chmod 600 -- "${marker}"

    bash "${HELPER}" --user-home "${home}"
    assert_present "${custom_data}/${APP_ID}/runtime/valuable/keep"
}

test_terminal_runtime_symlink() {
    local home="${root}/home-terminal-symlink"
    local default_data="${home}/.local/share"
    local protected="${root}/protected-runtime-target"

    mkdir -p "${default_data}/${APP_ID}" "${protected}"
    touch "${protected}/keep"
    ln -s -- "${protected}" "${default_data}/${APP_ID}/runtime"

    bash "${HELPER}" --user-home "${home}"
    assert_absent "${default_data}/${APP_ID}/runtime"
    assert_present "${protected}/keep"
}

test_control_character_marker() {
    local home="${root}/home-control-marker"
    local channel=''
    local mode=''
    local probe_locale=''
    local control_root="${root}/control"$'\xc2\x85'"root"
    local default_data="${home}/.local/share"
    local marker="${default_data}/${APP_ID}/${MARKER}"
    local control_candidate="${root}/control"$'\033'"candidate"
    local capture=''
    local finding=''
    local control_status=0
    local read_status=0

    mkdir -p "${default_data}/${APP_ID}"
    printf '%s\n' "${control_candidate}" >"${marker}"
    chmod 600 -- "${marker}"

    capture=$(mktemp -d -- "${root}/marker-output.XXXXXXXX") \
        || test_error 'Cannot create private marker output capture.'
    {
        { bash "${HELPER}" --user-home "${home}" || control_status=$?; } \
            >"${capture}/stdout" 2>"${capture}/stderr"
    } 2>/dev/null || test_error 'Cannot open private marker output capture.'
    if ((control_status != 0)); then
        # Either captured stream can contain raw marker bytes on failure.
        printf 'FAIL: control-character marker cleanup returned %d.\n' \
            "${control_status}" >&2
    fi

    finding=$(
        python3 -IB - "${capture}/stdout" "${capture}/stderr" "${marker}" 2>/dev/null <<'PY_MARKER_CHANNELS'
import os
import stat
import sys

warning = b"\nWarning: ignoring invalid or multi-line runtime location marker:"
expected = warning + b" " + os.fsencode(sys.argv[3]) + b"\n"
warned = [False, False]
escaped = False
incomplete = False
for index, needle in enumerate((warning, expected)):
    tail = b"\n"
    try:
        fd = os.open(sys.argv[index + 1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("not a regular capture")
            while block := os.read(fd, 65536):
                escaped |= b"\x1b" in block
                window = tail + block
                warned[index] |= needle in window
                tail = window[-(len(needle) - 1):]
        finally:
            os.close(fd)
    except OSError:
        incomplete = True
finding = "missing"
if escaped:
    finding = "escape"
elif warned[0]:
    finding = "stdout"
elif warned[1]:
    finding = "accepted"
print(finding)
sys.exit(2 if incomplete else 0)
PY_MARKER_CHANNELS
    ) || read_status=$?
    if ((read_status != 0)); then
        printf 'TEST ERROR: Cannot inspect captured marker output (status %d).\n' \
            "${read_status}" >&2
    fi
    ((control_status == 0)) || exit 65
    # A positive observation survives a failed read of the other stream.
    case ${finding} in
        escape) fail 'cleanup reflected an ESC control character from a marker into diagnostics' ;;
        stdout) fail 'cleanup wrote the invalid-marker warning to stdout' ;;
        *) ;;
    esac
    ((read_status == 0)) || exit 2
    case ${finding} in
        accepted) ;;
        missing) fail 'cleanup did not diagnose a control-character marker as invalid' ;;
        *) test_error 'Invalid marker output observation.' ;;
    esac

    assert_absent "${marker}"
    for channel in stderr stdout; do
        mkdir -p -- "${default_data}/${APP_ID}"
        printf '%s\n' "${control_candidate}" >"${marker}"
        chmod 600 -- "${marker}"
        check_cleanup_broken_pipe "${channel}" --user-home "${home}" 0
        assert_absent "${marker}"
        assert_absent "${default_data}/${APP_ID}"
    done
    for mode in --user-home --user-home-migrate-launcher; do
        assert_status_split 64 'relative HOME refused' bash "${HELPER}" "${mode}" relative
        assert_equals 'Warning: refusing invalid HOME: relative' \
            "${ASSERT_STDERR}" 'invalid HOME diagnostic on stderr'
        assert_equals '' "${ASSERT_STDOUT}" 'no announcement for invalid HOME'
        check_cleanup_broken_pipe stderr "${mode}" relative 64
        assert_status_split 64 'empty component refused before normalization' \
            bash "${HELPER}" "${mode}" "${home}//"
        assert_equals "Warning: refusing invalid HOME: ${home}//" "${ASSERT_STDERR}" \
            'double separator must not be repaired'
    done

    # Even matching ownership records cannot authorize a root containing U+0085.
    mkdir -p -- "${control_root}/${APP_ID}/runtime"
    touch -- "${control_root}/${APP_ID}/runtime/keep"
    write_valid_sentinel "${control_root}" "${home}"
    for probe_locale in C C.UTF-8; do
        mkdir -p -- "${default_data}/${APP_ID}"
        printf '%s\n' "${control_root}" >"${marker}"
        chmod 600 -- "${marker}"
        assert_status_split 0 'invalid root must not abort ordinary cleanup' \
            env LC_ALL="${probe_locale}" bash "${HELPER}" --user-home "${home}"
        assert_equals "Warning: ignoring invalid or multi-line runtime location marker: ${marker}" \
            "${ASSERT_STDERR}" 'reject the control character before using the custom root'
        assert_absent "${marker}"
        assert_present "${control_root}/${APP_ID}/runtime/keep"
        assert_present "${control_root}/${APP_ID}/${SENTINEL}"
    done
}

test_unavailable_home() {
    local library="${root}/cleanup-dispatch.sh"
    local home="${root}/owned home"
    local missing="${root}/does-not-exist"
    local mode='' expected=''
    local usage_status=0 usage_stdout=''

    assert_status_split 2 'missing HOME argument with inherited errexit' \
        env SHELLOPTS=errexit bash "${HELPER}" --user-home
    assert_text_contains "${ASSERT_STDERR}" '--user-home ABSOLUTE_HOME' 'cleanup usage on stderr'
    assert_equals '' "${ASSERT_STDOUT}" 'cleanup usage leaves stdout empty'
    usage_stdout=$(env SHELLOPTS=errexit bash "${HELPER}" --user-home 2>&-) || usage_status=$?
    assert_equals 2 "${usage_status}" 'closed stderr preserves the cleanup usage status'
    assert_equals '' "${usage_stdout}" 'closed stderr does not redirect usage to stdout'

    assert_status_split 0 'explicit missing HOME' bash "${HELPER}" --user-home "${missing}"
    assert_equals "Warning: HOME is unavailable or not mounted; skipping: ${missing}" \
        "${ASSERT_STDERR}" 'explicit requests still report missing homes'

    sed '$d' "${HELPER}" >"${library}"
    mkdir -- "${home}"
    ln -s -- loop "${root}/loop"
    for mode in --user-home --user-home-migrate-launcher; do
        # A missing HOME must finish at admission. A second availability
        # check inside a worker must never grant an unchecked late arrival.
        # shellcheck disable=SC2016 # Positional arguments belong to the child.
        assert_status_split 0 "${mode} skips before worker dispatch" bash -c '
            source "$1"
            cleanup_one_home() { exit 91; }
            migrate_launcher_one_home() { exit 92; }
            main "$2" "$3"
        ' bash "${library}" "${mode}" "${missing}"
        assert_equals "Warning: HOME is unavailable or not mounted; skipping: ${missing}" \
            "${ASSERT_STDERR}" 'missing directory finishes with one warning'
        # shellcheck disable=SC2016 # Positional arguments belong to the child.
        assert_status_split 77 "${mode} refuses an uncertain owner" bash -c '
            source "$1"
            stat() { return 1; }
            cleanup_one_home() { exit 93; }
            migrate_launcher_one_home() { exit 94; }
            main "$2" "$3"
        ' bash "${library}" "${mode}" "${home}"
        assert_equals "Warning: refusing ${mode} because the HOME owner could not be determined: ${home}" \
            "${ASSERT_STDERR}" 'lookup failure is distinct from a foreign owner'

        # The real dispatcher sees only private fixtures. Intercept the final
        # timeout so no account switch or actual home cleanup can occur.
        # shellcheck disable=SC2016 # Positional arguments belong to the child.
        assert_status_split 0 "enumerated HOME dispatch ${mode}" bash -c '
            source "$1"
            setpriv() { exit 82; }
            timeout() {
                [[ $1 == 30s ]] || exit 81
                printf "%s\n" "${@: -2}"
                return 124
            }
            run_as_user "${EUID}" 0 "$3" "$4" enumerated
            run_as_user "$((EUID == 0 ? 1 : 0))" 0 "$2" "$4" enumerated
            run_as_user "${EUID}" 0 "$2" "$4" enumerated
            run_as_user "${EUID}" 0 "$5" "$4" enumerated
            stat() { return 1; }
            run_as_user "${EUID}" 0 "$2" "$4" enumerated
        ' bash "${library}" "${home}" "${missing}" "${mode}" "${root}/loop/home"
        assert_equals "${mode}"$'\n'"${home}" "${ASSERT_STDOUT}" \
            'only the owned directory reached the worker, exactly once'
        expected="Warning: per-user operation failed or timed out for uid=${EUID} home=${home}; continuing"
        expected+=$'\n'"Warning: user home unavailable, skipping uid=${EUID}: ${root}/loop/home"
        expected+=$'\n'"Warning: cannot determine home owner, skipping uid=${EUID}: ${home}"
        assert_equals "${expected}" "${ASSERT_STDERR}" \
            'worker, traversal and owner lookup failures each warn'
    done
}

test_oversized_marker() {
    local home="${root}/home-oversized-marker"
    local default_data="${home}/.local/share"
    local marker="${default_data}/${APP_ID}/${MARKER}"
    local custom_data="${root}/custom-oversized-marker"
    local oversized_marker=''

    mkdir -p \
        "${default_data}/${APP_ID}" \
        "${custom_data}/${APP_ID}/runtime/valuable"
    touch "${custom_data}/${APP_ID}/runtime/valuable/keep"
    printf -v oversized_marker '%*s' 5000 ''
    # A syntactically valid absolute marker distinguishes the size refusal
    # from ordinary path rejection when the producer exceeds the byte limit.
    oversized_marker="${custom_data}/${oversized_marker// /x}"
    printf '%s\n' "${oversized_marker}" >"${marker}"
    chmod 600 -- "${marker}"

    assert_status_split 0 'oversized marker cleanup completes' \
        bash "${HELPER}" --user-home "${home}"
    assert_text_contains "${ASSERT_STDERR}" \
        "ignoring invalid or multi-line runtime location marker: ${marker}" \
        'oversized marker is rejected before its path is admitted'
    assert_text_not_contains "${ASSERT_STDERR}" "${oversized_marker}" \
        'oversized marker contents are excluded from diagnostics'
    assert_present "${custom_data}/${APP_ID}/runtime/valuable/keep"
}

test_numeric_identity_bounds() {
    local cleanup_source_copy="${root}/package-user-cleanup-source-only.sh"
    local invalid_home="${root}/invalid-numeric-id-home"
    local invalid_output=''
    local invalid_status=0

    sed '$d' "${HELPER}" >"${cleanup_source_copy}"
    chmod 0600 -- "${cleanup_source_copy}"
    mkdir -p -- "${invalid_home}/.local/share/${APP_ID}/runtime/valuable"
    touch -- "${invalid_home}/.local/share/${APP_ID}/runtime/valuable/keep"

    invalid_output=$(
        bash -c '
            set -euo pipefail
            source "$1"
            run_as_user 18446744073709551616 0 "$2"
        ' bash "${cleanup_source_copy}" "${invalid_home}" 2>&1
    ) || invalid_status=$?
    assert_equals 0 "${invalid_status}" \
        'overflowing numeric identity is skipped without aborting package cleanup'
    assert_text_contains "${invalid_output}" \
        'refusing invalid numeric uid/gid' \
        'overflowing numeric identity diagnostic'
    assert_present \
        "${invalid_home}/.local/share/${APP_ID}/runtime/valuable/keep"

    # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
    assert_status 0 'maximum Linux UID/GID is accepted without arithmetic' \
        bash -c '
            set -euo pipefail
            source "$1"
            normalized=""
            normalize_linux_id normalized 0004294967294
            [[ ${normalized} == 4294967294 ]]
            ! normalize_linux_id normalized 4294967295
        ' bash "${cleanup_source_copy}"
}

test_launcher_migration_account_selection() {
    local cleanup_source_copy="${root}/package-user-enumeration-source-only.sh"
    local account_copy="${root}/synthetic-account-sources.sh"
    local fixture_root="${root}/account-selection"
    local fault=''
    local injection=''
    local helper_mode=''
    local expected=''

    sed '$d' "${HELPER}" >"${cleanup_source_copy}"
    chmod 0600 -- "${cleanup_source_copy}"

    # Keep both the local source and NSS under fixture control. Preserve the
    # literal /etc/passwd in the diagnostic and check both substitution sites.
    sed -e 's| -r /etc/passwd | -r /dev/stdin |' -e 's|</etc/passwd|</dev/stdin|' \
        "${cleanup_source_copy}" >"${account_copy}"
    assert_file_contains "${account_copy}" ' -r /dev/stdin ' 'local account readability probe'
    assert_file_contains "${account_copy}" '</dev/stdin' 'local account input redirection'

    # A readable but empty local source plus an empty NSS result must not
    # suppress the diagnostic. Never dispatch a real account in this fixture.
    # shellcheck disable=SC2016 # Positional arguments belong to the child.
    assert_status_split 0 'no account records' bash -c '
        source "$1"
        getent() { return 0; }
        timeout() { shift; "$@"; }
        run_as_user() { exit 95; }
        enumerate_users </dev/null
    ' bash "${account_copy}"
    assert_equals 'Warning: unable to enumerate users from /etc/passwd or getent; skipping all-user cleanup' \
        "${ASSERT_STDERR}" 'lack of account records is reported'

    # A failed enumeration can produce a complete-looking record first.
    # Neither a timeout nor a command failure should silence the local source.
    for helper_mode in --user-home --user-home-migrate-launcher; do
        for fault in 2 124; do
            # shellcheck disable=SC2016 # Arguments belong to the isolated helper.
            assert_status_split 0 "failed account enumeration (${helper_mode}, ${fault})" bash -c '
                source "$1" || exit 78
                fault=$2
                mode=$3
                getent() {
                    printf "%s\n" "partial:x:1002:1012::/sample/partial:/bin/bash"
                    return "$fault"
                }
                timeout() {
                    [[ $# == 3 && $1 == 8s && $2 == getent && $3 == passwd ]] || exit 91
                    shift
                    "$@"
                }
                run_as_user() {
                    [[ $# == 5 && $4 == "$mode" && $5 == enumerated ]] || exit 92
                    printf "%s:%s:%s\n" "$1" "$2" "$3"
                }
                enumerate_users "$mode" <<<"local:x:1001:1011::/sample/local:/bin/bash"
            ' bash "${account_copy}" "${fault}" "${helper_mode}"
            assert_equals '1001:1011:/sample/local' "${ASSERT_STDOUT}" 'only the local record is used'
            assert_equals 'Warning: getent account enumeration failed or timed out' \
                "${ASSERT_STDERR}" 'the failed account source is reported once'
        done
    done

    # A failed line read can leave a service record ending just after HOME:.
    # A failed field split can leave all seven assignments looking valid.
    # Observe the injection and every dispatch, including the independent source.
    for fault in none passwd nss split short local-eof nss-eof no-lf; do
        # shellcheck disable=SC2016 # Inject only in the isolated helper shell.
        assert_status_split 0 "account read status (${fault})" bash -c '
            set +e
            source "$1" || exit 78
            fixture_root=$2
            fault=$3
            observed=none
            local_row="ordinary:x:1001:1011::${fixture_root}/ordinary:/bin/bash"
            nss_row="empty-shell:x:1002:1012::${fixture_root}/empty:"
            service="service:x:2100:2100::${fixture_root}/service:/sbin/nologin"
            prefix="prior:x:1003:1013::${fixture_root}/prior:/bin/bash"
            suffix="later:x:1004:1014::${fixture_root}/later:/bin/bash"
            case ${fault} in
                passwd) local_row=${service} ;;
                nss) nss_row=${service} ;;
                local-eof) printf -v local_row "%s\n%s\n%s" "$prefix" "$service" "$suffix" ;;
                nss-eof) printf -v nss_row "%s\n%s\n%s" "$prefix" "$service" "$suffix" ;;
                short) local_row=${local_row%:*} ;;
                none | split | no-lf) ;;
                *) exit 96 ;;
            esac

            getent() {
                [[ $# == 1 && $1 == passwd ]] || return 2
                printf "%s\n" "${nss_row}"
            }
            timeout() { shift; "$@"; }
            read() {
                builtin read "$@" || return $?
                if [[ ${fault} == split ]]; then
                    [[ ${IFS} == : && $# == 8 && $1 == -r &&
                        ${!4} == 1001 && ${!5} == 1011 &&
                        ${!7} == "${fixture_root}/ordinary" && ${!8} == /bin/bash ]] || return 0
                else
                    [[ -z ${IFS} && $# == 2 && $1 == -r && ${!2} == "${service}" ]] || return 0
                    printf -v "$2" "%s:" "${service%:*}" || exit 92
                fi
                [[ ${observed} == none ]] || exit 93
                observed=${fault}
                if [[ $fault == *-eof ]]; then return 1; fi
                return 74
            }
            run_as_user() {
                [[ $# == 5 && $4 == --user-home-migrate-launcher && $5 == enumerated ]] || exit 94
                printf "%s:%s:%s\n" "$1" "$2" "$3" || exit 95
            }

            if [[ $fault == no-lf ]]; then
                printf "%s" "$local_row" >"$1.nonl" || exit 97
            else
                printf "%s\n" "$local_row" >"$1.nonl" || exit 98
            fi
            enumerate_users --user-home-migrate-launcher <"$1.nonl" || exit $?
            printf "observed %s\n" "${observed}"
        ' bash "${account_copy}" "${fixture_root}" "${fault}"
        case ${fault} in
            none | no-lf)
                assert_equals '' "${ASSERT_STDERR}" 'valid account sources are silent'
                expected="1001:1011:${fixture_root}/ordinary"$'\n'"1002:1012:${fixture_root}/empty"
                ;;
            passwd | local-eof)
                expected="1002:1012:${fixture_root}/empty"
                if [[ ${fault} == local-eof ]]; then expected="1003:1013:${fixture_root}/prior"$'\n'"${expected}"; fi
                assert_equals 'Warning: unable to finish reading local account records' "${ASSERT_STDERR}" 'local read error'
                ;;
            nss | nss-eof)
                expected="1001:1011:${fixture_root}/ordinary"
                if [[ ${fault} == nss-eof ]]; then expected+=$'\n'"1003:1013:${fixture_root}/prior"; fi
                assert_equals 'Warning: unable to finish reading getent account records' "${ASSERT_STDERR}" 'NSS read error'
                ;;
            split | short)
                expected="1002:1012:${fixture_root}/empty"
                assert_equals 'Warning: unable to parse an account record, skipping it' "${ASSERT_STDERR}" 'account split failure'
                ;;
            *) test_error "unknown account reader fault: ${fault}" ;;
        esac
        injection=${fault}
        if [[ ${fault} == short || ${fault} == no-lf ]]; then injection=none; fi
        assert_equals "${expected}"$'\n'"observed ${injection}" "${ASSERT_STDOUT}" \
            "only successfully read and split accounts are dispatched (${fault})"
    done

    for helper_mode in --user-home-migrate-launcher --user-home; do
        # Mock every account operation, including records from the host passwd
        # file. Only synthetic records are logged; no home or UID is accessed.
        # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
        assert_status 0 "account selection for ${helper_mode}" \
            bash -c '
                set -euo pipefail
                source "$1"
                fixture_root=$2

                # Exercise the predicate only, never dispatch real excluded homes.
                [[ $# == 7 ]] || exit 86
                for excluded in /nonexistent /nonexistent/ /var/empty /var/empty/; do
                    if safe_home "${excluded}"; then
                        exit 87
                    else
                        [[ $? == 1 ]] || exit 88
                    fi
                done
                safe_home "${fixture_root}/valid/"
                safe_home "$4"
                for path in "${@:5}"; do
                    if safe_absolute_path "${path}"; then
                        exit 89
                    else
                        [[ $? == 1 ]] || exit 90
                    fi
                done

                getent() {
                    [[ $# == 1 && $1 == passwd ]] || return 2
                    printf "%s\n" \
                        "root-fixture:x:0:0::${fixture_root}/root:/bin/bash" \
                        "legacy-user:x:051:051::${fixture_root}/srv/users/legacy:/bin/bash" \
                        "custom-user:x:1001:1001::${fixture_root}/srv/users/custom:/opt/shells/custom" \
                        "empty-shell:x:1002:1002::${fixture_root}/empty:" \
                        "bin-fixture:x:1:1::${fixture_root}/bin:/usr/sbin/nologin" \
                        "daemon-fixture:x:2:2::${fixture_root}/daemon:/sbin/nologin" \
                        "high-service:x:2100:2100::${fixture_root}/service:/usr/bin/nologin" \
                        "false-service:x:2101:2101::${fixture_root}/false:/bin/false" \
                        "sync-fixture:x:5:0::${fixture_root}/sync:/bin/sync" \
                        "shutdown-fixture:x:6:0::${fixture_root}/shutdown:/sbin/shutdown" \
                        "halt-fixture:x:7:0::${fixture_root}/halt:/sbin/halt" \
                        "duplicate-user:x:51:51::${fixture_root}/srv/users/legacy/:/bin/bash"
                }

                timeout() {
                    [[ $# == 3 && $1 == 8s && $2 == getent && $3 == passwd ]] \
                        || return 2
                    shift
                    "$@"
                }

                run_as_user() {
                    [[ $3 == "${fixture_root}/"* ]] || return 0
                    [[ $# == 5 && $5 == enumerated ]] || exit 91
                    printf "%s:%s:%s:%s\n" "$1" "$2" "$3" "$4"
                }

                enumerate_users "$3"
            ' bash "${cleanup_source_copy}" "${fixture_root}" "${helper_mode}" \
            $'/name/\xff-café' $'/name/\xff\xc2\x85' $'/name/\xe2\x80\xa8' $'/name/\xe2\x80\xa9'

        expected=$(printf '%s\n' \
            "0:0:${fixture_root}/root:${helper_mode}" \
            "51:51:${fixture_root}/srv/users/legacy:${helper_mode}" \
            "1001:1001:${fixture_root}/srv/users/custom:${helper_mode}" \
            "1002:1002:${fixture_root}/empty:${helper_mode}")
        if [[ ${helper_mode} == --user-home ]]; then
            expected+=$'\n'
            expected+=$(printf '%s\n' \
                "1:1:${fixture_root}/bin:${helper_mode}" \
                "2:2:${fixture_root}/daemon:${helper_mode}" \
                "2100:2100:${fixture_root}/service:${helper_mode}" \
                "2101:2101:${fixture_root}/false:${helper_mode}" \
                "5:0:${fixture_root}/sync:${helper_mode}" \
                "6:0:${fixture_root}/shutdown:${helper_mode}" \
                "7:0:${fixture_root}/halt:${helper_mode}")
        fi
        assert_equals "${expected}" "${ASSERT_OUTPUT}" \
            "${helper_mode} selects the intended accounts once without warnings"
    done
}

test_foreign_owned_home_rejection() {
    local foreign_home="${root}/foreign-owned-home"
    local foreign_output=''
    local foreign_status=0

    if ((EUID != 0)) || ! command -v chown >/dev/null 2>&1; then
        return 0
    fi

    mkdir -p "${foreign_home}/.local/share/${APP_ID}/runtime/valuable"
    touch "${foreign_home}/.local/share/${APP_ID}/runtime/valuable/keep"
    chown -R 65534:65534 "${foreign_home}"
    foreign_output=$(bash "${HELPER}" --user-home "${foreign_home}" 2>&1) \
        || foreign_status=$?
    [[ ${foreign_status} == 77 ]] \
        || fail "root cross-user --user-home returned ${foreign_status}, expected 77"
    grep -Fq 'not owned by effective uid' <<<"${foreign_output}" \
        || fail 'root cross-user --user-home diagnostic is missing'
    assert_present "${foreign_home}/.local/share/${APP_ID}/runtime/valuable/keep"
    chown -R 0:0 "${foreign_home}"
}

test_symlinked_foreign_home_rejection() {
    local foreign_target="${root}/foreign-owned-home-target"
    local foreign_link_home="${root}/foreign-owned-home-link"
    local foreign_output=''
    local foreign_status=0

    if ((EUID != 0)) || ! command -v chown >/dev/null 2>&1; then
        return 0
    fi

    mkdir -p \
        "${foreign_target}/.local/share/${APP_ID}/runtime/valuable"
    touch "${foreign_target}/.local/share/${APP_ID}/runtime/valuable/keep"
    chown -R 65534:65534 "${foreign_target}"
    ln -s -- "${foreign_target}" "${foreign_link_home}"
    foreign_output=$(bash "${HELPER}" --user-home "${foreign_link_home}" 2>&1) \
        || foreign_status=$?
    [[ ${foreign_status} == 77 ]] \
        || fail "root cross-user symlinked --user-home returned ${foreign_status}, expected 77"
    grep -Fq 'not owned by effective uid' <<<"${foreign_output}" \
        || fail 'root cross-user symlinked --user-home diagnostic is missing'
    assert_present \
        "${foreign_target}/.local/share/${APP_ID}/runtime/valuable/keep"
    chown -R 0:0 "${foreign_target}"
}

main() {
    require_cleanup_test_environment
    initialize_cleanup_test_workspace
    test_legacy_portable_launcher_migration
    test_historical_direct_launcher_migration
    test_direct_launcher_migration_rejects_ambiguous_exec
    test_launcher_migration_preserves_nonlegacy_candidates
    test_valid_custom_xdg_cleanup
    test_forged_marker_preservation
    test_default_data_alias_diagnostic
    test_owned_default_data_alias
    test_multiline_marker_rejection
    test_symlinked_sentinel_rejection
    test_terminal_runtime_symlink
    test_control_character_marker
    test_unavailable_home
    test_oversized_marker
    test_numeric_identity_bounds
    test_launcher_migration_account_selection
    test_foreign_owned_home_rejection
    test_symlinked_foreign_home_rejection

    printf 'Package user cleanup integration tests passed.\n'
}

main "$@"
