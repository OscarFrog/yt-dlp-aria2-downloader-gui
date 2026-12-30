#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : scripts/release/release-evidence-qualification.sh
# Purpose     : Verify published release identity and recent tool runs on main.
# ==============================================================================

set -Eeuo pipefail
umask 077

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
readonly PROJECT_DIR
readonly DEFAULT_MAX_SCHEDULE_AGE_DAYS=14

WORK_DIR=''

fail_qualification() {
    printf 'FAIL: %s\n' "$1" >&2
    return 65
}

usage() {
    cat <<'EOF_USAGE'
Usage: scripts/release/release-evidence-qualification.sh TAG EXPECTED_SHA [REPORT_FILE]

Example:
  scripts/release/release-evidence-qualification.sh \
    v1.2.3 \
    0000000000000000000000000000000000000000 \
    qualification-evidence/release-v1.2.3.md

The script verifies the public release assets, SHA256SUMS, GitHub artifact
attestations, source digest, signer workflow, the exact-SHA release run,
content-bound proof of all five PR qualification workflows, and recent
successful runs of real-tools.yml and shfmt-update.yml on main.
Run both workflows manually. Historical scheduled runs remain eligible.

Environment controls:
  MAX_SCHEDULE_AGE_DAYS=14

Every source qualification, including qualification.yml, is mandatory.
Authentication uses GH_TOKEN/GITHUB_TOKEN or the current GitHub CLI login.
EOF_USAGE
}

cleanup() {
    trap - EXIT HUP INT TERM
    if [[ -n ${WORK_DIR} ]]; then
        rm -rf -- "${WORK_DIR}" || true
    fi
}

# Retry read-only GitHub operations with a small total budget. Captured commands
# publish stdout only from a successful attempt so partial JSON can never be
# mistaken for evidence.
retry_qualification_capture() {
    local description=$1
    shift
    local attempt=0
    local output=''

    for attempt in 1 2 3; do
        if output=$("$@"); then
            printf '%s' "${output}"
            return "$?"
        fi
        if ((attempt < 3)); then
            printf 'Warning: %s; retrying (%d/3).\n' \
                "${description}" "$((attempt + 1))" >&2
            sleep "${attempt}"
        fi
    done
    fail_qualification "${description} after three attempts."
}

retry_qualification_command() {
    local description=$1
    shift
    local attempt=0

    for attempt in 1 2 3; do
        if "$@"; then
            return 0
        fi
        if ((attempt < 3)); then
            printf 'Warning: %s; retrying (%d/3).\n' \
                "${description}" "$((attempt + 1))" >&2
            sleep "${attempt}"
        fi
    done
    fail_qualification "${description} after three attempts."
}

select_latest_tool_run() {
    set -e
    local runs_json=$1

    jq -c '
        [
            .[]
            | select(
                (.event == "workflow_dispatch" or .event == "schedule") and
                .headBranch == "main" and
                .status == "completed" and
                .conclusion == "success"
            )
        ][0] // empty
    ' <<<"${runs_json}"
}

successful_workflow_run_for_sha() {
    set -e
    local repo=$1
    local workflow=$2
    local expected_sha=$3
    local page=1
    local page_count=0
    local page_json=''
    local run_json=''

    while ((page < 1000)); do
        page_json=$(retry_qualification_capture \
            "unable to list ${workflow} runs page ${page}" \
            gh api \
            "repos/${repo}/actions/workflows/${workflow}/runs?per_page=100&page=${page}")
        run_json=$(jq -c --arg sha "${expected_sha}" '
            [
                .workflow_runs[]
                | select(
                    .head_sha == $sha and
                    .status == "completed" and
                    .conclusion == "success"
                )
                | {
                    databaseId: .id,
                    workflowName: .name,
                    event: .event,
                    status: .status,
                    conclusion: .conclusion,
                    headSha: .head_sha,
                    createdAt: .created_at,
                    url: .html_url
                }
            ][0] // empty
        ' <<<"${page_json}")
        if [[ -n ${run_json} ]]; then
            printf '%s\n' "${run_json}"
            return 0
        fi

        page_count=$(jq '.workflow_runs | length' <<<"${page_json}")
        [[ ${page_count} =~ ^[0-9]+$ ]] \
            || fail_qualification "invalid ${workflow} run-page size."
        ((page_count == 100)) || break
        page=$((page + 1))
    done

    printf 'FAIL: no successful %s run found for source SHA %s.\n' \
        "${workflow}" "${expected_sha}" >&2
    return 65
}

assert_tool_run_fresh() {
    local run_json=$1
    local workflow=$2
    local max_age_days=$3
    local created_at
    local created_epoch
    local now_epoch
    local age_seconds
    local epoch_pattern='^(0|-?[123456789][0123456789]{0,17})$'
    local timestamp_pattern='\A[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,9})?(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])\z'

    if [[ -z ${run_json} ]]; then
        fail_qualification "no successful manual or scheduled run found for ${workflow} on main."
        return 65
    fi

    # gh exports a Go time.Time as RFC3339, including optional nanoseconds.
    # Validate the JSON string before Bash can discard trailing LF or NUL bytes.
    if ! created_at=$(jq -er --arg pattern "${timestamp_pattern}" '
        .createdAt | strings | select(test($pattern))
    ' <<<"${run_json}"); then
        fail_qualification "invalid createdAt timestamp for ${workflow}."
        return 65
    fi
    # Canonical signed seconds exclude arithmetic expressions and octal input.
    # Even the difference between two 18-digit magnitudes fits signed int64.
    if ! created_epoch=$(LC_ALL=C date -d "${created_at}" +%s) \
        || [[ ! ${created_epoch} =~ ${epoch_pattern} ]]; then
        fail_qualification "invalid createdAt timestamp for ${workflow}: ${created_at}."
        return 65
    fi
    if ! now_epoch=$(LC_ALL=C date +%s) || [[ ! ${now_epoch} =~ ${epoch_pattern} ]]; then
        fail_qualification "unable to read the reference clock for ${workflow}."
        return 65
    fi
    if [[ ! ${max_age_days} =~ ^[123456789][0123456789]*$ ]]; then
        fail_qualification 'MAX_SCHEDULE_AGE_DAYS must be a positive integer.'
        return 65
    fi
    age_seconds=$((now_epoch - created_epoch))

    # Fifteen or more digits in days exceed every admitted age. Never multiply
    # that unbounded value, but still reject future timestamps.
    if ((age_seconds < 0 || (${#max_age_days} <= 14 && age_seconds > max_age_days * 86400))); then
        fail_qualification \
            "latest successful run for ${workflow} on main is older than ${max_age_days} days."
        return 65
    fi
}

assert_asset_inventory() {
    local inventory_file=$1
    local tag=$2
    local version=${tag#v}
    local name='yt-dlp-aria2-downloader-gui'
    local actual expected oldest
    local -a assets=(SHA256SUMS install-fedora.sh RPM-GPG-KEY-OscarFrog "${name}-${version}.zip")

    oldest=$(printf '%s\n' "${version}" 2.4.5 | sort -V | head -n 1) || return 65
    if [[ ${oldest} == "${version}" ]]; then
        # Keep the historical immutable inventory readable after the format transition.
        local rpm=''
        rpm=$(grep -Ex "${name}-${version//./\\.}-1[.]fc[0-9]+[.]noarch[.]rpm" "${inventory_file}") || return 65
        [[ ${rpm} != *$'\n'* ]] || return 65
        assets+=("${rpm}" "${name}_${version}-1_all.deb")
    else
        assets+=("${name}-${version}-1.fc45.x86_64.rpm")
    fi
    actual=$(LC_ALL=C sort -- "${inventory_file}") || return 65
    expected=$(printf '%s\n' "${assets[@]}" | LC_ALL=C sort) || return 65
    if [[ ${actual} != "${expected}" ]]; then
        fail_qualification 'release asset inventory differs from the immutable names expected for its version.'
    fi
}

parse_qualification_arguments() {
    local tag_output_variable=$1
    local sha_output_variable=$2
    local report_output_variable=$3
    local age_output_variable=$4
    shift 4
    local parsed_tag=${1:-}
    local parsed_sha=${2:-}
    local parsed_report=${3:-}
    local parsed_age=${MAX_SCHEDULE_AGE_DAYS:-${DEFAULT_MAX_SCHEDULE_AGE_DAYS}}

    if (($# > 3)); then
        usage >&2
        return 64
    fi
    if [[ ${parsed_tag} == -h || ${parsed_tag} == --help ]]; then
        usage
        exit 0
    fi
    if [[ ! ${parsed_tag} =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        usage >&2
        fail_qualification 'TAG must be an exact semantic-version tag such as v1.2.3.'
    fi
    if [[ ! ${parsed_sha} =~ ^[0-9a-f]{40}$ ]]; then
        fail_qualification 'EXPECTED_SHA must be a lowercase 40-character Git SHA.'
    fi
    if [[ ! ${parsed_age} =~ ^[1-9][0-9]*$ ]]; then
        fail_qualification 'MAX_SCHEDULE_AGE_DAYS must be a positive integer.'
    fi

    printf -v "${tag_output_variable}" '%s' "${parsed_tag}"
    printf -v "${sha_output_variable}" '%s' "${parsed_sha}"
    printf -v "${report_output_variable}" '%s' "${parsed_report}"
    printf -v "${age_output_variable}" '%s' "${parsed_age}"
}

require_qualification_commands() {
    local command_name=''

    for command_name in cat cmp date diff dirname find gh git grep jq mkdir mktemp python3 rm sha256sum sleep sort wc; do
        if ! command -v "${command_name}" >/dev/null 2>&1; then
            fail_qualification "required command is absent: ${command_name}."
        fi
    done
}

initialize_qualification_workspace() {
    local public_output_variable=$1
    local inventory_output_variable=$2
    local actual_inventory_output_variable=$3
    local workspace_public_dir=''
    local workspace_inventory_file=''
    local workspace_actual_inventory_file=''

    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    cd -- "${PROJECT_DIR}"
    WORK_DIR=$(mktemp -d)
    workspace_public_dir="${WORK_DIR}/public"
    workspace_inventory_file="${WORK_DIR}/expected-inventory.txt"
    workspace_actual_inventory_file="${WORK_DIR}/downloaded-inventory.txt"
    mkdir -p -- "${workspace_public_dir}"

    printf -v "${public_output_variable}" '%s' "${workspace_public_dir}"
    printf -v "${inventory_output_variable}" '%s' "${workspace_inventory_file}"
    printf -v "${actual_inventory_output_variable}" '%s' "${workspace_actual_inventory_file}"
}

resolve_release_identity() {
    local tag=$1
    local expected_sha=$2
    local output_variable=$3
    local resolved_repo=''
    local tag_sha=''

    resolved_repo=$(retry_qualification_capture \
        'unable to query the GitHub repository identity' \
        gh repo view --json nameWithOwner --jq '.nameWithOwner')
    if [[ ! ${resolved_repo} =~ ^[^/]+/[^/]+$ ]]; then
        fail_qualification 'unable to resolve GitHub repository nameWithOwner.'
    fi

    if ! tag_sha=$(git rev-parse "${tag}^{commit}"); then
        fail_qualification "unable to resolve local tag ${tag}."
    fi
    if [[ ${tag_sha} != "${expected_sha}" ]]; then
        fail_qualification \
            "tag ${tag} resolves to ${tag_sha}, expected ${expected_sha}."
    fi
    printf -v "${output_variable}" '%s' "${resolved_repo}"
}

download_and_verify_release_assets() {
    local tag=$1
    local expected_sha=$2
    local repo=$3
    local public_dir=$4
    local inventory_file=$5
    local actual_inventory_file=$6
    local url_output_variable=$7
    local immutable_output_variable=$8
    local published_output_variable=$9
    local release_json=''
    local release_tag=''
    local resolved_release_immutable=''
    local resolved_release_url=''
    local resolved_release_published_at=''
    local asset_name=''
    local signer_workflow=''

    release_json=$(retry_qualification_capture \
        'unable to query the public release' \
        gh release view "${tag}" -R "${repo}" \
        --json tagName,isImmutable,assets,url,publishedAt)
    release_tag=$(jq -r '.tagName' <<<"${release_json}")
    resolved_release_immutable=$(jq -r '.isImmutable' <<<"${release_json}")
    resolved_release_url=$(jq -r '.url' <<<"${release_json}")
    resolved_release_published_at=$(jq -r '.publishedAt' <<<"${release_json}")
    if [[ ${release_tag} != "${tag}" ]]; then
        fail_qualification 'GitHub release tag does not match the requested tag.'
    fi
    if [[ ${resolved_release_immutable} != true ]]; then
        fail_qualification 'GitHub release is not immutable.'
    fi

    jq -r '.assets[].name' <<<"${release_json}" | LC_ALL=C sort >"${inventory_file}"
    if [[ ! -s ${inventory_file} ]]; then
        fail_qualification 'GitHub release asset inventory is empty.'
    fi
    assert_asset_inventory "${inventory_file}" "${tag}"

    retry_qualification_command \
        'unable to download the public release assets' \
        gh release download "${tag}" -R "${repo}" \
        --dir "${public_dir}" --clobber
    find "${public_dir}" -maxdepth 1 -type f -printf '%f\n' \
        | LC_ALL=C sort >"${actual_inventory_file}"
    if ! cmp -s -- "${inventory_file}" "${actual_inventory_file}"; then
        diff -u -- "${inventory_file}" "${actual_inventory_file}" >&2 || true
        fail_qualification 'downloaded asset inventory differs from the public release inventory.'
    fi

    (
        cd -- "${public_dir}"
        sha256sum --check SHA256SUMS
    )

    signer_workflow="${repo}/.github/workflows/release.yml"
    while IFS= read -r asset_name; do
        [[ -n ${asset_name} ]] || continue
        retry_qualification_command \
            "unable to verify public asset ${asset_name}" \
            gh release verify-asset "${tag}" \
            "${public_dir}/${asset_name}" -R "${repo}"
        retry_qualification_command \
            "unable to verify attestation for ${asset_name}" \
            gh attestation verify "${public_dir}/${asset_name}" \
            --repo "${repo}" \
            --signer-workflow "${signer_workflow}" \
            --source-digest "${expected_sha}"
    done <"${inventory_file}"

    printf -v "${url_output_variable}" '%s' "${resolved_release_url}"
    printf -v "${immutable_output_variable}" '%s' "${resolved_release_immutable}"
    printf -v "${published_output_variable}" '%s' "${resolved_release_published_at}"
}

collect_exact_sha_runs() {
    local repo=$1
    local expected_sha=$2
    local output_variable=$3
    local release_result=''

    release_result=$(successful_workflow_run_for_sha "${repo}" release.yml "${expected_sha}")
    printf -v "${output_variable}" '%s' "${release_result}"
}

collect_content_qualification() {
    local repo=$1
    local expected_sha=$2
    local output_variable=$3
    local qualification_result=''
    local github_token=${GH_TOKEN:-${GITHUB_TOKEN:-}}

    [[ ${repo} == OscarFrog/yt-dlp-aria2-downloader-gui ]] || {
        fail_qualification 'content qualification requires the canonical repository.'
        return 65
    }
    if [[ -z ${github_token} ]]; then
        if ! github_token=$(gh auth token --hostname github.com); then
            fail_qualification 'unable to obtain authenticated GitHub CLI access.'
            return 65
        fi
    fi
    # The shared verifier binds the actual PR merge tree, run attempts and every
    # required job. A successful status on the branch HEAD alone is insufficient.
    if ! qualification_result=$(
        GH_TOKEN="${github_token}" python3 -I "${PROJECT_DIR}/scripts/ci-validation.py" \
            verify --commit "${expected_sha}"
    ); then
        fail_qualification 'content-bound source qualification was refused.'
        return 65
    fi
    printf -v "${output_variable}" '%s' "${qualification_result}"
}

verify_real_tools_run() {
    local repo=$1
    local run_json=$2
    local output_variable=$3
    local selected_sha=''
    local selected_run_id=''
    local verification_command=''
    local qualification_result=''
    local github_token=${GH_TOKEN:-${GITHUB_TOKEN:-}}

    [[ ${repo} == OscarFrog/yt-dlp-aria2-downloader-gui ]] || {
        fail_qualification 'tool qualification requires the canonical repository.'
        return 65
    }
    if ! selected_sha=$(jq -er '.headSha | strings' <<<"${run_json}") \
        || ! selected_run_id=$(jq -er '.databaseId | numbers' <<<"${run_json}") \
        || ! verification_command=$(jq -er '
            if .event == "workflow_dispatch" then "verify-dispatch"
            elif .event == "schedule" then "verify-schedule"
            else empty end
        ' <<<"${run_json}"); then
        fail_qualification 'tool qualification source, event or run identity is missing.'
        return 65
    fi
    if [[ -z ${github_token} ]]; then
        if ! github_token=$(gh auth token --hostname github.com); then
            fail_qualification 'unable to obtain authenticated GitHub CLI access.'
            return 65
        fi
    fi
    # A successful workflow may omit a newly required step. Bind all
    # prerequisites, verdicts and retained evidence to this exact source/run.
    if ! qualification_result=$(
        GH_TOKEN="${github_token}" python3 -I "${PROJECT_DIR}/scripts/ci-validation.py" \
            "${verification_command}" --commit "${selected_sha}" --run-id "${selected_run_id}"
    ); then
        fail_qualification 'current-stable qualification was refused.'
        return 65
    fi
    printf -v "${output_variable}" '%s' "${qualification_result}"
}

fetch_tool_run() {
    local repo=$1
    local workflow=$2
    local max_age_days=$3
    local stage_status=0
    local runs_json='' selected=''

    # Keep API order across both triggers. Check the original creation time
    # before publishing the chosen record, even for a conditional caller.
    runs_json=$(retry_qualification_capture \
        "unable to list ${workflow} runs on main" \
        gh run list -R "${repo}" \
        --workflow "${workflow}" --branch main --status success --limit 20 \
        --json databaseId,workflowName,event,status,conclusion,headBranch,headSha,createdAt,url)
    stage_status=$?
    ((stage_status == 0)) || return "${stage_status}"
    selected=$(select_latest_tool_run "${runs_json}")
    stage_status=$?
    ((stage_status == 0)) || return "${stage_status}"
    assert_tool_run_fresh "${selected}" "${workflow}" "${max_age_days}"
    stage_status=$?
    ((stage_status == 0)) || return "${stage_status}"
    printf '%s' "${selected}"
}

collect_tool_runs() {
    local repo=$1
    local max_tool_age_days=$2
    local real_tools_output_variable=$3
    local shfmt_output_variable=$4
    local stage_status=0
    local real_tools_result='' real_tools_proof='' shfmt_result=''

    # Do not publish either result until both runs and the proof are valid.
    real_tools_result=$(fetch_tool_run "${repo}" real-tools.yml "${max_tool_age_days}")
    stage_status=$?
    ((stage_status == 0)) || return "${stage_status}"
    verify_real_tools_run "${repo}" "${real_tools_result}" real_tools_proof
    stage_status=$?
    ((stage_status == 0)) || return "${stage_status}"
    real_tools_result=$(jq -c --argjson proof "${real_tools_proof}" \
        '. + {qualification: $proof}' <<<"${real_tools_result}")
    stage_status=$?
    ((stage_status == 0)) || return "${stage_status}"
    shfmt_result=$(fetch_tool_run "${repo}" shfmt-update.yml "${max_tool_age_days}")
    stage_status=$?
    ((stage_status == 0)) || return "${stage_status}"

    printf -v "${real_tools_output_variable}" '%s' "${real_tools_result}" || return "$?"
    printf -v "${shfmt_output_variable}" '%s' "${shfmt_result}"
}

resolve_qualification_report() {
    local requested_report=$1
    local tag=$2
    local output_variable=$3
    local resolved_report=${requested_report}

    if [[ -z ${resolved_report} ]]; then
        resolved_report="${PROJECT_DIR}/qualification-evidence/release-${tag}.md"
    elif [[ ${resolved_report} != /* ]]; then
        resolved_report="${PROJECT_DIR}/${resolved_report}"
    fi
    if [[ ${resolved_report} == */ || -d ${resolved_report} ]]; then
        fail_qualification 'REPORT_FILE must name a file, not a directory.'
    fi
    printf -v "${output_variable}" '%s' "${resolved_report}"
}

write_exact_sha_run_line() {
    local label=$1
    local run=$2
    local run_id run_url

    run_id=$(jq -r '.databaseId' <<<"${run}")
    run_url=$(jq -r '.url' <<<"${run}")
    printf -- "- %s: \`%s\` — %s\n" "${label}" "${run_id}" "${run_url}"
}

write_tool_run_line() {
    local label=$1
    local run=$2
    local run_id run_created run_url run_event

    run_id=$(jq -r '.databaseId' <<<"${run}")
    run_event=$(jq -er '.event' <<<"${run}")
    run_created=$(jq -r '.createdAt' <<<"${run}")
    run_url=$(jq -r '.url' <<<"${run}")
    printf -- "- %s (main, %s): \`%s\` — \`%s\` — %s\n" \
        "${label}" "${run_event}" "${run_id}" "${run_created}" "${run_url}"
    if jq -e 'has("qualification")' <<<"${run}" >/dev/null; then
        jq -r '"  - Verified attempt \(.qualification.run_attempt), source `\(.qualification.source_commit)`, tree `\(.qualification.source_tree)`."' \
            <<<"${run}"
    fi
}

write_qualification_report() {
    local tag=$1
    local expected_sha=$2
    local repo=$3
    local release_url=$4
    local release_immutable=$5
    local release_published_at=$6
    local inventory_file=$7
    local public_dir=$8
    local report_file=$9
    local release_run=${10}
    local content_qualification=${11}
    local real_tools_run=${12}
    local shfmt_run=${13}
    local qualified_tree='' qualified_pr='' qualified_runs=''
    local workflow='' run_id='' run_attempt='' source_commit=''
    local verification_date='' report_dir=''

    report_dir=$(dirname -- "${report_file}")
    mkdir -p -- "${report_dir}"
    verification_date=$(date --iso-8601=seconds)
    qualified_tree=$(jq -er '.tree' <<<"${content_qualification}")
    qualified_pr=$(jq -er '.pull_request' <<<"${content_qualification}")
    qualified_runs=$(jq -er '.qualifications[] | [.workflow,.run_id,.run_attempt,.source_commit] | @tsv' \
        <<<"${content_qualification}")

    {
        printf '# Release qualification evidence — %s\n\n' "${tag}"
        printf -- "- Verification date: \`%s\`\n" "${verification_date}"
        printf -- "- Repository: \`%s\`\n" "${repo}"
        printf -- "- Source SHA: \`%s\`\n" "${expected_sha}"
        printf -- '- Release URL: %s\n' "${release_url}"
        printf -- "- Immutable: \`%s\`\n" "${release_immutable}"
        printf -- "- Published at: \`%s\`\n\n" "${release_published_at}"
        printf '## Exact-SHA release run\n\n'
        write_exact_sha_run_line release.yml "${release_run}"
        printf '\n## Content-bound source qualification\n\n'
        printf -- '- Qualified Git tree: %s\n' "${qualified_tree}"
        printf -- '- Merged pull request: https://github.com/%s/pull/%s\n\n' "${repo}" "${qualified_pr}"
        while IFS=$'\t' read -r workflow run_id run_attempt source_commit; do
            printf -- '- %s: https://github.com/%s/actions/runs/%s/attempts/%s (tested merge %s)\n' \
                "${workflow}" "${repo}" "${run_id}" "${run_attempt}" "${source_commit}"
        done <<<"${qualified_runs}"
        printf '\n## Recent tool runs\n\n'
        write_tool_run_line 'Current-stable real-tools' "${real_tools_run}"
        write_tool_run_line 'shfmt updater' "${shfmt_run}"
        printf '\n'
        printf "## Asset inventory\n\n\`\`\`text\n"
        cat -- "${inventory_file}"
        printf "\`\`\`\n\n## SHA256SUMS\n\n\`\`\`text\n"
        cat -- "${public_dir}/SHA256SUMS"
        printf "\`\`\`\n\n"
        printf '%s\n' \
            'All downloaded assets matched the public inventory, SHA256SUMS passed,' \
            'GitHub release verify-asset passed, and GitHub attestations verified' \
            'against the release workflow and exact source digest.'
    } >"${report_file}"

    printf 'Release evidence qualification passed: %s\n' "${report_file}"
}

main() {
    local tag='' expected_sha='' report_file=''
    local max_tool_age_days=''
    local public_dir='' inventory_file='' actual_inventory_file=''
    local repo='' release_url='' release_immutable='' release_published_at=''
    local release_run='' content_qualification=''
    local real_tools_run='' shfmt_run=''

    parse_qualification_arguments \
        tag expected_sha report_file max_tool_age_days "$@"
    require_qualification_commands
    initialize_qualification_workspace \
        public_dir inventory_file actual_inventory_file
    resolve_qualification_report "${report_file}" "${tag}" report_file
    resolve_release_identity "${tag}" "${expected_sha}" repo
    collect_exact_sha_runs "${repo}" "${expected_sha}" release_run
    collect_content_qualification "${repo}" "${expected_sha}" content_qualification
    download_and_verify_release_assets \
        "${tag}" "${expected_sha}" "${repo}" \
        "${public_dir}" "${inventory_file}" "${actual_inventory_file}" \
        release_url release_immutable release_published_at
    collect_tool_runs \
        "${repo}" "${max_tool_age_days}" real_tools_run shfmt_run
    write_qualification_report \
        "${tag}" "${expected_sha}" "${repo}" \
        "${release_url}" "${release_immutable}" "${release_published_at}" \
        "${inventory_file}" "${public_dir}" "${report_file}" \
        "${release_run}" "${content_qualification}" "${real_tools_run}" "${shfmt_run}"
}

main "$@"
