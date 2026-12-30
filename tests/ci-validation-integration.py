# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: tests/ci-validation-integration.py.

Exercise source promotion, signing preflight and local audit-register evidence.
Fixtures replace authenticated API reads; this suite never contacts GitHub.
"""

from argparse import Namespace
import copy
import contextlib
from datetime import datetime, timedelta, timezone
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ci_validation", PROJECT / "scripts/ci-validation.py")
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)
TARGET, SOURCE, BASE, HEAD, TREE, OTHER = (character * 40 for character in "abcdef")
NOW = datetime(2026, 9, 12, 12, tzinfo=timezone.utc)
RECENT = "2026-09-12T11:00:00Z"


class FixtureAPI:
    def __init__(self):
        self.responses = {}
        self.calls = []
        self.transforms = {}

    def get(self, endpoint):
        self.calls.append(endpoint)
        result = copy.deepcopy(self.responses[endpoint])
        if endpoint in self.transforms:
            result = self.transforms[endpoint](result)
        return result


def fixture():
    api = FixtureAPI()
    pull = {
        "number": 23, "merged": True, "merged_at": RECENT, "merge_commit_sha": TARGET,
        "base": {"ref": "main", "sha": BASE, "repo": {"full_name": CHECK.REPOSITORY}},
        "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": "contributor/project"}},
    }
    api.responses[f"git/commits/{TARGET}"] = {
        "sha": TARGET, "tree": {"sha": TREE}, "parents": [{"sha": BASE}],
    }
    api.responses[f"git/commits/{SOURCE}"] = {
        "sha": SOURCE, "tree": {"sha": TREE}, "parents": [{"sha": BASE}, {"sha": HEAD}],
    }
    api.responses[f"compare/{TARGET}...main"] = {"status": "ahead", "merge_base_commit": {"sha": TARGET}}
    api.responses[f"commits/{TARGET}/pulls?per_page=100&page=1"] = [pull]
    api.responses["pulls/23"] = pull
    for index, filename in enumerate(CHECK.WORKFLOWS, 1):
        path = f".github/workflows/{filename}"
        api.responses[f"actions/workflows/{filename}"] = {"id": index, "path": path, "state": "active"}
        run = {
            "id": index * 100, "run_attempt": 1, "workflow_id": index, "path": path,
            "repository": {"full_name": CHECK.REPOSITORY}, "head_repository": pull["head"]["repo"],
            "head_sha": HEAD, "head_branch": "feature", "event": "pull_request", "status": "completed", "conclusion": "success",
            "created_at": RECENT, "updated_at": RECENT, "pull_requests": [],
        }
        api.responses[f"actions/workflows/{index}/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1"] = {
            "workflow_runs": [run],
        }
        api.responses[f"actions/runs/{index * 100}"] = run
        names = CHECK.WORKFLOWS[filename] | {CHECK.IDENTITY_PREFIX + SOURCE}
        if filename == "real-tools.yml":
            names |= {CHECK.SCHEDULED_JOB}
        api.responses[f"actions/runs/{index * 100}/attempts/1/jobs?per_page=100&page=1"] = {
            "jobs": [{"run_id": index * 100, "name": name, "status": "completed", "completed_at": RECENT,
                      "steps": [] if name == CHECK.SCHEDULED_JOB else [
                          {"name": step, "status": "completed",
                           "conclusion": "skipped" if (name, step) in CHECK.ALLOWED_SKIPS else "success"}
                          for step in sorted(CHECK.required_steps(name))],
                      "conclusion": "skipped" if name == CHECK.SCHEDULED_JOB else "success"}
                     for name in sorted(names)],
        }
    return api


class ProofTests(unittest.TestCase):
    def setUp(self):
        self.api = fixture()
        self.verifier = CHECK.Verifier(self.api, NOW)

    def verify(self):
        return self.verifier.verify(TARGET)

    def run_data(self, index=1):
        return self.api.responses[f"actions/runs/{index * 100}"]

    def jobs(self, index=1):
        return self.api.responses[f"actions/runs/{index * 100}/attempts/1/jobs?per_page=100&page=1"]["jobs"]

    def test_squash_changes_commit_but_exact_tree_is_accepted(self):
        result = self.verify()
        self.assertNotEqual(TARGET, SOURCE)
        self.assertEqual(result["tree"], TREE)
        self.assertEqual(len(result["qualifications"]), 5)
        self.assertTrue(all(item["source_commit"] == SOURCE for item in result["qualifications"]))

    def test_one_validated_commit_read_serves_all_five_proofs(self):
        self.verify()
        self.assertEqual(self.api.calls.count(f"git/commits/{SOURCE}"), 1)
        self.assertEqual(self.api.calls.count(f"git/commits/{TARGET}"), 1)
        self.assertEqual(len(self.api.calls), 36)
        for index in range(1, 6):
            latest = f"actions/workflows/{index}/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1"
            self.assertEqual(self.api.calls.count(latest), 2)
            self.assertEqual(self.api.calls.count(f"actions/runs/{index * 100}"), 1)
        self.assertEqual(self.api.calls.count("pulls/23"), 2)

    def test_commit_identity_reuse_is_isolated_by_oid_consumer_and_verifier(self):
        original = self.verifier.commit(SOURCE)
        changed = self.verifier.commit(SOURCE)
        changed["tree"]["sha"] = OTHER
        changed["parents"][0]["sha"] = OTHER
        self.assertEqual(self.verifier.commit(SOURCE), original)
        self.assertEqual(self.api.calls.count(f"git/commits/{SOURCE}"), 1)
        self.assertNotEqual(self.verifier.commit(TARGET)["parents"], original["parents"])
        self.assertEqual(self.verifier.commit(SOURCE), original)
        self.assertEqual(self.api.calls.count(f"git/commits/{SOURCE}"), 1)
        self.assertEqual(CHECK.Verifier(self.api, NOW).commit(SOURCE), original)
        self.assertEqual(self.api.calls.count(f"git/commits/{SOURCE}"), 2)

    def test_malformed_commit_responses_are_never_retained(self):
        endpoint = f"git/commits/{SOURCE}"
        original = copy.deepcopy(self.api.responses[endpoint])
        variants = ({"sha": OTHER}, {"tree": {"sha": "refs/heads/main"}},
                    {"parents": None}, {"parents": [{"sha": "not-an-oid"}]})
        for changed in variants:
            with self.subTest(changed=changed):
                verifier = CHECK.Verifier(self.api, NOW)
                before = self.api.calls.count(endpoint)
                self.api.responses[endpoint] = dict(original, **changed)
                with self.assertRaises(CHECK.Refusal):
                    verifier.commit(SOURCE)
                self.api.responses[endpoint] = copy.deepcopy(original)
                self.assertEqual(verifier.commit(SOURCE), original)
                self.assertEqual(self.api.calls.count(endpoint), before + 2)

    def test_completed_other_workflows_do_not_mask_a_pending_or_failed_shell(self):
        for status, conclusion, exception in (("in_progress", None, CHECK.Pending),
                                               ("completed", "failure", CHECK.Refusal)):
            with self.subTest(status=status):
                self.run_data().update(status=status, conclusion=conclusion)
                with self.assertRaises(exception):
                    self.verifier.required(SOURCE, self.api.responses["pulls/23"], {})

    def test_cached_commit_does_not_mask_a_new_attempt_in_any_workflow(self):
        self.verifier.commit(SOURCE)
        for index in range(1, 6):
            endpoint = f"actions/runs/{index * 100}"
            self.api.transforms[endpoint] = lambda run: dict(run, run_attempt=2)
            with self.subTest(workflow=index), self.assertRaisesRegex(CHECK.Refusal, "changed during"):
                self.verify()
            del self.api.transforms[endpoint]

    def test_identity_success_is_required_in_each_parallel_workflow(self):
        for index in range(1, 6):
            identity = next(job for job in self.jobs(index) if job["name"].startswith(CHECK.IDENTITY_PREFIX))
            identity["steps"][0]["conclusion"] = "skipped"
            with self.subTest(workflow=index), self.assertRaises(CHECK.Refusal):
                self.verify()
            identity["steps"][0]["conclusion"] = "success"

    def test_minimum_shell_and_shared_destination_steps_cannot_be_missing_or_skipped(self):
        checks = (
            (1, "Fedora 45 non-root", "Check Python with reviewed Ruff"),
            (1, "Fedora 45 non-root", "Check Python supervision contracts with ty"),
            (1, "Fedora 45 non-root", "Verify Fedora 45 userspace"),
            (1, "Fedora 45 non-root", "Run validation"),
            (4, "Fedora 45 shared destination (pinned yt-dlp)", "Install verified Deno for shared-destination qualification"),
            (4, "Fedora 45 shared destination (pinned yt-dlp)", "Install pinned impersonation dependencies for shared qualification"),
            (4, "Fedora 45 shared destination (pinned yt-dlp)", "Run real shared-destination GUI and CLI qualification"),
            (4, "Fedora 45 shared destination (pinned yt-dlp)", "Validate and stage shared-destination evidence"),
            (4, "Fedora 45 shared destination (pinned yt-dlp)", "Retain shared-destination verdicts and monotonic events"),
        )
        for index, name, step in checks:
            for outcome in ("missing", "skipped", "failure"):
                with self.subTest(job=name, step=step, outcome=outcome):
                    api = fixture()
                    jobs = api.responses[f"actions/runs/{index * 100}/attempts/1/jobs?per_page=100&page=1"]["jobs"]
                    job = next(item for item in jobs if item["name"] == name)
                    entry = next(item for item in job["steps"] if item["name"] == step)
                    if outcome == "missing":
                        job["steps"].remove(entry)
                    else:
                        entry["conclusion"] = outcome
                    with self.assertRaises(CHECK.Refusal):
                        CHECK.Verifier(api, NOW).verify(TARGET)

    def test_both_pinned_qualifications_are_required_on_the_same_tree(self):
        for workflow, name in ((3, "Fedora 45 media compatibility (pinned yt-dlp)"),
                               (4, "Fedora 45 shared destination (pinned yt-dlp)")):
            for outcome in ("missing", "skipped", "failure"):
                with self.subTest(job=name, outcome=outcome):
                    api = fixture()
                    jobs = api.responses[f"actions/runs/{workflow * 100}/attempts/1/jobs?per_page=100&page=1"]["jobs"]
                    job = next(item for item in jobs if item["name"] == name)
                    if outcome == "missing":
                        jobs.remove(job)
                    else:
                        job["conclusion"] = outcome
                    with self.assertRaises(CHECK.Refusal):
                        CHECK.Verifier(api, NOW).verify(TARGET)

    def test_pr_association_may_be_empty_after_merge_and_fork_is_accepted(self):
        self.assertEqual(self.verify()["pull_request"], 23)

    def test_source_tree_change_including_workflow_parameters_is_rejected(self):
        self.api.responses[f"git/commits/{SOURCE}"]["tree"]["sha"] = OTHER
        with self.assertRaisesRegex(CHECK.Refusal, "tree differs"):
            self.verify()

    def test_stale_main_base_is_rejected_even_with_same_tree(self):
        self.api.responses[f"git/commits/{SOURCE}"]["parents"][0]["sha"] = OTHER
        with self.assertRaisesRegex(CHECK.Refusal, "different main or PR parents"):
            self.verify()

    def test_old_pr_head_is_rejected(self):
        self.api.responses[f"git/commits/{SOURCE}"]["parents"][1]["sha"] = OTHER
        with self.assertRaises(CHECK.Refusal):
            self.verify()

    def test_non_squash_or_orphan_target_is_rejected(self):
        for parents in ([], [{"sha": BASE}, {"sha": HEAD}]):
            with self.subTest(parents=parents):
                self.api.responses[f"git/commits/{TARGET}"]["parents"] = parents
                # Different immutable commit fixtures need independent observers.
                self.verifier = CHECK.Verifier(self.api, NOW)
                with self.assertRaisesRegex(CHECK.Refusal, "squash"):
                    self.verify()

    def test_withdrawn_workflow_is_rejected_after_pending_poll(self):
        for key, value in (("state", "disabled_manually"), ("path", "other.yml"), ("id", 999)):
            with self.subTest(field=key):
                api = fixture()
                verifier = CHECK.Verifier(api, NOW)
                verified = {}
                pending = api.responses["actions/runs/300"]
                pending.update(status="in_progress", conclusion=None)
                with self.assertRaises(CHECK.Pending):
                    verifier.required(SOURCE, api.responses["pulls/23"], verified)
                self.assertIn("shell.yml", verified)
                api.responses["actions/workflows/shell.yml"][key] = value
                pending.update(status="completed", conclusion="success")
                with self.assertRaises(CHECK.Refusal):
                    verifier.required(SOURCE, api.responses["pulls/23"], verified)

    def test_withdrawn_workflow_is_rejected_at_final_verification(self):
        def withdraw_at_final_pull(response):
            if self.api.calls.count("pulls/23") == 2:
                self.api.responses["actions/workflows/shell.yml"]["state"] = "disabled_manually"
            return response

        self.api.transforms["pulls/23"] = withdraw_at_final_pull
        with self.assertRaisesRegex(CHECK.Refusal, "disabled"):
            self.verify()

    def test_target_outside_main_is_rejected(self):
        self.api.responses[f"compare/{TARGET}...main"]["status"] = "diverged"
        with self.assertRaisesRegex(CHECK.Refusal, "ancestor"):
            self.verify()

    def test_direct_main_commit_without_merged_pr_is_rejected(self):
        self.api.responses[f"commits/{TARGET}/pulls?per_page=100&page=1"] = []
        with self.assertRaisesRegex(CHECK.Refusal, "Exactly one merged PR"):
            self.verify()

    def test_ambiguous_pr_or_unmerged_pr_is_rejected(self):
        path = f"commits/{TARGET}/pulls?per_page=100&page=1"
        self.api.responses[path] *= 2
        with self.assertRaises(CHECK.Refusal):
            self.verify()
        self.api.responses[path] = self.api.responses[path][:1]
        self.api.responses["pulls/23"]["merged"] = False
        with self.assertRaises(CHECK.Refusal):
            self.verify()

    def test_workflow_identity_and_origin_are_strict(self):
        changes = {
            "workflow_id": 99, "path": ".github/workflows/other.yml", "event": "workflow_dispatch",
            "repository": {"full_name": "attacker/project"}, "head_sha": OTHER,
            "head_repository": {"full_name": "attacker/project"},
            "head_branch": "automation/release-docs-v1.2.3",
        }
        for key, value in changes.items():
            with self.subTest(key=key):
                original = self.run_data()[key]
                self.run_data()[key] = value
                with self.assertRaises(CHECK.Refusal):
                    self.verify()
                self.run_data()[key] = original

    def test_disabled_or_renamed_workflow_is_rejected(self):
        workflow = self.api.responses["actions/workflows/shell.yml"]
        for key, value in (("state", "disabled_manually"), ("path", "other.yml")):
            with self.subTest(key=key):
                original = workflow[key]
                workflow[key] = value
                with self.assertRaises(CHECK.Refusal):
                    self.verify()
                workflow[key] = original

    def test_failed_or_pending_latest_run_never_falls_back_to_success(self):
        path = f"actions/workflows/1/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1"
        for status, conclusion, exception in (
            ("completed", "failure", CHECK.Refusal), ("in_progress", None, CHECK.Pending),
            ("completed", "cancelled", CHECK.Refusal),
        ):
            with self.subTest(status=status, conclusion=conclusion):
                newer = dict(self.run_data(), id=199, status=status, conclusion=conclusion,
                             created_at="2026-09-12T11:30:00Z")
                self.api.responses[path]["workflow_runs"] = [self.run_data(), newer]
                with self.assertRaises(exception):
                    self.verify()

    def test_required_jobs_cannot_be_skipped_removed_duplicated_or_replaced(self):
        path = "actions/runs/100/attempts/1/jobs?per_page=100&page=1"
        original = copy.deepcopy(self.jobs())
        variants = [original[:-1], original + [original[0]],
                    [dict(original[0], name=None), *original[1:]],
                    [dict(original[0], name=32), *original[1:]],
                    [dict(job, name="unrelated") if index == 0 else job for index, job in enumerate(original)],
                    [dict(job, conclusion="skipped") if index == 0 else job for index, job in enumerate(original)],
                    [dict(job, run_id=999) if index == 0 else job for index, job in enumerate(original)]]
        for jobs in variants:
            with self.subTest(jobs=jobs):
                self.api.responses[path]["jobs"] = jobs
                with self.assertRaises(CHECK.Refusal):
                    self.verify()

    def test_fedora44_job_cannot_satisfy_fedora45_evidence(self):
        for workflow, job_name in ((1, "Fedora 45"), (2, "Fedora 45 RPM build-once"),
                                   (2, "Fedora 45 RPM (fresh)"), (2, "Fedora 45 RPM (ffmpeg-free)"),
                                   (3, "Fedora 45 media compatibility (pinned yt-dlp)")):
            with self.subTest(job=job_name):
                job = next(item for item in self.jobs(workflow) if item["name"] == job_name)
                job["name"] = job_name.replace("Fedora 45", "Fedora 44")
                try:
                    with self.assertRaises(CHECK.Refusal):
                        self.verify()
                finally:
                    job["name"] = job_name

    def test_forged_or_missing_identity_is_rejected(self):
        job = next(job for job in self.jobs() if job["name"].startswith(CHECK.IDENTITY_PREFIX))
        # The other commit exists. Its tree, rather than a missing mock response,
        # must cause the verifier to reject the well-formed object identity.
        self.api.responses[f"git/commits/{OTHER}"] = {
            "sha": OTHER, "tree": {"sha": "1" * 40}, "parents": [{"sha": BASE}, {"sha": HEAD}],
        }
        for identity, reason in (
            ("Source identity refs/pull/23/merge", "Invalid Git object identity"),
            ("Source identity " + OTHER, "Qualified Git tree differs"),
            ("Other identity", "Exactly one GitHub source identity job is required"),
        ):
            job["name"] = identity
            with self.subTest(identity=identity), self.assertRaisesRegex(CHECK.Refusal, reason):
                self.verify()

    def test_successful_job_cannot_hide_missing_failed_or_skipped_qualification_steps(self):
        job = next(job for job in self.jobs() if job["name"] == "Fedora 45 non-root")
        original = copy.deepcopy(job["steps"])
        variants = [[], [{"name": "Set up job", "status": "completed", "conclusion": "success"}],
                    original + [original[0]]]
        for name in (None, 42, "", " ", []):
            variants.append(original + [dict(original[0], name=name)])
        for status, conclusion in (("completed", "failure"), ("completed", "skipped"),
                                   ("in_progress", None)):
            variants.append([dict(step, status=status, conclusion=conclusion)
                             if index == 0 else step for index, step in enumerate(original)])
        for steps in variants:
            with self.subTest(steps=steps):
                job["steps"] = steps
                with self.assertRaises(CHECK.Refusal):
                    self.verify()

    def test_skip_exceptions_cannot_move_to_another_matrix_job(self):
        self.verify()
        for index, name, step_name in (
            (2, "Fedora 45 RPM (fresh)", "Test previous immutable release -> current RPM upgrade"),
            (3, "Fedora 45 media compatibility (pinned yt-dlp)", "Qualify Fedora media and FFmpeg compatibility"),
            (4, "Fedora 45 shared destination (pinned yt-dlp)", "Run aria2 direct-transfer behavior qualification"),
        ):
            job = next(job for job in self.jobs(index) if job["name"] == name)
            step = next(step for step in job["steps"] if step["name"] == step_name)
            step["conclusion"] = "skipped"
            with self.subTest(job=name, step=step_name), self.assertRaises(CHECK.Refusal):
                self.verify()
            step["conclusion"] = "success"

    def test_critical_qualification_obligations_are_independent_of_the_checker_table(self):
        # These obligations are business contracts, not values derived from
        # REQUIRED_STEPS: removing a production requirement must fail this test.
        for index, name, obligation in (
            (1, "Fedora 45 non-root", "Check Python with reviewed Ruff"),
            (2, "Fedora 45 RPM build-once", "Qualify RPM v4/v6 signature semantics"),
            (2, "Previous immutable release", "Verify exact published previous packages"),
            (2, "Fedora 45 RPM (fresh)", "Reject a different globally trusted RPM signer in PR CI"),
            (3, "Fedora 45 media compatibility (pinned yt-dlp)", "Qualify Fedora media and FFmpeg compatibility"),
        ):
            with self.subTest(job=name, obligation=obligation):
                self.api = fixture()
                self.verifier = CHECK.Verifier(self.api, NOW)
                job = next(job for job in self.jobs(index) if job["name"] == name)
                remaining = [step for step in job["steps"] if step["name"] != obligation]
                job["steps"] = remaining + [{
                    "name": obligation, "status": "completed", "conclusion": "success",
                }]
                self.verify()
                job["steps"] = remaining
                with self.assertRaisesRegex(CHECK.Refusal, "Required qualification steps"):
                    self.verify()

    def test_historical_exact_content_success_does_not_expire_with_the_calendar(self):
        historical = (NOW - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for index in range(1, 6):
            self.run_data(index).update(created_at=historical, updated_at=historical)
            for job in self.jobs(index):
                job["completed_at"] = historical
        self.assertEqual(self.verify()["tree"], TREE)

    def test_future_run_or_job_timestamps_are_rejected(self):
        future = (NOW + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.run_data()["updated_at"] = future
        with self.assertRaisesRegex(CHECK.Refusal, "future-dated"):
            self.verify()
        self.run_data()["updated_at"] = RECENT
        self.jobs()[0]["completed_at"] = future
        with self.assertRaisesRegex(CHECK.Refusal, "future-dated"):
            self.verify()

    def test_observation_clock_advances_after_verifier_creation(self):
        observed = "2026-09-12T12:30:00Z"
        with patch.object(CHECK, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            verifier = CHECK.Verifier(self.api)
            clock.now.return_value = NOW + timedelta(hours=1)
            self.assertEqual(verifier.observed_timestamp(observed), CHECK.timestamp(observed))
            with self.assertRaisesRegex(CHECK.Refusal, "future-dated"):
                CHECK.Verifier(self.api, NOW).observed_timestamp(observed)
    def test_job_timestamps_must_belong_to_the_observed_run(self):
        historical = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.jobs()[0]["completed_at"] = historical
        with self.assertRaisesRegex(CHECK.Refusal, "outside its workflow run"):
            self.verify()
        self.jobs()[0]["completed_at"] = RECENT
        self.run_data()["created_at"] = "2026-09-12T11:30:00Z"
        with self.assertRaisesRegex(CHECK.Refusal, "timestamps are inconsistent"):
            self.verify()

    def test_full_original_pr_rerun_after_merge_can_renew_proof(self):
        self.api.responses["pulls/23"]["merged_at"] = "2026-08-01T11:00:00Z"
        expected = []
        for filename in ("shell.yml", "packages.yml", "qualification.yml", "real-tools.yml", "stress.yml"):
            workflow = self.api.responses[f"actions/workflows/{filename}"]
            run = self.run_data(workflow["id"])
            run_id = run["id"]
            expected.append((f".github/workflows/{filename}", run_id, 2))
            run["run_attempt"] = 2
            old = f"actions/runs/{run_id}/attempts/1/jobs?per_page=100&page=1"
            new = f"actions/runs/{run_id}/attempts/2/jobs?per_page=100&page=1"
            self.api.responses[new] = self.api.responses.pop(old)
        qualifications = self.verify()["qualifications"]
        self.assertCountEqual([(item["workflow"], item["run_id"], item["run_attempt"])
                               for item in qualifications], expected)
        for item in qualifications:
            self.assertIs(type(item["run_id"]), int)
            self.assertIs(type(item["run_attempt"]), int)

    def test_rerun_started_during_verification_is_rejected(self):
        self.api.transforms["actions/runs/100"] = lambda run: dict(run, run_attempt=2)
        with self.assertRaisesRegex(CHECK.Refusal, "changed during"):
            self.verify()

    def test_new_run_started_during_verification_is_rejected(self):
        path = f"actions/workflows/1/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1"

        def replace_on_second_read(response):
            if self.api.calls.count(path) > 1:
                response["workflow_runs"][0]["id"] = 199
            return response

        self.api.transforms[path] = replace_on_second_read
        with self.assertRaisesRegex(CHECK.Refusal, "changed during"):
            self.verify()

    def test_missing_run_and_excessive_pagination_fail_closed(self):
        endpoint = f"actions/workflows/1/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1"
        self.api.responses[endpoint]["workflow_runs"] = []
        with self.assertRaises(CHECK.Pending):
            self.verify()
        for page in range(1, CHECK.MAX_PAGES + 1):
            self.api.responses[f"bounded?per_page=100&page={page}"] = [1] * 100
        with self.assertRaisesRegex(CHECK.Refusal, "pagination limit"):
            self.verifier.pages("bounded")

    def test_complementary_qualification_binds_exact_virtual_merge(self):
        pull = self.api.responses["pulls/23"]
        self.assertEqual(self.verifier.qualification(SOURCE, pull, "shell.yml")[1]["id"], 100)
        with self.assertRaisesRegex(CHECK.Refusal, "different virtual merge"):
            self.verifier.qualification(TARGET, pull, "shell.yml")

    def test_complementary_qualification_checks_event_parent_identity(self):
        pull = copy.deepcopy(self.api.responses["pulls/23"])
        pull["base"]["sha"] = OTHER
        with self.assertRaisesRegex(CHECK.Refusal, "triggering PR"):
            self.verifier.qualification(SOURCE, pull, "shell.yml")

    def test_required_gate_excludes_its_own_stress_workflow(self):
        result = self.verifier.required(SOURCE, self.api.responses["pulls/23"], {})
        self.assertEqual(set(result), CHECK.WORKFLOWS.keys() - {"stress.yml"})
        self.assertNotIn("actions/workflows/stress.yml", self.api.calls)

    def test_required_gate_waits_without_repolling_successes_and_rechecks_them(self):
        self.run_data(3).update(status="in_progress", conclusion=None)
        verified = {}
        pull = self.api.responses["pulls/23"]
        with self.assertRaises(CHECK.Pending):
            self.verifier.required(SOURCE, pull, verified)
        self.assertEqual(set(verified), {"shell.yml", "packages.yml", "real-tools.yml"})
        workflow_reads = self.api.calls.count("actions/workflows/shell.yml")
        self.run_data(3).update(status="completed", conclusion="success")
        self.run_data(1).update(status="completed", conclusion="failure")
        with self.assertRaises(CHECK.Refusal):
            self.verifier.required(SOURCE, pull, verified)
        self.assertEqual(self.api.calls.count("actions/workflows/shell.yml"), workflow_reads + 1)

    def test_required_gate_rejects_failed_or_skipped_complementary_job(self):
        for conclusion in ("failure", "skipped"):
            self.jobs(3)[0]["conclusion"] = conclusion
            with self.subTest(conclusion=conclusion), self.assertRaises(CHECK.Refusal):
                self.verifier.required(SOURCE, self.api.responses["pulls/23"], {})

    def test_release_evidence_caller_preserves_proof_refusal(self):
        text = (PROJECT / "scripts/release/release-evidence-qualification.sh").read_text(encoding="utf-8")
        functions = []
        for name in ("fail_qualification", "collect_content_qualification"):
            start = text.index(name + "() {\n")
            end = text.index("\n}\n", start) + 3
            functions.append(text[start:end])
        script = "\n".join(functions) + """
PROJECT_DIR=/fixture
GH_TOKEN=fixture-token
REQUIRE_EXTENDED_QUALIFICATION=0
result=unpublished
python3() {
    [[ $# == 5 && $1 == -I && $2 == /fixture/scripts/ci-validation.py && $3 == verify &&
        $4 == --commit && $5 == aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ]] || return 91
    printf '{"commit":"forged-success"}' || return 92
    printf '%s\\n' 'fixture proof verifier wrote its response' >&2
    return 17
}
if collect_content_qualification OscarFrog/yt-dlp-aria2-downloader-gui aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa result; then
    exit 99
else
    status=$?
fi
[[ ${status} == 65 && ${result} == unpublished ]]
"""
        result = subprocess.run(["bash", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={"PATH": os.defpath, "LC_ALL": "C"}, timeout=10, check=False)
        self.assertTrue(result.returncode == 0, "the release caller did not preserve the refusal")
        self.assertTrue(result.stdout == b"", "the release caller published a refused response on stdout")
        self.assertEqual(result.stderr.splitlines().count(b"fixture proof verifier wrote its response"), 1,
                         "proof verifier did not record the expected call")
        refusal = b"content-bound source qualification was refused"
        forged = b"forged-success"
        self.assertTrue(refusal in result.stderr, "missing content qualification refusal")
        self.assertFalse(forged in result.stderr, "the release caller copied refused content to stderr")

    def test_event_is_bounded_and_requires_canonical_pr(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "event.json"
            pull = self.api.responses["pulls/23"]
            path.write_text(json.dumps({"pull_request": pull}), encoding="utf-8")
            with patch.dict(os.environ, GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH=str(path)):
                self.assertEqual(CHECK.event_pull()["number"], 23)
                with patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_dispatch"):
                    with self.assertRaisesRegex(CHECK.Refusal, "requires a pull_request event"):
                        CHECK.event_pull()
                for repository, branch in (("fixture/other", "main"), (CHECK.REPOSITORY, "other-branch")):
                    with self.subTest(repository=repository, branch=branch):
                        other = copy.deepcopy(pull)
                        other["base"]["repo"]["full_name"] = repository
                        other["base"]["ref"] = branch
                        path.write_text(json.dumps({"pull_request": other}), encoding="utf-8")
                        with self.assertRaisesRegex(CHECK.Refusal, "PR targeting the canonical main branch"):
                            CHECK.event_pull()
                path.write_bytes(b" " * (CHECK.MAX_BYTES + 1))
                with self.assertRaisesRegex(CHECK.Refusal, "event metadata exceeds the supported size"):
                    CHECK.event_pull()

    def test_token_never_enters_arguments_or_error_output(self):
        token = "fixture-secret-token"
        response_marker = "fixture-response-canary"
        endpoint = "actions/workflows/shell.yml"

        def finish_response(worker):
            worker.returncode = status
            return payload

        with patch.dict(os.environ, {"GH_TOKEN": token}, clear=True):
            for status, payload in ((0, b"{}"), (1, json.dumps({"detail": response_marker}).encode("ascii"))):
                with self.subTest(status=status), patch.object(CHECK.subprocess, "Popen") as popen:
                    process = popen.return_value
                    process.returncode = None
                    with patch.object(CHECK, "read_response", side_effect=finish_response) as read:
                        with contextlib.redirect_stderr(io.StringIO()) as diagnostics:
                            if status == 0:
                                self.assertTrue(CHECK.GitHub().get(endpoint) == {}, "unexpected metadata result")
                            else:
                                with self.assertRaises(CHECK.Refusal) as failure:
                                    CHECK.GitHub().get(endpoint)
                                message = str(failure.exception)
                                self.assertTrue("metadata read failed" in message, "wrong metadata refusal")
                                self.assertFalse(token in message or response_marker in message,
                                                 "the refusal disclosed private data")
                    errors = diagnostics.getvalue()
                    self.assertFalse(token in errors or response_marker in errors, "private data reached stderr")
                    self.assertEqual(popen.call_count, 1)
                    self.assertEqual(read.call_count, 1)
                    self.assertTrue(len(read.call_args.args) == 1 and read.call_args.args[0] is process
                                    and not read.call_args.kwargs, "the reader received the wrong process")
                    args, kwargs = popen.call_args
                    self.assertFalse(token in repr(args), "a process argument disclosed the token")
                    self.assertTrue("GET" in args[0], "the metadata request omitted GET")
                    self.assertTrue(kwargs["env"]["GH_TOKEN"] == token, "missing child environment token")
                    self.assertTrue(kwargs["stderr"] == subprocess.DEVNULL, "child stderr was not discarded")

    def test_api_timeout_or_cancellation_reaps_the_metadata_process_group(self):
        for error in (subprocess.TimeoutExpired("gh", 45), CHECK.Interrupted(15)):
            with self.subTest(error=type(error).__name__):
                with patch.dict(os.environ, GH_TOKEN="fixture-token"):
                    with patch.object(CHECK.subprocess, "Popen") as popen:
                        process = popen.return_value
                        process.pid = 4321
                        with patch.object(CHECK.os, "killpg") as kill, patch.object(CHECK, "read_response", side_effect=error):
                            with self.assertRaises(type(error)):
                                CHECK.GitHub().get("actions/workflows/shell.yml")
                            kill.assert_called_once_with(4321, CHECK.signal.SIGKILL)
                            process.wait.assert_called_once()
                            process.stdout.close.assert_called_once()

    def test_api_stream_is_bounded_before_completion_and_reaps_oversized_writer(self):
        real_popen = subprocess.Popen
        children = []

        def local_writer(_arguments, **kwargs):
            code = "import os,time; os.write(1, b'x' * 4096); time.sleep(30)"
            process = real_popen([sys.executable, "-c", code], **kwargs)
            children.append(process)
            return process

        with patch.dict(os.environ, GH_TOKEN="fixture-token"), patch.object(CHECK, "MAX_BYTES", 1024):
            with patch.object(CHECK.subprocess, "Popen", side_effect=local_writer):
                with self.assertRaisesRegex(CHECK.Refusal, "supported size"):
                    CHECK.GitHub().get("actions/workflows/shell.yml")
        self.assertEqual(children[0].returncode, -CHECK.signal.SIGKILL)
        self.assertTrue(children[0].stdout.closed)

    def test_api_stream_accepts_complete_json_without_contacting_github(self):
        real_popen = subprocess.Popen

        def local_writer(_arguments, **kwargs):
            return real_popen([sys.executable, "-c", 'print("{\\\"id\\\": 123}")'], **kwargs)

        with patch.dict(os.environ, GH_TOKEN="fixture-token"):
            with patch.object(CHECK.subprocess, "Popen", side_effect=local_writer):
                self.assertEqual(CHECK.GitHub().get("actions/workflows/shell.yml"), {"id": 123})


SCHEDULED_STEPS = {
    "Verify Fedora 45 userspace",
    "Install real engines and current yt-dlp stable",
    "Install verified Deno for current-stable shared qualification",
    "Validate current-stable shared prerequisites",
    "Record resolved current-stable tool versions",
    "Run current-stable routing qualification",
    "Run current-stable aria2 direct-transfer behavior qualification",
    "Run current-stable real FFmpeg progress qualification",
    "Run current-stable HLS duration validation",
    "Run current-stable shared-destination GUI and CLI qualification",
    "Validate and stage current-stable shared-destination evidence",
    "Retain current-stable shared-destination verdicts and monotonic events",
}


class ScheduledProofTests(unittest.TestCase):
    """Manual and historical runs must prove the expected shared qualification."""

    def setUp(self):
        self.api = FixtureAPI()
        self.api.responses["actions/workflows/real-tools.yml"] = {
            "id": 4, "path": ".github/workflows/real-tools.yml", "state": "active",
        }
        self.run_record = {
            "id": 600, "run_attempt": 2, "workflow_id": 4, "path": ".github/workflows/real-tools.yml",
            "repository": {"full_name": CHECK.REPOSITORY}, "head_repository": {"full_name": CHECK.REPOSITORY},
            "head_sha": SOURCE, "head_branch": "main", "event": "schedule",
            "status": "completed", "conclusion": "success", "created_at": RECENT, "updated_at": RECENT,
        }
        self.api.responses["actions/runs/600"] = self.run_record
        self.jobs = [{"run_id": 600, "name": name, "status": "completed", "completed_at": RECENT,
                      "conclusion": "skipped" if skipped else "success",
                      "steps": [{"name": step, "status": "completed", "conclusion": "success"}
                                for step in sorted(steps)]}
                     for name, skipped, steps in (
                         (CHECK.IDENTITY_PREFIX + SOURCE, False, {"Verify Fedora 45 userspace", "Bind validation to the event source"}),
                         ("Scheduled current stable yt-dlp", False, SCHEDULED_STEPS),
                         ("Fedora 45 shared destination (pinned yt-dlp)", True, set()),
                     )]
        self.api.responses["actions/runs/600/attempts/2/jobs?per_page=100&page=1"] = {"jobs": self.jobs}
        self.api.responses[f"git/commits/{SOURCE}"] = {
            "sha": SOURCE, "tree": {"sha": TREE}, "parents": [{"sha": BASE}],
        }
        self.verifier = CHECK.Verifier(self.api, NOW)

    def test_complete_attempt_binds_source_and_rechecks_run(self):
        result = self.verifier.current_stable(600, SOURCE, "schedule")
        self.assertEqual(result, {"workflow": ".github/workflows/real-tools.yml", "run_id": 600,
                                  "run_attempt": 2, "source_commit": SOURCE, "source_tree": TREE})
        self.assertEqual(self.api.calls.count("actions/runs/600"), 2)
        self.assertIn("actions/runs/600/attempts/2/jobs?per_page=100&page=1", self.api.calls)
        self.assertEqual(CHECK.required_steps("Scheduled current stable yt-dlp"), SCHEDULED_STEPS)

    def test_dispatch_requires_both_tool_jobs_on_main(self):
        self.run_record["event"] = "workflow_dispatch"
        pinned = self.jobs[2]
        with self.assertRaises(CHECK.Refusal):
            self.verifier.current_stable(600, SOURCE, "workflow_dispatch")
        pinned.update(conclusion="success", steps=[
            {"name": name, "status": "completed", "conclusion": "success"}
            for name in sorted(CHECK.required_steps(pinned["name"]))
        ])
        result = self.verifier.current_stable(600, SOURCE, "workflow_dispatch")
        self.assertEqual((result["source_tree"], result["run_attempt"]), (TREE, 2))
        with patch.object(CHECK.signal, "signal"), patch.object(CHECK, "GitHub", return_value=self.api), \
                patch.object(CHECK, "Verifier", return_value=self.verifier), \
                patch.object(sys, "argv", ["ci-validation", "verify-dispatch", "--commit", SOURCE, "--run-id", "600"]), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(CHECK.main(), 0)
            self.assertEqual(json.loads(output.getvalue()), result)
        for job in self.jobs:
            step = job["steps"][0]
            with self.subTest(job=job["name"]), patch.dict(step, conclusion="skipped"), self.assertRaises(CHECK.Refusal):
                self.verifier.current_stable(600, SOURCE, "workflow_dispatch")
        for field, value in (("head_branch", "feature"), ("event", "pull_request"), ("event", "schedule")):
            with self.subTest(field=field, value=value), patch.dict(self.run_record, {field: value}), self.assertRaises(CHECK.Refusal):
                self.verifier.current_stable(600, SOURCE, "workflow_dispatch")
        with self.assertRaises(CHECK.Refusal):
            self.verifier.current_stable(600, SOURCE, "push")

    def test_case_can_run_again_with_a_fresh_result(self):
        case = ScheduledProofTests("test_complete_attempt_binds_source_and_rechecks_run")
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                result = unittest.TestResult()
                case.run(result)
                self.assertTrue(result.wasSuccessful(), (result.failures, result.errors))
                self.assertEqual(result.testsRun, 1)
                self.assertEqual((result.skipped, result.expectedFailures), ([], []))
                self.assertEqual(case.api.calls.count("actions/runs/600"), 2)

    def test_additional_steps_must_have_a_name(self):
        step = {"name": "Post checkout", "status": "completed", "conclusion": "success"}
        self.jobs[1]["steps"].extend([step, step.copy()])
        self.verifier.current_stable(600, SOURCE, "schedule")
        for name in (None, 42, "", " ", []):
            with (self.subTest(name=name), patch.dict(step, name=name),
                  self.assertRaisesRegex(CHECK.Refusal, "Invalid qualification step name")):
                self.verifier.current_stable(600, SOURCE, "schedule")

    def test_required_weekly_steps_must_each_succeed_exactly_once(self):
        original = copy.deepcopy(self.jobs[1]["steps"])
        for name in sorted(SCHEDULED_STEPS):
            for variant in ("missing", "duplicate", "failure", "skipped", "incomplete"):
                with self.subTest(step=name, variant=variant):
                    steps = copy.deepcopy(original)
                    item = next(step for step in steps if step["name"] == name)
                    if variant == "missing":
                        steps.remove(item)
                    elif variant == "duplicate":
                        steps.append(copy.deepcopy(item))
                    elif variant == "incomplete":
                        item["status"] = "in_progress"
                    else:
                        item["conclusion"] = variant
                    self.jobs[1]["steps"] = steps
                    with self.assertRaisesRegex(CHECK.Refusal, "steps are missing or duplicated|step failed"):
                        self.verifier.current_stable(600, SOURCE, "schedule")
        self.jobs[1]["steps"] = original

    def test_identity_and_required_job_inventory_cannot_be_replaced_by_green_status(self):
        original = copy.deepcopy(self.jobs)
        for variant in ("missing-identity", "wrong-source", "missing-shared-job", "duplicate-job",
                        "shared-job-skipped", "pinned-job-ran", "other-run", "empty-steps", "failed-identity"):
            with self.subTest(variant=variant):
                self.jobs[:] = copy.deepcopy(original)
                if variant == "missing-identity":
                    self.jobs.pop(0)
                elif variant == "wrong-source":
                    self.jobs[0]["name"] = CHECK.IDENTITY_PREFIX + OTHER
                elif variant == "missing-shared-job":
                    self.jobs.pop(1)
                elif variant == "duplicate-job":
                    self.jobs.append(copy.deepcopy(self.jobs[1]))
                elif variant == "shared-job-skipped":
                    self.jobs[1]["conclusion"] = "skipped"
                elif variant == "pinned-job-ran":
                    self.jobs[2]["conclusion"] = "success"
                elif variant == "other-run":
                    self.jobs[1]["run_id"] = 601
                elif variant == "empty-steps":
                    self.jobs[1]["steps"] = []
                else:
                    self.jobs[0]["steps"][0]["conclusion"] = "failure"
                with self.assertRaises(CHECK.Refusal):
                    self.verifier.current_stable(600, SOURCE, "schedule")

    def test_run_provenance_and_attempt_are_checked(self):
        for field, value in (("id", 601), ("head_sha", OTHER), ("workflow_id", 9),
                             ("path", ".github/workflows/other.yml"), ("event", "workflow_dispatch"),
                             ("head_branch", "feature"), ("status", "in_progress"), ("conclusion", "failure"),
                             ("run_attempt", 0), ("repository", {"full_name": "other/repo"}),
                             ("head_repository", {"full_name": "other/repo"}),
                             ("created_at", "2026-09-12T11:30:00Z"),
                             ("updated_at", "2026-09-13T11:00:00Z")):
            with self.subTest(field=field):
                original = self.run_record[field]
                self.run_record[field] = value
                with self.assertRaises(CHECK.Refusal):
                    self.verifier.current_stable(600, SOURCE, "schedule")
                self.run_record[field] = original

    def test_incomplete_pagination_and_changed_latest_attempt_are_refused(self):
        original = self.api.responses["actions/runs/600/attempts/2/jobs?per_page=100&page=1"]
        self.api.responses["actions/runs/600/attempts/2/jobs?per_page=100&page=1"] = {"jobs": self.jobs * 34}
        with self.assertRaisesRegex(CHECK.Refusal, "pagination"):
            self.verifier.current_stable(600, SOURCE, "schedule")
        self.api.responses["actions/runs/600/attempts/2/jobs?per_page=100&page=1"] = original
        for field, value in (("run_attempt", 3), ("conclusion", "failure"), ("head_sha", OTHER),
                             ("event", "workflow_dispatch"), ("updated_at", "2026-09-12T11:30:00Z")):
            with self.subTest(field=field):
                reads = []

                def change_run(result):
                    reads.append(True)
                    if len(reads) == 2:
                        result[field] = value
                    return result

                self.api.transforms["actions/runs/600"] = change_run
                with self.assertRaises(CHECK.Refusal):
                    self.verifier.current_stable(600, SOURCE, "schedule")
                self.assertEqual(len(reads), 2)

    def test_release_asset_inventory_preserves_history_and_requires_exact_fedora_rpm(self):
        code = (PROJECT / "scripts/release/release-evidence-qualification.sh").read_text(encoding="utf-8")
        functions = []
        for name in ("fail_qualification", "assert_asset_inventory"):
            start = code.index(name + "() {")
            functions.append(code[start:code.index("\n}", start) + 2])
        script = "\n".join(functions) + '\nassert_asset_inventory "$1" "$2"'
        project = "yt-dlp-aria2-downloader-gui"
        for version, fedora, historical in (("2.4.5", 44, True), ("2.4.6", 45, False)):
            arch = "noarch" if historical else "x86_64"
            rpm = f"{project}-{version}-1.fc{fedora}.{arch}.rpm"
            deb = f"{project}_{version}-1_all.deb"
            assets = ["SHA256SUMS", "RPM-GPG-KEY-OscarFrog", "install-fedora.sh", f"{project}-{version}.zip", rpm]
            if historical:
                assets.append(deb)
            cases = [(assets, 0), ([a for a in assets if a != "RPM-GPG-KEY-OscarFrog"], 65),
                     (assets + [rpm], 65), (assets + ["unexpected"], 65)]
            if not historical:
                cases.extend(((assets + [deb], 65), (assets[:-1] + [rpm.replace("fc45", "fc44")], 65),
                              (assets[:-1] + [rpm.replace("x86_64", "noarch")], 65)))
            for inventory, expected in cases:
                with self.subTest(version=version, inventory=inventory), tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "inventory"
                    path.write_text("\n".join(inventory) + "\n", encoding="ascii")
                    result = subprocess.run(["bash", "-c", script, "bash", str(path), f"v{version}"],
                                            capture_output=True, timeout=5)
                    self.assertEqual(result.returncode, expected, result.stderr)

    def test_release_collector_propagates_refusal_and_binds_selected_event(self):
        """Check both freshness gates and the verifier receipt before accepting a result."""
        text = (PROJECT / "scripts/release/release-evidence-qualification.sh").read_text(encoding="utf-8")
        functions = []
        for name in ("fail_qualification", "select_latest_tool_run",
                     "verify_real_tools_run", "fetch_tool_run", "collect_tool_runs", "write_tool_run_line"):
            start = text.index(name + "() {\n")
            end = text.index("\n}\n", start) + 3
            functions.append(text[start:end])
        script = "\n".join(functions) + r'''
PROJECT_DIR=/fixture
GH_TOKEN=fixture-token
real_tools_run=unpublished
shfmt_run=unpublished
retry_qualification_capture() {
    [[ $# == 16 && $2 == gh && $3 == run && $4 == list && $5 == -R &&
       $6 == OscarFrog/yt-dlp-aria2-downloader-gui && $7 == --workflow &&
       ${9} == --branch && ${10} == main && ${11} == --status && ${12} == success &&
       ${13} == --limit && ${14} == 20 && ${15} == --json &&
       ${16} == databaseId,workflowName,event,status,conclusion,headBranch,headSha,createdAt,url ]] || return 99
    case "$8" in
        real-tools.yml) local id=600 sha=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb ;;
        shfmt-update.yml) local id=601 sha=cccccccccccccccccccccccccccccccccccccccc ;;
        *) return 64 ;;
    esac
    printf '[{"databaseId":%s,"headSha":"%s","event":"%s","headBranch":"main","status":"completed","conclusion":"success"}]' "$id" "$sha" "$TRIGGER"
}
assert_tool_run_fresh() {
    [[ $# == 3 && $3 == 14 ]] || return 99
    case "$2" in
        real-tools.yml) local expected=600 ;;
        shfmt-update.yml) local expected=601 ;;
        *) return 99 ;;
    esac
    jq -se --argjson id "$expected" 'length == 1 and .[0].databaseId == $id' <<<"$1" >/dev/null || return 99
    if [[ $2 == "$REFUSE_WORKFLOW" ]]; then
        printf 'refused %s\n' "$2" >&2 || return 99
        return 65
    fi
}
python3() {
    printf '%s\0' "$#" "$@" >>"${CHECK_ARGV}" || return 99
    printf '{"run_attempt":2,"source_commit":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","source_tree":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"}' || return 99
    printf '%s\0' "${CHECK_STATUS}" >>"${CHECK_ARGV}" || return 99
    return "${CHECK_STATUS}"
}
if collect_tool_runs OscarFrog/yt-dlp-aria2-downloader-gui 14 real_tools_run shfmt_run; then
    [[ ${CHECK_STATUS} == 0 && -z ${REFUSE_WORKFLOW} ]] || exit 1
    jq -se --arg event "$TRIGGER" 'length == 1 and .[0] == {
        databaseId:600, headSha:"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        event:$event, headBranch:"main", status:"completed", conclusion:"success",
        qualification:{run_attempt:2, source_commit:"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                       source_tree:"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"}
    }' <<<"${real_tools_run}" >/dev/null || exit 1
    jq -se --arg event "$TRIGGER" 'length == 1 and .[0] == {
        databaseId:601, headSha:"cccccccccccccccccccccccccccccccccccccccc",
        event:$event, headBranch:"main", status:"completed", conclusion:"success"
    }' <<<"${shfmt_run}" >/dev/null || exit 1
    line=$(write_tool_run_line "shfmt updater" "${shfmt_run}") || exit 1
    [[ $line == *"(main, $TRIGGER)"* ]]
else
    status=$?
    [[ ${CHECK_STATUS} != 0 || -n ${REFUSE_WORKFLOW} ]] || exit 1
    [[ ${status} == 65 && ${real_tools_run} == unpublished && ${shfmt_run} == unpublished ]]
fi
'''
        cases = [(0, "", "schedule"), (0, "", "workflow_dispatch"), (17, "", "workflow_dispatch"),
                 (0, "real-tools.yml", "workflow_dispatch"), (0, "shfmt-update.yml", "workflow_dispatch")]
        for status, refusal, trigger in cases:
            with (self.subTest(status=status, refusal=refusal, trigger=trigger),
                  tempfile.TemporaryDirectory() as temporary):
                journal = Path(temporary) / "python-argv"
                environment = dict(os.environ, CHECK_STATUS=str(status), CHECK_ARGV=str(journal),
                                   REFUSE_WORKFLOW=refusal, TRIGGER=trigger)
                result = subprocess.run(["bash", "-c", script], env=environment,
                                        capture_output=True, timeout=10, check=False)
                if refusal == "real-tools.yml":
                    self.assertFalse(os.path.lexists(journal))
                else:
                    self.assertTrue(journal.is_file(), "Tool verifier was never invoked")
                    command = b"verify-dispatch" if trigger == "workflow_dispatch" else b"verify-schedule"
                    self.assertEqual(
                        journal.read_bytes().split(b"\0"),
                        [b"7", b"-I", b"/fixture/scripts/ci-validation.py", command,
                         b"--commit", SOURCE.encode("ascii"), b"--run-id", b"600",
                         str(status).encode("ascii"), b""],
                        "Incomplete verifier receipt",
                    )
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                self.assertEqual(result.stdout, b"")
                if status:
                    self.assertEqual(result.stderr,
                                     b"FAIL: current-stable qualification was refused.\n")
                else:
                    expected_error = f"refused {refusal}\n".encode("ascii") if refusal else b""
                    self.assertEqual(result.stderr, expected_error)


class ScheduleDateTests(unittest.TestCase):
    """Exercise the real Bash selection/date boundary with an independent clock."""

    REFERENCE_EPOCH = 1790856000  # 2026-10-01T12:00:00Z

    @classmethod
    def setUpClass(cls):
        source = (PROJECT / "scripts/release/release-evidence-qualification.sh").read_text(encoding="utf-8")
        functions = []
        for name in ("fail_qualification", "usage", "parse_qualification_arguments",
                     "select_latest_tool_run", "assert_tool_run_fresh"):
            start = source.index(name + "() {\n")
            end = source.index("\n}\n", start) + 3
            functions.append(source[start:end])
        cls.functions = "\n".join(functions)

    def test_report_path_accepts_one_optional_argument(self):
        script = "set -Eeuo pipefail\n" + self.functions + r"""
DEFAULT_MAX_SCHEDULE_AGE_DAYS=14
parse_qualification_arguments tag sha report age "$@"
printf '%s' "$report"
"""
        for extras, code, output in (
                ([], 0, ""), ([""], 0, ""), (["two words.md"], 0, "two words.md"),
                (["two", "words.md"], 64, ""), (["one.md", ""], 64, "")):
            with self.subTest(arguments=extras):
                result = subprocess.run(
                    ["/usr/bin/bash", "-c", script, "input", "v1.2.3", "0" * 40, *extras],
                    env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=5,
                )
                self.assertEqual((result.returncode, result.stdout), (code, output))
                if code:
                    self.assertTrue(result.stderr.startswith("Usage: scripts/release/"))
                else:
                    self.assertEqual(result.stderr, "")

    def test_report_directory_is_rejected_before_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "scripts/release/release-evidence-qualification.sh"
            script.parent.mkdir(parents=True)
            shutil.copyfile(PROJECT / script.relative_to(root), script)
            caller = root / "caller"
            caller.mkdir()
            (caller / "only-here").mkdir()
            (root / "existing.md").write_bytes(b"keep")
            work = root / "work"
            work.mkdir()
            for name in ("gh", "git"):
                tool = root / name
                tool.write_text('#!/bin/sh\nprintf "%s\\n" "${0##*/}" >>"$JOURNAL"\necho invalid\n', encoding="ascii")
                tool.chmod(0o755)
            journal = root / "calls"
            env = {"PATH": str(root) + os.pathsep + os.defpath, "JOURNAL": str(journal), "TMPDIR": str(work)}
            for path, is_directory in (("scripts", True), ("absent/", True), (str(caller), True),
                                       ("only-here", False), ("existing.md", False), ("new/name.md", False),
                                       ("", False), (None, False)):
                with self.subTest(path=path):
                    journal.write_bytes(b"")
                    args = ["/usr/bin/bash", str(script), "v1.2.3", "0" * 40]
                    if path is not None:
                        args.append(path)
                    result = subprocess.run(args, cwd=caller, env=env, capture_output=True, timeout=5)
                    expected = (b"FAIL: REPORT_FILE must name a file, not a directory.\n" if is_directory
                                else b"FAIL: unable to resolve GitHub repository nameWithOwner.\n")
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (65, b"", expected))
                    self.assertEqual(journal.read_bytes(), b"" if is_directory else b"gh\n")
                    self.assertEqual(list(work.iterdir()), [])
                    self.assertEqual((root / "existing.md").read_bytes(), b"keep")
                    for directory in ("absent", "new", "qualification-evidence"):
                        self.assertFalse((root / directory).exists())

    @staticmethod
    def run_record(**changes):
        record = dict(databaseId=123, headBranch="main", event="schedule", status="completed", conclusion="success",
                      createdAt="2026-09-30T12:00:00Z")
        record.update(changes)
        return record

    def check_records(self, records, zone="UTC", reference=None, *, clock_status=None, max_days=14):
        """Evaluate the conditional caller with a fixed, optionally failing reference clock."""
        # Only the reference clock is replaced. GNU date still performs every
        # candidate conversion; no production clock override is introduced.
        script = "set -Eeuo pipefail\n" + self.functions + r'''
REFERENCE_EPOCH=$2
CLOCK_STATUS=$3
date() {
    if [[ $# == 1 && $1 == +%s ]]; then
        printf '%s\n' "${REFERENCE_EPOCH}" || return 99
        if [[ -n ${CLOCK_STATUS} ]]; then
            printf 'clock reached\n' >&2 || return 99
            return "${CLOCK_STATUS}"
        fi
    else
        command date "$@"
    fi
}
selected=$(select_latest_tool_run "$1")
# The conditional also proves refusals do not depend on caller errexit.
if assert_tool_run_fresh "${selected}" shfmt-update.yml "$4"; then
    printf '%s\n' "${selected}"
else
    exit "$?"
fi
'''
        environment = dict(os.environ, TZ=zone, LC_ALL="C")
        environment.pop("BASH_ENV", None)
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", script, "schedule-date-fixture",
             json.dumps(records), str(self.REFERENCE_EPOCH if reference is None else reference),
             "" if clock_status is None else str(clock_status), str(max_days)],
            capture_output=True, text=True, timeout=5, check=False, env=environment,
        )

    def assert_invalid_timestamp(self, result):
        """Check the same completed process for the expected refusal and no publication."""
        self.assertNotEqual(result.returncode, 0, "invalid timestamp was accepted")
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid createdAt timestamp", result.stderr)

    def test_missing_empty_and_non_string_dates_are_rejected(self):
        missing = self.run_record()
        del missing["createdAt"]
        self.assert_invalid_timestamp(self.check_records([missing]))
        for value in (None, "", " ", "\t\n", False, True, 0, 1790856000, [], {}):
            with self.subTest(value=value):
                record = self.run_record(createdAt=value)
                self.assert_invalid_timestamp(self.check_records([record]))

    def test_relative_partial_and_unzoned_dates_are_rejected(self):
        for value in (
            "2026-10-01T12:00:00Z yesterday", "2026-10-01T12:00:00Z -1 day",
            "yesterday", "now", "2026-09-30", "2026-09-30T12:00:00",
            "2026-09-30 12:00:00Z", "2026-9-30T12:00:00Z", "2026-09-30T12:00:00UTC",
            " 2026-09-30T12:00:00Z", "2026-09-30T12:00:00Z ",
            "2026-09-30T12:00:00Z\n", "2026-09-30T12:00:00Z\x00",
            "2026-09-30T12:00:00.1234567890Z", "2026-09-30T12:00:00.Z",
            "2026-09-30T12:00:00Zjunk", "junk2026-09-30T12:00:00Z",
        ):
            with self.subTest(value=value):
                record = self.run_record(createdAt=value)
                self.assert_invalid_timestamp(self.check_records([record]))

    def test_impossible_calendar_clock_and_offsets_are_rejected(self):
        for value in (
            "2026-02-29T12:00:00Z", "2026-02-30T12:00:00Z", "2026-04-31T12:00:00Z",
            "2026-00-30T12:00:00Z", "2026-13-30T12:00:00Z", "2026-09-00T12:00:00Z",
            "2026-09-31T12:00:00Z", "2026-09-30T24:00:00Z", "2026-09-30T12:60:00Z",
            "2026-09-30T12:00:60Z", "2026-09-30T12:00:00+24:00",
            "2026-09-30T12:00:00+00:60", "2026-09-30T12:00:00-99:00",
        ):
            with self.subTest(value=value):
                record = self.run_record(createdAt=value)
                self.assert_invalid_timestamp(self.check_records([record]))

    def test_absolute_timezone_and_fraction_variants_are_accepted(self):
        for value in (
            "2026-09-30T12:00:00Z", "2026-09-30T12:00:00+00:00",
            "2026-09-30T12:00:00-00:00", "2026-09-30T17:30:00+05:30",
            "2026-09-30T04:00:00-08:00", "2026-09-30T12:00:00.1Z",
            "2026-09-30T12:00:00.123456Z", "2026-09-30T12:00:00.123456789Z",
            "2026-09-30T17:30:00.123456789+05:30",
        ):
            with self.subTest(value=value):
                record = self.run_record(createdAt=value)
                result = self.check_records([record])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), record, "Wrong selected schedule")

    def test_leap_day_is_valid_in_a_leap_year(self):
        reference = int(datetime(2024, 3, 1, 12, tzinfo=timezone.utc).timestamp())
        record = self.run_record(createdAt="2024-02-29T12:00:00Z")
        result = self.check_records([record], reference=reference)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout, "Missing selected schedule")
        self.assertEqual(json.loads(result.stdout), record)

    def test_exact_freshness_boundaries_are_timezone_independent(self):
        """Require the original selected record or a precise refusal in every timezone."""
        # POSIX TZ rules do not silently fall back to UTC when tzdata is absent.
        for zone, offset in (("UTC0", "+0000"), ("HST10", "-1000"), ("JST-9", "+0900")):
            actual = subprocess.run(
                ["date", "-d", "@1790856000", "+%z"],
                env=dict(os.environ, TZ=zone, LC_ALL="C"), capture_output=True,
                text=True, timeout=5, check=False,
            )
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(actual.stdout.strip(), offset)
            for value, expected in (
                ("2026-09-17T12:00:00Z", 0),
                ("2026-09-17T12:00:01Z", 0),
                ("2026-09-17T11:59:59Z", 65),
                ("2026-10-01T12:00:00Z", 0),
                ("2026-10-01T12:00:01Z", 65),
                ("2026-09-17T17:30:00+05:30", 0),
                ("2026-09-17T17:29:59+05:30", 65),
                ("2026-09-17T04:00:00-08:00", 0),
                # Preserve the existing whole-second comparison, including
                # fractions in the boundary second; do not tighten freshness.
                ("2026-09-17T12:00:00.999999999Z", 0),
                ("2026-09-17T11:59:59.999999999Z", 65),
                ("2026-10-01T12:00:00.999999999Z", 0),
            ):
                with self.subTest(zone=zone, value=value):
                    record = self.run_record(createdAt=value)
                    result = self.check_records([record], zone=zone)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if expected:
                        self.assertEqual(result.stdout, "")
                        self.assertIn("older than 14 days", result.stderr)
                    else:
                        self.assertEqual(json.loads(result.stdout), record,
                                         "Wrong selected schedule")

    def test_reference_clock_refuses_invalid_seconds_and_late_errors(self):
        """A usable number followed by failure is not a trusted observation."""
        for clock, status in (
            (self.REFERENCE_EPOCH, 70), ("", 0), ("1790856000+0", 0),
            ("01790856000", 0), (self.REFERENCE_EPOCH + 2**64, 0),
        ):
            with self.subTest(clock=clock, status=status):
                result = self.check_records(
                    [self.run_record()], reference=clock, clock_status=status,
                )
                self.assertEqual(result.returncode, 65)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "clock reached\n"
                                 "FAIL: unable to read the reference clock for shfmt-update.yml.\n")

    def test_large_day_limit_cannot_wrap_or_admit_a_future_record(self):
        """Very large positive limits still preserve the direction of time."""
        record = self.run_record(createdAt="2026-08-01T12:00:00Z")
        result = self.check_records([record], max_days=2**64)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), record)
        future = self.run_record(createdAt="2026-10-01T12:00:01Z")
        result = self.check_records([future], max_days=2**64)
        self.assertEqual(result.returncode, 65)
        self.assertEqual(result.stdout, "")
        self.assertIn("older than", result.stderr)

    def test_rerun_metadata_does_not_refresh_original_creation(self):
        result = self.check_records([self.run_record(
            createdAt="2026-09-17T11:59:59Z", updatedAt="2026-10-01T12:00:00Z", runAttempt=2)])
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("older than 14 days", result.stderr)

    def test_tool_selection_requires_main_and_uses_api_order_across_triggers(self):
        manual = self.run_record(databaseId=124, event="workflow_dispatch")
        scheduled = self.run_record()
        excluded = [self.run_record(event="pull_request"), self.run_record(event="push"),
                    dict(manual, headBranch="feature"), dict(manual, headBranch=None),
                    dict(manual, conclusion="failure"), dict(manual, status="in_progress"),
                    self.run_record(conclusion="failure"), self.run_record(status="in_progress")]
        result = self.check_records(excluded)
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("no successful manual or scheduled run", result.stderr)
        for records in ([manual], [manual, scheduled], [scheduled, manual]):
            result = self.check_records(excluded + records)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), records[0])
        stale = dict(manual, createdAt="2026-09-01T12:00:00Z")
        self.assertEqual(self.check_records([stale, scheduled]).returncode, 65)
        earlier = self.run_record(databaseId=122, createdAt="2026-09-20T12:00:00Z")
        result = self.check_records(excluded + [earlier, self.run_record()])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), earlier)
        # Selection uses the first eligible success in API order; an
        # invalid selected timestamp must not fall back to an older success.
        self.assert_invalid_timestamp(self.check_records([self.run_record(createdAt="yesterday")]))
        result = self.check_records([self.run_record(createdAt="yesterday"), earlier])
        self.assert_invalid_timestamp(result)

    def test_removing_json_date_guard_is_detected_by_negative_witness(self):
        start = self.functions.index('    if ! created_at=$(jq -er --arg pattern ')
        end = self.functions.index('    if ! created_epoch=', start)
        mutant = (self.functions[:start] +
                  '    created_at=$(jq -r ".createdAt" <<<"${run_json}")\n' + self.functions[end:])
        witness = self.run_record(createdAt="2026-10-01T12:00:00Z yesterday")
        self.assert_invalid_timestamp(self.check_records([witness]))
        with patch.object(self, "functions", mutant):
            result = self.check_records([witness])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), witness)
        with self.assertRaisesRegex(AssertionError, "invalid timestamp was accepted"):
            self.assert_invalid_timestamp(result)


class PreflightTests(unittest.TestCase):
    @staticmethod
    def metadata():
        return {
            "protection_rules": [{"type": "required_reviewers", "prevent_self_review": False,
                                  "reviewers": [{"reviewer": {"login": "fixture-maintainer"}}]}],
            "can_admins_bypass": False,
            "deployment_branch_policy": {"custom_branch_policies": True},
        }

    # Keep argument boundaries, including empty arguments, across the shell calls.
    endpoint = "repos/fixture/project/environments/rpm-signing"
    headers = b"api\0-H\0Accept: application/vnd.github+json\0-H\0X-GitHub-Api-Version: fixture\0"
    request = b"6\0" + headers + endpoint.encode() + b"\0"
    snapshot = request + b"0\0"
    identity = snapshot + b"8\0" + headers + b"user\0--jq\0.login\0" + b"0\0"
    full_policy = (identity + b"9\0" + headers + endpoint.encode()
                   + b"/deployment-branch-policies\0--paginate\0--jq\0.branch_policies[]? | [.name,.type] | @tsv\0"
                   + b"0\0")
    snapshot_error = b"Error: unable to obtain a bounded rpm-signing policy snapshot.\n"

    def check_environment(self, metadata, *, api_failure=False, policy="v*\ttag", repeats=1, second=None):
        text = (PROJECT / "scripts/release/release-preflight.sh").read_text(encoding="utf-8")
        functions = []
        for name in ("fail", "api_capture", "verify_signing_environment"):
            start = text.index(name + "() {\n")
            end = text.index("\n}\n", start) + 3
            functions.append(text[start:end])
        script = "\n".join(functions) + r'''
set -Eeuo pipefail
API_VERSION=fixture
SIGNING_ENVIRONMENT=rpm-signing
gh() {
    local status=0
    printf '%s\0' "$#" "$@" >>"${CHECK_CALLS}" || return 99
    fixture_response "$@" || status=$?
    printf '%s\0' "${status}" >>"${CHECK_CALLS}" || return 99
    return "${status}"
}
fixture_response() {
    local endpoint=${6}
    case ${endpoint} in
        repos/fixture/project/environments/rpm-signing)
            if ((iteration == 1)) && [[ -n ${CHECK_SECOND} ]]; then
                command cat -- "${CHECK_SECOND}" || return 99
            else
                command cat -- "${CHECK_METADATA}" || return 99
            fi
            [[ ${CHECK_API_FAILURE} == false ]] || return 17
            ;;
        user) printf 'fixture-maintainer\n' ;;
        repos/fixture/project/environments/rpm-signing/deployment-branch-policies)
            printf '%s\n' "${CHECK_POLICY}"
            ;;
        *) return 99 ;;
    esac
}
for ((iteration = 0; iteration < CHECK_REPEATS; iteration++)); do
    verify_signing_environment fixture/project
done
'''
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "metadata.json"
            path.write_bytes(metadata if isinstance(metadata, bytes) else json.dumps(metadata).encode())
            following = root / "second.json"
            if second is not None:
                following.write_bytes(json.dumps(second).encode())
            trace = root / "calls"
            environment = dict(os.environ, CHECK_METADATA=str(path), CHECK_CALLS=str(trace),
                               CHECK_SECOND=str(following) if second is not None else "",
                               CHECK_API_FAILURE=str(api_failure).lower(), CHECK_POLICY=policy,
                               CHECK_REPEATS=str(repeats))
            result = subprocess.run(["bash", "-c", script], env=environment,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=False)
            return result, trace.read_bytes()

    def test_six_environment_fields_share_one_snapshot_and_a_new_call_reads_again(self):
        result, calls = self.check_environment(self.metadata(), repeats=2)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"")
        self.assertEqual(calls, self.full_policy * 2)
        result, calls = self.check_environment(self.metadata(), repeats=2,
                                               second=dict(self.metadata(), protection_rules=[]))
        self.assertEqual(calls, self.full_policy + self.snapshot)
        self.assertEqual(result.returncode, 65)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"Error: rpm-signing must have exactly one required-reviewers rule; found 0.\n")

    def test_environment_snapshot_preserves_every_policy_refusal(self):
        changes = (
            lambda data: data.update(protection_rules=[]),
            lambda data: data["protection_rules"].append(copy.deepcopy(data["protection_rules"][0])),
            lambda data: data["protection_rules"][0].update(reviewers=[]),
            lambda data: data["protection_rules"][0]["reviewers"].append({"reviewer": {"login": "another"}}),
            lambda data: data["protection_rules"][0]["reviewers"][0]["reviewer"].update(login="another"),
            lambda data: data["protection_rules"][0].update(prevent_self_review=True),
            lambda data: data.update(can_admins_bypass=True),
            lambda data: data["deployment_branch_policy"].update(custom_branch_policies=False),
        )
        reasons = (
            (self.snapshot, b"rpm-signing must have exactly one required-reviewers rule; found 0."),
            (self.snapshot, b"rpm-signing must have exactly one required-reviewers rule; found 2."),
            (self.snapshot, b"single-maintainer rpm-signing must have exactly one reviewer; found 0."),
            (self.snapshot, b"single-maintainer rpm-signing must have exactly one reviewer; found 2."),
            (self.identity, b"sole rpm-signing reviewer must match the authenticated maintainer: "
                            b"reviewer=another authenticated=fixture-maintainer"),
            (self.identity, b"single-maintainer rpm-signing must allow self-review."),
            (self.identity, b"rpm-signing must disable administrator protection-rule bypass."),
            (self.identity, b"rpm-signing must use selected custom deployment branch/tag policies."),
        )
        for change, (expected, reason) in zip(changes, reasons, strict=True):
            metadata = self.metadata()
            change(metadata)
            with self.subTest(policy=reason):
                result, calls = self.check_environment(metadata)
                self.assertEqual(result.returncode, 65, result.stderr.decode(errors="replace"))
                self.assertEqual(result.stdout, b"")
                self.assertEqual(calls, expected)
                self.assertEqual(result.stderr, b"Error: " + reason + b"\n")
        for policy, reason in (
            ("v*\tbranch", b"rpm-signing v* deployment policy must be a tag policy; found branch."),
            ("main\ttag", b"rpm-signing deployment policy must be exactly v*; found main."),
            ("v*\ttag\nmain\tbranch", b"rpm-signing must have exactly one deployment policy."),
            ("", b"rpm-signing has no selected deployment branch/tag policy."),
        ):
            with self.subTest(deployment_policy=policy):
                result, calls = self.check_environment(self.metadata(), policy=policy)
                self.assertEqual(result.returncode, 65)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(calls, self.full_policy)
                self.assertEqual(result.stderr, b"Error: " + reason + b"\n")

    def test_bounded_snapshot_refuses_malformed_types_and_failed_api_with_valid_output(self):
        document = json.dumps(self.metadata()).encode().ljust(65536)
        result, calls = self.check_environment(document)
        self.assertEqual(calls, self.full_policy)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        variants = [b"{", document + b" ", b"[" * 2000 + b"]" * 2000,
                    dict(self.metadata(), protection_rules="invalid"),
                    dict(self.metadata(), can_admins_bypass=0),
                    dict(self.metadata(), deployment_branch_policy=[])]
        for invalid in (0, "false", [], {}):
            metadata = self.metadata()
            metadata["protection_rules"][0]["prevent_self_review"] = invalid
            variants.append(metadata)
        for control in ("\n", "\r", "\0", "\t", "\x7f"):
            metadata = self.metadata()
            metadata["protection_rules"][0]["reviewers"][0]["reviewer"]["login"] = "fixture-" + control + "maintainer"
            variants.append(metadata)
        for index, metadata in enumerate(variants):
            with self.subTest(metadata=index):
                result, calls = self.check_environment(metadata)
                self.assertEqual(calls, self.snapshot)
                self.assertEqual(result.returncode, 65)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(result.stderr, b"Error: malformed or oversized rpm-signing environment metadata.\n"
                                 + self.snapshot_error)
        result, calls = self.check_environment(self.metadata(), api_failure=True)
        self.assertEqual(calls, self.request + b"17\0")
        self.assertEqual(result.returncode, 65)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr,
                         b"Error: unable to query rpm-signing environment metadata.\n" + self.snapshot_error)


class SigningSecretReplayTests(unittest.TestCase):
    """Exercise signer policy, not cryptography, using the actual workflow block."""

    PRIMARY = "7B54065FE061E78ED2C96252E3BE996196ABEA7F"
    SUBKEY = "1F5B769CE48A08AAC0A7D9DDECC9894B41830245"

    @staticmethod
    def key_record(kind, *, capabilities="", secret="", fingerprint=""):
        """Build one colon record with independent fingerprint, capability and secret fields."""
        fields = [""] * 16
        fields[0], fields[1] = kind, "u"
        fields[9], fields[11], fields[14] = fingerprint, capabilities, secret
        return ":".join(fields)

    # Restrict external commands to the utilities required by the extracted step.
    # Record only fixed labels, even on an argument mismatch in the EXIT trap.
    TOOLS = r'''readonly fixture_src="unsigned/${TEST_FILE:?}" fixture_dst="dist/${TEST_FILE}"
readonly primary="${RPM_SIGNING_FINGERPRINT:?}" subkey="${RPM_SIGNING_SUBKEY_FINGERPRINT:?}"

invalid_call() {
    printf 'invalid\n' >>"${SIGNER_CALL_LOG:?}"
    return 64
}

# The actual word count separates the received argv from the expected words.
expect_call() {
    local event=$1 argc=$2 word
    shift 2
    local -a actual=("${@:1:argc}")
    shift "${argc}"
    if (($# != argc)); then
        invalid_call
        return 64
    fi
    for word in "${actual[@]}"; do
        if [[ ${word} != "$1" ]]; then
            invalid_call
            return 64
        fi
        shift
    done
    printf '%s\n' "${event}" >>"${SIGNER_CALL_LOG}"
}

rpm() {
    local path=${5:-} phase=initial
    [[ ${LC_ALL:-} == C ]] || return 64
    if [[ ${path} == "${fixture_dst}" ]]; then
        phase=final
        [[ ! -e ${passphrase_file:?} ]] || return 64
    elif [[ ${path} != "${fixture_src}" ]]; then
        return 64
    fi
    case ${3:-} in
        '%{NEVRA}')
            expect_call identity "$#" "$@" -qp --qf '%{NEVRA}' -- "${fixture_src}" || return 64
            printf '%s\n' "${TEST_PACKAGE_NEVRA:?}"
            ;;
        '%{rpmformat}\n')
            expect_call "${phase}-format" "$#" "$@" -qp --qf '%{rpmformat}\n' -- "${path}" || return 64
            printf '4\n'
            ;;
        '%|OPENPGP?{signed}:{unsigned}|\n')
            expect_call "${phase}-signature" "$#" "$@" -qp --qf '%|OPENPGP?{signed}:{unsigned}|\n' -- "${path}" || return 64
            if [[ ${phase} == final ]]; then
                printf 'fixture signed\n' | cmp -s -- - "${path}" || return 64
                printf 'signed\n'
            else
                printf 'unsigned\n'
            fi
            ;;
        *) invalid_call ;;
    esac
}

gpg() {
    [[ ! -v RPM_SIGNING_PRIVATE_KEY_B64 && ! -v RPM_SIGNING_PASSPHRASE &&
        ${GNUPGHOME:?} == "${TMPDIR}"/* && -d ${GNUPGHOME} ]] || return 64
    case ${2:-} in
        --import)
            expect_call import "$#" "$@" --batch --import "${key_file:?}" || return 64
            printf 'inert fixture' | cmp -s -- - "${key_file}"
            ;;
        --with-colons)
            [[ ! -e ${key_file} ]] || return 64
            expect_call list "$#" "$@" --batch --with-colons --list-secret-keys --fingerprint "${primary}" || return 64
            printf '%s\n' "${SIGNER_LISTING:?}"
            ;;
        --armor)
            expect_call export "$#" "$@" --batch --armor --export "${primary}" || return 64
            printf 'inert public key fixture\n'
            ;;
        *) invalid_call ;;
    esac
}

rpmkeys() {
    local ring="${GNUPGHOME}/rpm-keyring"
    local -a isolated=(
        --define '_keyring fs'
        --define "_keyringpath ${ring}"
        --define "_keyring_lockpath ${ring}/.keyring.lock"
        --define "_rpmlock_path ${ring}/.rpm.lock"
    )
    [[ -d ${ring} ]] || return 64
    case ${9:-} in
        --import)
            expect_call trust "$#" "$@" "${isolated[@]}" --import "${public_key:?}" || return 64
            printf 'inert public key fixture\n' | cmp -s -- - "${public_key}"
            ;;
        --checksig) expect_call verify "$#" "$@" "${isolated[@]}" --checksig "${fixture_dst}" ;;
        *) invalid_call ;;
    esac
}

gpgconf() {
    [[ -d ${GNUPGHOME:-} && ${GNUPGHOME} == "${TMPDIR}"/* ]] || return 64
    expect_call stop "$#" "$@" --homedir "${GNUPGHOME}" --kill gpg-agent
}

rpmsign() {
    expect_call sign "$#" "$@" --addsign --key-id "${subkey}" \
        --define '_openpgp_sign gpg' --define "_gpg_path ${GNUPGHOME}" \
        --define "_gpg_sign_cmd_extra_args --batch --pinentry-mode loopback --passphrase-file ${passphrase_file}" \
        "${fixture_dst}" || return 64
    [[ ${GPG_TTY:-} == /dev/null && ! ${fixture_src} -ef ${fixture_dst} ]] || return 64
    printf 'inert fixture passphrase' | cmp -s -- - "${passphrase_file}" || return 64
    cmp -s -- "${fixture_src}" "${fixture_dst}" || return 64
    printf 'fixture signed\n' >"${fixture_dst}"
}
'''

    PACKAGE = "yt-dlp-aria2-downloader-gui-2.4.6-1.fc45.x86_64"
    UNSIGNED = b"inert package; never processed by real RPM tools\n"
    IDENTITY = (b"Error: release RPM filename or header differs from the expected "
                b"Fedora 45 x86_64 package.\n")
    OFFLINE = (b"Error: primary private signing key material must remain offline; "
               b"configure an export-secret-subkeys bundle.\n")
    MALFORMED = b"Error: signing secret must contain exactly one primary certificate; found 0\n"

    def signer_environment(self, root, filename, header, state):
        """Keep the signing replay offline with a fresh command path and inert key records."""
        scratch = root / "scratch"
        scratch.mkdir()
        binary = root / "bin"
        binary.mkdir()
        for utility in ("awk", "base64", "chmod", "cmp", "cp", "mkdir", "mktemp", "rm"):
            (binary / utility).symlink_to(Path("/usr/bin") / utility)
        listing = "\n".join((
            self.key_record("sec", capabilities="c", secret=state),
            self.key_record("fpr", fingerprint=self.PRIMARY),
            self.key_record("ssb", capabilities="s", secret="+"),
            self.key_record("fpr", fingerprint=self.SUBKEY),
        )) if state != "malformed" else "not:a:secret:key:listing"
        return {
            "HOME": str(root), "PATH": str(binary), "TMPDIR": str(scratch), "TEST_FILE": filename,
            "SIGNER_LISTING": listing, "SIGNER_CALL_LOG": str(root / "signer-calls"),
            "TEST_PACKAGE_NEVRA": header, "RELEASE_TAG": "v2.4.6",
            "RPM_SIGNING_FINGERPRINT": self.PRIMARY,
            "RPM_SIGNING_SUBKEY_FINGERPRINT": self.SUBKEY,
            "RPM_SIGNING_PRIVATE_KEY_B64": "aW5lcnQgZml4dHVyZQ==",
            "RPM_SIGNING_PASSPHRASE": "inert fixture passphrase",
        }

    def test_only_an_offline_primary_secret_reaches_the_signer(self):
        """Match the exact refusal or the complete signed-copy transaction and agent shutdown."""
        block = VersionBoundaryTests.step("release.yml", "Sign exact release RPM with OpenPGP")
        wrong_nevra = self.PACKAGE.replace("x86_64", "noarch")
        wrong_epoch = self.PACKAGE.replace("-2.4.6-", "-1:2.4.6-")
        cases = [
            ("#", self.PACKAGE, self.PACKAGE, b""),
            ("+", self.PACKAGE, self.PACKAGE, self.OFFLINE),
            ("D2760001240102000005000012340000", self.PACKAGE, self.PACKAGE, self.OFFLINE),
            ("", self.PACKAGE, self.PACKAGE, self.OFFLINE),
            ("malformed", self.PACKAGE, self.PACKAGE, self.MALFORMED),
            ("#", wrong_nevra, self.PACKAGE, self.IDENTITY),
            ("#", self.PACKAGE, wrong_nevra, self.IDENTITY),
            ("#", wrong_epoch, self.PACKAGE, self.IDENTITY),
        ]
        for state, header, filename, diagnostic in cases:
            with (
                self.subTest(primary_secret_state=state, header=header, filename=filename),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                (root / "unsigned").mkdir()
                original = root / "unsigned" / f"{filename}.rpm"
                original.write_bytes(self.UNSIGNED)
                result = subprocess.run(
                    ["/usr/bin/bash", "-c", self.TOOLS + block], cwd=root,
                    env=self.signer_environment(root, original.name, header, state),
                    capture_output=True, timeout=15, check=False,
                )
                # Compare bytes privately. Never echo the signer streams on failure.
                self.assertEqual(result.returncode, 65 if diagnostic else 0, "signer exit")
                self.assertTrue(result.stdout == b"", "unexpected stdout")
                self.assertTrue(result.stderr == diagnostic, "wrong signer diagnostic")
                expected = b"identity\n"
                if diagnostic != self.IDENTITY:
                    expected += b"initial-format\ninitial-signature\nimport\nlist\n"
                    if not diagnostic:
                        expected += b"export\ntrust\nsign\nfinal-format\nfinal-signature\nverify\n"
                    expected += b"stop\n"
                calls = root / "signer-calls"
                self.assertTrue(calls.is_file() and calls.read_bytes() == expected,
                                "signer call sequence")
                self.assertTrue(original.read_bytes() == self.UNSIGNED, "unsigned input changed")
                if diagnostic:
                    # Inspect the directory entry, including dangling links.
                    # Failed enumeration must not count as an absent publication.
                    self.assertFalse("dist" in os.listdir(root),
                                     "rejected state prepared a signed publication")
                else:
                    self.assertTrue(
                        (root / "dist" / original.name).read_bytes() == b"fixture signed\n",
                        "signed output",
                    )
                self.assertFalse(any((root / "scratch").iterdir()), "signing cleanup")


class WorkflowContractTests(unittest.TestCase):
    # Workflow, job, minute limits for the job, setup, update, and the install timeout argument.
    MEDIA_BUDGETS = (
        ("real-tools.yml", "pinned-local-media", 65, 8),
        ("real-tools.yml", "current-stable-local-media", 65, 8),
        ("release.yml", "release-runtime", 50, 8),
    )
    @staticmethod
    def workflow(filename):
        return (PROJECT / ".github/workflows" / filename).read_text(encoding="utf-8")

    @staticmethod
    def jobs(text):
        # Parse only the repository's established two-space job/needs layout;
        # actionlint separately validates full YAML and expression semantics.
        section = text.split("\njobs:\n", 1)[1]
        matches = list(re.finditer(r"(?m)^  ([a-z][a-z0-9-]*):\s*$", section))
        return {match.group(1): section[match.end():matches[index + 1].start()
                                      if index + 1 < len(matches) else len(section)]
                for index, match in enumerate(matches)}

    @staticmethod
    def dependencies(job):
        inline = re.search(r"(?m)^    needs: ([a-z][a-z0-9-]*)$", job)
        if inline:
            return {inline.group(1)}
        block = re.search(r"(?m)^    needs:\n((?:      - [a-z][a-z0-9-]*\n)+)", job)
        if block:
            return set(re.findall(r"- ([a-z][a-z0-9-]*)", block.group(1)))
        sequence = re.search(r"(?m)^    needs: \[([a-z0-9, -]+)\]$", job)
        return {part.strip() for part in sequence.group(1).split(",")} if sequence else set()

    def assert_media_provisioning_budgets(self, text, job_name, expected_minutes, setup):
        job = self.jobs(text)[job_name]
        minutes = int(re.search(r"(?m)^    timeout-minutes: (\d+)$", job).group(1))
        self.assertEqual(minutes, expected_minutes)
        steps = re.split(r"(?m)^      - ", job)[1:]
        budget_seconds = 0
        tests_seconds = 0
        for step in steps:
            explicit = re.search(r"(?m)^        timeout-minutes: (\d+)$", step)
            if explicit:
                budget_seconds += int(explicit.group(1)) * 60
            else:
                bounded = re.findall(r"timeout --signal=TERM --kill-after=10s ([0-9]+)m \\\n", step)
                self.assertEqual(len(bounded), 1, "Every media step needs one bounded deadline: " + step)
                duration = int(bounded[0]) * 60 + 10
                budget_seconds += duration
                tests_seconds += duration
        self.assertGreaterEqual(minutes * 60, budget_seconds + 120)
        expected_tests = {"release-runtime": 33 * 60 + 40, "pinned-local-media": 20 * 60 + 20,
                          "current-stable-local-media": 41 * 60 + 50}[job_name]
        self.assertEqual(tests_seconds, expected_tests, "Test deadlines and coverage must remain unchanged")
        install = next(step for step in steps if "./scripts/ci-fedora-media.sh" in step)
        self.assertRegex(install, rf"(?m)^        timeout-minutes: {setup}$")
        provision = 'timeout --signal=TERM --kill-after=10s 6m bash ./scripts/ci-fedora-media.sh'
        self.assertEqual(install.count(provision + '\n'), 1)
        self.assertLess(install.index(provision), install.index("python3 -m venv"))
        self.assertNotIn("continue-on-error", install)
        self.assertNotIn("|| true", install)

    def test_pinned_media_jobs_finish_independently_and_remain_required(self):
        job = self.jobs(self.workflow("real-tools.yml"))["pinned-local-media"]
        self.assertNotIn("matrix:", job)
        self.assertIn("name: Fedora 45 shared destination (pinned yt-dlp)", job)
        self.assertNotIn("continue-on-error", job)

    def test_media_provisioning_and_job_budgets_cover_all_original_tests(self):
        for workflow, name, minutes, setup in self.MEDIA_BUDGETS:
            with self.subTest(job=name):
                self.assert_media_provisioning_budgets(self.workflow(workflow), name, minutes, setup)

    def test_media_deadlines_cannot_be_removed_or_consume_the_test_budget(self):
        for workflow, name, minutes, setup in self.MEDIA_BUDGETS:
            text = self.workflow(workflow)
            job = self.jobs(text)[name]
            for old, new in ((f"    timeout-minutes: {minutes}", "    timeout-minutes: 25"),
                             (f"        timeout-minutes: {setup}", "        timeout-minutes: 30"),
                             ("6m bash ./scripts/ci-fedora-media.sh", "60m bash ./scripts/ci-fedora-media.sh"),
                             ("8m \\\n            bash ./tests/real-tools-integration.sh", "7m \\\n            bash ./tests/real-tools-integration.sh")):
                with self.subTest(job=name, mutation=old):
                    if name == "pinned-local-media" and "tests/real-tools-integration.sh" in old:
                        old, new = "12m \\\n            bash ./tests/aria2-real-behavior", "7m \\\n            bash ./tests/aria2-real-behavior"
                    self.assertIn(old, job)
                    mutated = text.replace(job, job.replace(old, new, 1), 1)
                    with self.assertRaises(AssertionError):
                        self.assert_media_provisioning_budgets(mutated, name, minutes, setup)

    def assert_gate(self, jobs, job, gate, seen=None):
        seen = (seen or set()) | {job}
        dependencies = self.dependencies(jobs[job])
        self.assertTrue(dependencies, f"{job} has no dependency on {gate}")
        for dependency in dependencies:
            if dependency == gate:
                return
            self.assertIn(dependency, jobs)
            self.assertNotIn(dependency, seen, "Cyclic CI dependency")
        for dependency in dependencies:
            self.assert_gate(jobs, dependency, gate, seen)

    def test_qualification_only_on_pr_with_context_bound_identity(self):
        for filename in CHECK.WORKFLOWS:
            with self.subTest(filename=filename):
                text = self.workflow(filename)
                triggers = text.split("permissions:", 1)[0]
                self.assertRegex(triggers, r"(?m)^  pull_request:")
                self.assertNotRegex(triggers, r"(?m)^  push:")
                self.assertNotRegex(triggers, r"(?m)^  (?:pull_request_target|workflow_run):")
                self.assertIn("name: Source identity ${{ github.sha }}", text)
                self.assertIn("cancel-in-progress: true", text)
                self.assertNotIn("continue-on-error:", text)
                self.assertNotIn(": write", text)
                self.assertNotIn("secrets.", text)
                jobs = self.jobs(text)
                self.assertIn("EXPECTED_SHA: ${{ github.sha }}", jobs["identity"])
                self.assertIn('[[ $(git rev-parse HEAD) == "${EXPECTED_SHA}" ]]', jobs["identity"])
                self.assertNotRegex(jobs["identity"], r"(?m)^          ref:")
                self.assertNotRegex(text, r"(?m)^          ref:")
                for job in jobs:
                    if job not in {"identity", "current-stable-local-media"}:
                        self.assert_gate(jobs, job, "identity")
                self.assertNotIn("wait-shell", text)
                self.assertIn("timeout-minutes: 3", jobs["identity"])
                for retained in ("scripts/check-push-version.py coherence",
                                 "source tests/lib/project-files.sh", 'bash -n -- "${file}"'):
                    self.assertIn(retained, jobs["identity"])
                for unnecessary in ("GH_TOKEN", "actions: read", "pull-requests: read", "sleep "):
                    self.assertNotIn(unnecessary, jobs["identity"])

    def test_parallel_workflow_job_and_matrix_inventories_are_unchanged(self):
        for filename, required in CHECK.WORKFLOWS.items():
            names = []
            for job in self.jobs(self.workflow(filename)).values():
                name = re.search(r"(?m)^    name: (.+)$", job).group(1)
                if "${{ matrix." in name:
                    variable = re.search(r"\$\{\{ matrix\.([a-z_]+) \}\}", name).group(1)
                    declaration = re.search(r"(?m)^        " + variable + r": \[([^\n]+)\]$", job)
                    self.assertIsNotNone(declaration, name)
                    names.extend(name.replace("${{ matrix." + variable + " }}", value.strip(" '"))
                                 for value in declaration.group(1).split(","))
                else:
                    names.append(name.replace("${{ github.sha }}", SOURCE))
            expected = required | {CHECK.IDENTITY_PREFIX + SOURCE}
            if filename == "real-tools.yml":
                expected |= {CHECK.SCHEDULED_JOB}
            with self.subTest(workflow=filename):
                self.assertEqual(len(names), len(set(names)))
                self.assertEqual(set(names), expected)

    def test_container_git_trust_covers_only_its_checked_out_workspace(self):
        guarded = {
            "packages.yml": {"identity", "source-archive", "previous-release", "rpm-build"},
            "qualification.yml": {"identity"},
            "real-tools.yml": {"identity"},
            "release-docs.yml": {"prepare-release-docs", "verify-release-docs"},
            "release.yml": {"validate", "previous-release", "zip", "rpm-build"},
            "shell.yml": {"identity", "validate-fedora"},
            "stress.yml": {"identity"},
        }
        seen = set()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checkout = root / "checkout é"
            checkout.mkdir()
            alias = root / "mounted"
            alias.symlink_to(checkout, target_is_directory=True)
            for path in sorted((PROJECT / ".github/workflows").glob("*.yml")):
                for name, job in self.jobs(self.workflow(path.name)).items():
                    with self.subTest(workflow=path.name, job=name):
                        steps = re.split(r"(?m)^      - ", job)[1:]
                        scopes = [i for i, step in enumerate(steps) if "safe.directory" in step]
                        if name not in guarded.get(path.name, ()):
                            self.assertEqual(scopes, [])
                            continue
                        self.assertEqual(len(scopes), 1)
                        index = scopes[0]
                        self.assertGreater(index, 0)
                        self.assertTrue(steps[index - 1].startswith("uses: actions/checkout@"))
                        self.assertTrue(steps[index].startswith("name: Trust only the checked-out workspace\n"))
                        self.assertNotIn("        if:", steps[index])
                        script = textwrap.dedent(steps[index].split("        run: |\n", 1)[1])
                        self.assertEqual([line.strip() for line in script.splitlines() if "safe.directory" in line],
                                         ['git config --global --add safe.directory "${workspace}"'])
                        home = root / f"{path.stem}-{name}"
                        home.mkdir()
                        env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
                               "GITHUB_WORKSPACE": str(alias)}
                        subprocess.run(["bash", "-c", script], cwd=checkout, env=env, check=True, timeout=5)
                        mismatch = subprocess.run(["bash", "-c", script], cwd=root, env=env, timeout=5)
                        self.assertNotEqual(mismatch.returncode, 0)
                        configured = subprocess.check_output(
                            ["git", "config", "--show-scope", "--get-all", "safe.directory"],
                            cwd=checkout, env=env, text=True, timeout=5)
                        self.assertEqual(configured.splitlines(), [f"global\t{checkout.resolve()}"])
                        seen.add((path.name, name))
        self.assertEqual(seen, {(path, name) for path, names in guarded.items() for name in names})

    def test_each_cheap_identity_executes_source_coherence_and_syntax_guards(self):
        for filename in CHECK.WORKFLOWS:
            job = self.jobs(self.workflow(filename))["identity"]
            body = job.split("      - name: Bind validation to the event source\n", 1)[1].split("        run: |\n", 1)[1]
            script = "\n".join(line[10:] for line in body.splitlines() if line.strip())
            for failure, expected in (("none", 0), ("sha", 1), ("coherence", 17), ("syntax", 23)):
                with self.subTest(workflow=filename, failure=failure):
                    environment = dict(os.environ, EXPECTED_SHA=SOURCE, CHECK_SOURCE=SOURCE,
                                       CHECK_FAILURE=failure)
                    fixture = '''
git() {
    if [[ ${CHECK_FAILURE} == sha ]]; then printf 'wrong-source'; else printf '%s' "${CHECK_SOURCE}"; fi
}
python3() { [[ ${CHECK_FAILURE} != coherence ]] || return 17; }
source() { ALL_SHELL_FILES=(fixture.sh); }
bash() { [[ ${CHECK_FAILURE} != syntax ]] || return 23; }
'''
                    result = subprocess.run(["bash", "-c", fixture + script], env=environment,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=False)
                    self.assertEqual(result.returncode, expected, result.stderr.decode(errors="replace"))

    def test_required_step_inventory_tracks_the_workflow_definitions(self):
        for filename, names in CHECK.WORKFLOWS.items():
            text = self.workflow(filename)
            for name in names | {CHECK.IDENTITY_PREFIX + SOURCE}:
                for step in CHECK.required_steps(name):
                    with self.subTest(workflow=filename, job=name, step=step):
                        self.assertIn("- name: " + step + "\n", text)

    def test_fedora_userspace_and_nonroot_subject_are_required(self):
        image = "registry.fedoraproject.org/fedora:45@sha256:89fe812033e4b10bb8b05bd573fce914e7a11c2337772ede441c9382f874717b"
        targets = {
            "shell.yml": ("identity", "validate-fedora", "validate-nonroot"),
            "stress.yml": ("identity", "mock-stress", "runtime-hardening-stress"),
            "real-tools.yml": ("identity", "pinned-local-media", "current-stable-local-media"),
            "packages.yml": ("identity", "source-archive", "previous-release", "rpm", "rpm-build"),
            "qualification.yml": ("identity", "ffmpeg-fedora"),
            "release.yml": ("validate", "release-runtime", "previous-release", "zip", "rpm-build", "rpm-test", "rpm-sign"),
            "release-docs.yml": ("prepare-release-docs", "verify-release-docs"),
        }
        for workflow, names in targets.items():
            jobs = self.jobs(self.workflow(workflow))
            for name in names:
                with self.subTest(workflow=workflow, job=name):
                    body = jobs[name]
                    self.assertRegex(body, r"(?m)^    (?:  image: |container: )" + re.escape(image) + "$")
                    steps = body.split("    steps:\n", 1)[1]
                    self.assertTrue(steps.startswith("      - name: Verify Fedora 45 userspace\n"))
                    admission = steps.split("      - ", 2)[1]
                    self.assertIn('[[ ${ID} == fedora && ${VERSION_ID} == 45 ]]', admission)
                    self.assertIn('kernel_arch=$(uname -m)', admission)
                    self.assertIn("rpm_arch=$(rpm --eval '%{_arch}')", admission)
                    self.assertIn('[[ ${kernel_arch} == x86_64 && ${rpm_arch} == x86_64 ]]', admission)
                    self.assertIn("runs-on: ubuntu-24.04\n", body)
        nonroot = self.jobs(self.workflow("shell.yml"))["validate-nonroot"]
        self.assertIn("runuser -u qualification -- bash -se", nonroot)
        self.assertIn("useradd --create-home qualification", nonroot)
        for name in ("mock-stress", "runtime-hardening-stress"):
            self.assertIn("runuser -u qualification -- timeout", self.jobs(self.workflow("stress.yml"))[name])

    def test_fedora_admission_refuses_other_userspaces_before_provisioning(self):
        body = self.jobs(self.workflow("shell.yml"))["validate-fedora"]
        admission = body.split("      - name: Verify Fedora 45 userspace", 1)[1].split("      - ", 1)[0]
        probe = admission.split("        run: |\n", 1)[1]
        fixture = (
            'source() { [[ "$1" == /etc/os-release ]] || exit 97; ID=$TEST_ID VERSION_ID=$TEST_VERSION PRETTY_NAME=test; }\n'
            'uname() { case "$1" in -m) echo "$TEST_MACHINE";; -r) echo kernel;; *) return 97;; esac; }\n'
            'rpm() { [[ "$*" == "--eval %{_arch}" ]] || exit 97; echo "$TEST_RPM"; }\n'
        )
        for distro, version, machine, rpm_arch, expected in (
            ("fedora", "45", "x86_64", "x86_64", 0),
            ("fedora", "44", "x86_64", "x86_64", 1),
            ("fedora", "", "x86_64", "x86_64", 1),
            ("ubuntu", "24.04", "x86_64", "x86_64", 1),
            ("fedora", "45", "other", "x86_64", 1),
            ("fedora", "45", "x86_64", "other", 1),
        ):
            with self.subTest(distro=distro, version=version, machine=machine, rpm_arch=rpm_arch):
                result = subprocess.run(["bash", "-c", fixture + probe], capture_output=True,
                                        env=dict(os.environ, TEST_ID=distro, TEST_VERSION=version,
                                                 TEST_MACHINE=machine, TEST_RPM=rpm_arch))
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_fedora_suite_budget_preserves_workers_and_validation_status(self):
        jobs = self.jobs(self.workflow("shell.yml"))
        job = jobs["validate-fedora"]
        archive = self.jobs(self.workflow("packages.yml"))["source-archive"]
        for name, suite in (("validate-fedora", job), ("validate-nonroot", jobs["validate-nonroot"]),
                            ("source-archive", archive)):
            with self.subTest(job=name):
                self.assertEqual(re.findall(r"(?m)^    timeout-minutes: (\d+)$", suite), ["12"])
        self.assertEqual(archive.count("./tests/run-all.sh"), 1)
        self.assertRegex(archive, r"(?m)^ +bash \./tests/run-all\.sh --jobs 4$")
        commands = re.findall(r"(?m)^      - name: Run validation\n        run: (.+)$", job)
        self.assertEqual(commands, [
            "timeout --signal=TERM --kill-after=10s 10m bash ./tests/run-all.sh --jobs 4",
        ])
        self.assertEqual(job.count("./tests/run-all.sh"), 1)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tests").mkdir()
            (root / "tests/run-all.sh").write_text(r'''
set -euo pipefail
[[ "$*" == '--jobs 4' ]] || exit 97
printf 'validation fixture started\n'
if [[ ${CHECK_EXPIRED} == 1 ]]; then
    while :; do :; done
fi
exit "${CHECK_VALIDATION_STATUS}"
''')
            for status, expired, expected in ((0, False, 0), (23, False, 23),
                                              (143, False, 143), (0, True, 124)):
                with self.subTest(status=status, expired=expired):
                    # Compress only the aggregate deadline; execute GNU timeout
                    # with the real TERM/KILL policy and command status handling.
                    command = commands[0].replace(" 10m ", " 0.05s ") if expired else commands[0]
                    result = subprocess.run(["bash", "-c", command], cwd=root,
                                            env=dict(os.environ, CHECK_EXPIRED=str(int(expired)),
                                                     CHECK_VALIDATION_STATUS=str(status)),
                                            capture_output=True, text=True, timeout=5, check=False)
                    self.assertEqual(result.stdout, "validation fixture started\n", result.stderr)
                    self.assertEqual(result.returncode, expected, result.stderr)

    def assert_shared_evidence_paths(self, retain, extra_paths=()):
        root = "shared-destination-public/"
        expected = (
            "qualification.log",
            "shared-destination-real-*/*.log",
            "shared-destination-real-*/events.json",
            "shared-destination-real-*/qualification-errors.json",
            "shared-destination-real-*/*.before-rescue.json",
            "shared-destination-real-*/*.final-before-rescue.json",
        )
        paths = retain.split("          path: |\n", 1)[1].splitlines()
        self.assertCountEqual([path.strip() for path in paths if path.strip()],
                              [root + path for path in (*expected, *extra_paths)])

    def test_shared_evidence_upload_depends_on_successful_staging_in_both_jobs(self):
        for job_name, job in self.jobs(self.workflow("real-tools.yml")).items():
            if job_name == "identity":
                continue
            scheduled = job_name == "current-stable-local-media"
            steps = re.split(r"(?m)^      - ", job)
            run, stage, upload = steps[-3:]
            with self.subTest(job=job_name):
                self.assertIn("id: shared_run", run)
                self.assertIn('export TMPDIR="${RUNNER_TEMP:?}/shared-destination-evidence"', run)
                self.assertNotIn("${{ runner.temp }}", run + stage + upload)
                self.assertIn("id: evidence", stage)
                self.assertIn("SHARED_OUTCOME: ${{ steps.shared_run.outcome }}", stage)
                self.assertIn("JOB_STATUS: ${{ job.status }}", stage)
                self.assertIn("steps.evidence.outcome == 'success'", upload)
                self.assertIn("python3 -IB tests/multi-instance-real.py --stage-evidence", stage)
                script = textwrap.dedent(stage.split("        run: |\n", 1)[1])
                # Capture the exact call from the workflow with distinct host and container paths.
                with tempfile.TemporaryDirectory() as tmp:
                    workspace = Path(tmp) / "work"
                    workspace.mkdir()
                    for result, prior, code, partial in (("success", "success", 0, False),
                                                          ("failure", "failure", 0, True),
                                                          ("skipped", "failure", 0, True),
                                                          ("skipped", "success", 65, False)):
                        proc = subprocess.run(["bash", "-c", 'python3() { printf "%s\\n" "$@"; }\n' + script],
                                              cwd=workspace, env={"RUNNER_TEMP": "/__w/_temp",
                                                                  "SHARED_OUTCOME": result, "JOB_STATUS": prior},
                                              capture_output=True, text=True, timeout=5, check=False)
                        self.assertEqual(proc.returncode, code, proc.stderr)
                        expected = ["-IB", "tests/multi-instance-real.py", "--stage-evidence",
                                    "/__w/_temp/shared-destination-evidence", "shared-destination-public"]
                        if scheduled:
                            expected.append("--current-stable")
                        if partial:
                            expected.append("--partial")
                        self.assertEqual(proc.stdout.splitlines(), [] if code else expected)

    def test_shared_destination_uses_one_verified_tool_entry_and_retains_only_diagnostics(self):
        job = self.jobs(self.workflow("real-tools.yml"))["pinned-local-media"]
        steps = re.split(r"(?m)^      - ", job)
        install = next(step for step in steps if step.startswith("name: Install verified Deno"))
        run = next(step for step in steps if step.startswith("name: Run real shared-destination"))
        retain = next(step for step in steps if step.startswith("name: Retain shared-destination"))
        for step in (install, run):
            self.assertNotIn("        if:", step)
        self.assertIn("always() && steps.evidence.outcome == 'success'", retain)
        self.assertIn("readonly version=2.9.8", install)
        self.assertIn("e890975bc2549807bbcc0b584ffafda72cc7c93349dd99c80483dd784f6c4609", install)
        self.assertLess(install.index("sha256sum --check"), install.index("unzip -q"))
        self.assertLess(install.index("sha256sum --check"), install.index('"${tool_dir}/deno" --version'))
        self.assertIn('export YTDLP_REAL_BINARY="${RUNNER_TEMP}/yt-dlp-venv/bin/yt-dlp"', run)
        self.assertIn("timeout --signal=TERM --kill-after=10s 8m", run)
        self.assertIn("./tests/repeat-qualification.sh --runs 1 --jobs 1", run)
        self.assertIn("python3 -B ./tests/multi-instance-real.py", run)
        self.assertIn("set -Eeuo pipefail", run)
        for field in ("HOME:", "XDG_CONFIG_HOME:", "XDG_STATE_HOME:", "XDG_DATA_HOME:"):
            self.assertNotIn(field, run)
        self.assertIn("if-no-files-found: error", retain)
        self.assertIn("github.sha", retain)
        self.assertIn("github.run_attempt", retain)
        self.assert_shared_evidence_paths(retain)

    def assert_current_stable_shared_contract(self, text):
        jobs = self.jobs(text)
        job = jobs["current-stable-local-media"]
        self.assertEqual(self.dependencies(job), {"identity"})
        self.assertEqual(re.findall(r"(?m)^    if: (.+)$", job),
                         ["github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"])
        self.assertEqual(re.findall(r"(?m)^    if: (.+)$", jobs["pinned-local-media"]),
                         ["github.event_name != 'schedule'"])
        self.assertIn("timeout-minutes: 65", job)
        steps = {step.splitlines()[0][6:]: step for step in re.split(r"(?m)^      - ", job)
                 if step.startswith("name: ")}
        self.assertEqual(set(steps), SCHEDULED_STEPS)
        for name, step in steps.items():
            if name.startswith("Retain "):
                self.assertIn("if: ${{ always() && steps.evidence.outcome == 'success' }}", step)
            elif name.startswith("Validate and stage "):
                self.assertIn("if: ${{ always() }}", step)
            else:
                self.assertNotRegex(step, r"(?m)^        if:")
        helper = (PROJECT / "scripts/ci-fedora-media.sh").read_text()
        for package in ("curl", "unzip"):
            self.assertIn(package, helper.split())
        install = steps["Install real engines and current yt-dlp stable"]
        for required in ("--isolated --no-cache-dir install", "--index-url https://pypi.org/simple",
                         "--only-binary=:all:", '"yt-dlp[pin-curl-cffi]==${package_version}"',
                         "https://pypi.org/pypi/yt-dlp/json", "response.read(limit + 1)",
                         "timeout=30", "info['yanked'] is not False", "class NoRedirect", "./scripts/ci-fedora-media.sh"):
            self.assertIn(required, install)
        for forbidden in ("--pre", "--trusted-host", "--no-deps", "--upgrade", "2026.8.19"):
            self.assertNotIn(forbidden, install)
        self.assertLess(install.index("package_version=$("), install.index("--isolated --no-cache-dir install"))
        self.assertIn('[[ ${installed} == "${package_version}" ]]', install)
        deno = steps["Install verified Deno for current-stable shared qualification"]
        for required in ("readonly version=2.9.8",
                         "readonly archive_sha=e890975bc2549807bbcc0b584ffafda72cc7c93349dd99c80483dd784f6c4609",
                         "https://github.com/denoland/deno/releases/download/v${version}/deno-x86_64-unknown-linux-gnu.zip",
                         "--proto '=https' --proto-redir '=https'", "--tlsv1.2",
                         "--connect-timeout 15 --max-time 120 --retry 3",
                         '[[ ${resolved} == "${version}" ]]'):
            self.assertIn(required, deno)
        self.assertLess(deno.index("sha256sum --check"), deno.index("unzip -q"))
        self.assertLess(deno.index("sha256sum --check"), deno.index('"${tool_dir}/deno" --version'))
        compatibility = steps["Validate current-stable shared prerequisites"]
        self.assertIn("requires('yt-dlp')", compatibility)
        self.assertIn("item.marker.evaluate({'extra': 'deno'})", compatibility)
        self.assertIn("version not in item.specifier", compatibility)
        self.assertIn("not applicable", compatibility)
        self.assertIn("raise SystemExit", compatibility)
        record = steps["Record resolved current-stable tool versions"]
        self.assertIn('>>"${GITHUB_ENV}"', record)
        self.assertIn('[[ ${resolved} =~', record)
        self.assertLess(record.index('[[ ${resolved} =~'), record.index('>>"${GITHUB_ENV}"'))
        self.assertIn("list --format=freeze", record)
        self.assertIn('[[ ${installed} == "${CURRENT_STABLE_YTDLP_PACKAGE_VERSION}" ]]', record)
        run = steps["Run current-stable shared-destination GUI and CLI qualification"]
        self.assertIn('export YTDLP_REAL_BINARY="${RUNNER_TEMP}/yt-dlp-venv/bin/yt-dlp"', run)
        self.assertIn('== "${CURRENT_STABLE_YTDLP_VERSION}" ]]', run)
        self.assertIn("timeout --signal=TERM --kill-after=10s 8m", run)
        self.assertIn("./tests/repeat-qualification.sh --runs 1 --jobs 1", run)
        self.assertEqual(run.count("python3 -B ./tests/multi-instance-real.py"), 1)
        self.assertIn("set -Eeuo pipefail", run)
        for prerequisite in ("Install verified Deno", "Validate current-stable shared prerequisites",
                             "Record resolved current-stable tool versions"):
            self.assertLess(job.index(prerequisite), job.index("Run current-stable shared-destination"))
        retain = steps["Retain current-stable shared-destination verdicts and monotonic events"]
        self.assertIn("if-no-files-found: error", retain)
        self.assertIn("name: shared-destination-current-stable-${{ github.sha }}-${{ github.run_id }}-${{ github.run_attempt }}", retain)
        self.assert_shared_evidence_paths(retain, ("stable-resolution.json", "tool-versions.log"))

    def test_current_stable_requires_shared_fixture_and_its_resolved_prerequisites(self):
        self.assert_current_stable_shared_contract(self.workflow("real-tools.yml"))

    def test_current_stable_cannot_omit_skip_or_unbind_shared_qualification(self):
        text = self.workflow("real-tools.yml")
        for old, new in (
            ("if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'",
             "if: github.event_name != 'schedule'"),
            ("readonly version=2.9.8", "readonly version=2.9.4"),
            ("e890975bc2549807bbcc0b584ffafda72cc7c93349dd99c80483dd784f6c4609", "0" * 64),
            ("name: Run current-stable shared-destination GUI and CLI qualification\n",
             "name: Run current-stable shared-destination GUI and CLI qualification\n        if: false\n"),
            ('"yt-dlp[pin-curl-cffi]==${package_version}"', "--upgrade 'yt-dlp[pin-curl-cffi]'"),
            ('== "${CURRENT_STABLE_YTDLP_VERSION}" ]]', '== 2026.08.19 ]]'),
            ("version not in item.specifier", "False"),
            ("shared-destination-public/tool-versions.log", "shared-destination-public/private-seeds.json"),
            ("            shared-destination-public/shared-destination-real-*/qualification-errors.json\n", ""),
            ("shared-destination-real-*/qualification-errors.json", "shared-destination-real-*/*.json"),
        ):
            with self.subTest(mutation=old):
                self.assertIn(old, text)
                with self.assertRaises(AssertionError):
                    self.assert_current_stable_shared_contract(text.replace(old, new))

    def test_release_reuses_proof_and_preserves_artifact_qualification(self):
        text = self.workflow("release.yml")
        self.assertIn("scripts/ci-validation.py verify --commit", text)
        for redundant in ("tests/run-all.sh", "tests/rpm6-multisig-integration.sh"):
            self.assertNotIn(redundant, text)
        for retained in ("git verify-tag", "test-package-lifecycle.sh", "test-package-upgrade.sh",
                         "gh attestation verify", "gh release verify", "verify-published:"):
            self.assertIn(retained, text)
        jobs = self.jobs(text)
        for job in ("zip", "rpm-build", "previous-release"):
            self.assertIn(job, set(jobs))
            self.assert_gate(jobs, job, "validate")

    def assert_release_runtime_contract(self, text):
        jobs = self.jobs(text)
        self.assertIn("release-runtime", set(jobs))
        runtime = jobs["release-runtime"]
        self.assertEqual(self.dependencies(runtime), {"validate"})
        self.assertIn("runs-on: ubuntu-24.04", runtime)
        self.assertNotIn(": write", runtime)
        self.assertNotIn("secrets.", runtime)
        self.assertNotIn("continue-on-error:", runtime)
        self.assertIn("ref: ${{ github.sha }}", runtime)
        self.assertIn("--require-hashes", runtime)
        self.assertIn("--only-binary=:all:", runtime)
        self.assertNotIn("matrix:", runtime)
        suites = ("tests/real-tools-integration.sh", "tests/aria2-real-behavior-integration.sh",
                  "tests/ffmpeg-real-progress-integration.sh", "tests/hls-remux-duration-integration.sh")
        # Source identity cannot prove unchanged distribution dependencies. Preserve the
        # fresh Fedora behavior check while forbidding another generic suite.
        for suite in suites:
            self.assertEqual(runtime.count("bash ./" + suite), 1, suite)
            for name, job in jobs.items():
                if name != "release-runtime":
                    self.assertNotIn(suite, job, name)
        for suite in suites[2:]:
            steps = [step for step in re.split(r"(?m)^      - ", runtime) if suite in step]
            self.assertEqual(len(steps), 1, suite)
            self.assertNotIn("if:", steps[0])
        for suite in suites[:2]:
            step = next(step for step in re.split(r"(?m)^      - ", runtime) if suite in step)
            self.assertNotIn("if:", step)
        aria2 = next(step for step in re.split(r"(?m)^      - ", runtime) if suites[1] in step)
        self.assertIn("ARIA2_BEHAVIOR_BASIC_RUNS: 3", aria2)
        self.assertIn("ARIA2_BEHAVIOR_CANCEL_RESTART_RUNS: 10", aria2)
        for redundant in ("tests/run-all.sh", "tests/repeat-qualification.sh", "tests/rpm6-multisig-integration.sh",
                          "tests/mock-integration.sh"):
            self.assertNotIn(redundant, text)
        self.assertIn("release-runtime", self.dependencies(jobs["verify-source"]))
        self.assertIn("verify-source", self.dependencies(jobs["publish"]))
        # Package work can overlap the independent current-environment probe.
        for build in ("zip", "rpm-build", "previous-release"):
            pending = list(self.dependencies(jobs[build]))
            visited = set()
            while pending:
                dependency = pending.pop()
                self.assertNotEqual(dependency, "release-runtime", build)
                if dependency not in visited:
                    visited.add(dependency)
                    pending.extend(self.dependencies(jobs[dependency]))

    def test_release_retains_only_the_fresh_environment_runtime_exception(self):
        self.assert_release_runtime_contract(self.workflow("release.yml"))

    def test_runtime_exception_cannot_bypass_publication_or_expand_to_generic_retests(self):
        text = self.workflow("release.yml")
        mutations = (
            ("needs: [validate, zip, rpm-test, release-runtime]", "needs: [validate, zip, rpm-test]"),
            ("needs: [validate, zip, rpm-test, verify-source]", "needs: [validate, zip, rpm-test]"),
            ("bash ./tests/real-tools-integration.sh", "bash ./tests/run-all.sh --full --jobs 4"),
            ("bash ./tests/real-tools-integration.sh", "bash ./tests/repeat-qualification.sh --runs 3 --jobs 3 -- bash ./tests/real-tools-integration.sh"),
            ("bash ./tests/real-tools-integration.sh", "bash ./tests/real-tools-integration.sh\n          bash ./tests/real-tools-integration.sh"),
            ("name: Qualify FFmpeg progress with current release dependencies",
             "name: Qualify FFmpeg progress with current release dependencies\\n        if: false"),
            ("ARIA2_BEHAVIOR_CANCEL_RESTART_RUNS: 10", "ARIA2_BEHAVIOR_CANCEL_RESTART_RUNS: 1"),
            ("name: Run aria2 direct-transfer behavior qualification", "name: Run aria2 direct-transfer behavior qualification\n        if: false"),
            ("name: Qualify routing with current release dependencies", "name: Qualify routing with current release dependencies\n        if: false"),
            ("--require-hashes", "--no-deps"),
        )
        for old, new in mutations:
            with self.subTest(mutation=old):
                self.assertIn(old, text)
                with self.assertRaises(AssertionError):
                    self.assert_release_runtime_contract(text.replace(old, new, 1))
        jobs = self.jobs(text)
        old = jobs["rpm-build"]
        new = old.replace("needs: validate", "needs: [validate, release-runtime]", 1)
        self.assertNotEqual(old, new)
        with self.assertRaises(AssertionError):
            self.assert_release_runtime_contract(text.replace(old, new, 1))

    def assert_release_identity_contract(self, text):
        jobs = self.jobs(text)
        validate = jobs["validate"]
        self.assertIn("commit: ${{ steps.source.outputs.commit }}", validate)
        self.assertIn("tag_object: ${{ steps.source.outputs.tag_object }}", validate)
        self.assertIn("id: source", validate)
        guard = '[[ ${target_sha} == "${GITHUB_SHA}" ]]'
        self.assertIn(guard, validate)
        self.assertLess(validate.index(guard), validate.index("uses: actions/checkout@"))
        self.assertIn("'commit=%s\\ntag_object=%s\\n'", validate)
        for name, job in jobs.items():
            if "uses: actions/checkout@" not in job:
                continue
            refs = re.findall(r"(?m)^          ref: (.+)$", job)
            self.assertEqual(refs, ["${{ github.sha }}"], name)
            self.assertIn("persist-credentials: false", job)
            if name != "validate":
                self.assertIn("validate", self.dependencies(job), name)

        verify = jobs["verify-source"]
        self.assertTrue({"validate", "zip", "rpm-test", "release-runtime"} <= self.dependencies(verify))
        proof = 'scripts/ci-validation.py verify --commit "${GITHUB_SHA}"'
        proof_guard = '[[ ${SOURCE_COMMIT} == "${GITHUB_SHA}" ]]'
        self.assertIn(proof, verify)
        self.assertIn(proof_guard, verify)
        self.assertLess(verify.index(proof_guard), verify.index(proof))
        self.assertIn("SOURCE_COMMIT: ${{ needs.validate.outputs.commit }}", verify)
        self.assertNotIn(": write", verify)
        self.assertIn("actions: read", verify)
        self.assertIn("pull-requests: read", verify)
        self.assertIn("verify-source", self.dependencies(jobs["publish"]))

        for name, privileged_step in (("rpm-sign", "Sign exact release RPM with OpenPGP"),
                                      ("publish", "Attest release artifacts")):
            job = jobs[name]
            tag_guard = '[[ ${current_tag_object} == "${SOURCE_TAG_OBJECT}" ]]'
            self.assertIn("SOURCE_TAG_OBJECT: ${{ needs.validate.outputs.tag_object }}", job)
            self.assertIn('[[ ${SOURCE_COMMIT} == "${GITHUB_SHA}" ]]', job)
            self.assertIn('git/ref/tags/${RELEASE_TAG}', job)
            self.assertIn(tag_guard, job)
            self.assertLess(job.index(tag_guard), job.index("name: " + privileged_step))
            self.assertNotIn("ci-validation.py", job)
            self.assertNotRegex(job, r"(?:bash|sh|python3)(?:\s+-[A-Za-z]+)*\s+(?:\./)?(?:scripts|tests|packaging)/")
            self.assertNotRegex(job, r"(?m)^\s+(?:source |\./)(?:scripts|tests|packaging|install-fedora)")
        self.assertNotIn("uses: actions/checkout@", jobs["rpm-sign"])
        self.assertNotIn(": write", jobs["rpm-sign"])

    def test_release_freezes_source_and_rechecks_proof_before_privileged_publication(self):
        self.assert_release_identity_contract(self.workflow("release.yml"))

    def test_release_identity_guards_reject_structural_regressions(self):
        text = self.workflow("release.yml")
        mutations = (
            ('[[ ${target_sha} == "${GITHUB_SHA}" ]]', "true"),
            ("needs: [validate, zip, rpm-test, verify-source]", "needs: [validate, zip, rpm-test]"),
            ("needs: [validate, zip, rpm-test, release-runtime]", "needs: validate"),
            ('[[ ${current_tag_object} == "${SOURCE_TAG_OBJECT}" ]]', "true"),
            ('python3 -I scripts/ci-validation.py verify --commit "${GITHUB_SHA}"', "true"),
            ("name: Attest release artifacts", "name: Attest release artifacts\n        run: bash scripts/candidate.sh"),
        )
        for old, new in mutations:
            with self.subTest(mutation=old):
                self.assertIn(old, text)
                with self.assertRaises(AssertionError):
                    self.assert_release_identity_contract(text.replace(old, new, 1))

    def test_every_release_checkout_requires_the_direct_immutable_event_identity(self):
        text = self.workflow("release.yml")
        for name, job in self.jobs(text).items():
            if "uses: actions/checkout@" not in job:
                continue
            # Outputs can conceal a change of source from static trust analysis.
            # Even a currently equal output must remain proof data, not a ref.
            for source in ("steps.source.outputs.commit", "needs.validate.outputs.commit",
                           "env.RELEASE_TAG", "inputs.tag", "github.ref"):
                with self.subTest(job=name, source=source):
                    changed = job.replace("ref: ${{ github.sha }}", "ref: ${{ " + source + " }}", 1)
                    self.assertNotEqual(changed, job)
                    with self.assertRaises(AssertionError):
                        self.assert_release_identity_contract(text.replace(job, changed, 1))

    def test_final_source_proof_requires_the_event_commit(self):
        text = self.workflow("release.yml")
        job = self.jobs(text)["verify-source"]
        mutations = (
            ('[[ ${SOURCE_COMMIT} == "${GITHUB_SHA}" ]]', "true"),
            ('--commit "${GITHUB_SHA}"', '--commit "${SOURCE_COMMIT}"'),
        )
        for old, new in mutations:
            with self.subTest(mutation=old):
                self.assertIn(old, job)
                changed = job.replace(old, new, 1)
                with self.assertRaises(AssertionError):
                    self.assert_release_identity_contract(text.replace(job, changed, 1))

    def assert_release_artifact_contract(self, text):
        jobs = self.jobs(text)
        for producer in ("previous-release", "zip", "rpm-build", "rpm-sign"):
            job = jobs[producer]
            self.assertIn("artifact_id: ${{ steps.artifact.outputs.artifact-id }}", job)
            self.assertEqual(job.count("id: artifact\n"), 1, producer)
            self.assertRegex(job, r"uses: actions/upload-artifact@[^\n]+\n        id: artifact\n")
        self.assertIn("artifact_id: ${{ needs.rpm-sign.outputs.artifact_id }}", jobs["rpm-test"])
        for format_name, producer in (("zip", "zip"), ("rpm", "rpm-test")):
            self.assertIn(format_name + "_artifact_id: ${{ needs." + producer + ".outputs.artifact_id }}",
                          jobs["publish"])
        consumers = {
            "rpm-sign": ["needs.rpm-build.outputs.artifact_id"],
            "rpm-test": ["needs.rpm-sign.outputs.artifact_id", "needs.previous-release.outputs.artifact_id"],
            "publish": ["needs.zip.outputs.artifact_id", "needs.rpm-test.outputs.artifact_id"],
            "verify-published": [f"needs.publish.outputs.{kind}_artifact_id" for kind in ("zip", "rpm")],
        }
        self.assertEqual({name for name, job in jobs.items() if "uses: actions/download-artifact@" in job},
                         set(consumers))
        for consumer, sources in consumers.items():
            job = jobs[consumer]
            downloads = list(re.finditer(
                r"(?m)^      - uses: actions/download-artifact@[^\n]+\n(?:(?!      - ).*\n)*", job,
            ))
            self.assertEqual(len(downloads), len(sources), consumer)
            combined = consumer in {"publish", "verify-published"}
            guard = ('[[ ${ARTIFACT_IDS} =~ ^[1-9][0-9]{0,19}(,[1-9][0-9]{0,19})$ ]]'
                     if combined else '[[ ${ARTIFACT_IDS} =~ ^[1-9][0-9]{0,19}$ ]]')
            for download, source in zip(downloads, sources):
                block = download.group()
                self.assertIn("artifact-ids: ${{ " + source + " }}", block)
                self.assertIn("digest-mismatch: error", block)
                self.assertNotRegex(block, r"(?m)^          (?:name|pattern|merge-multiple):")
                before = job[:download.start()]
                required_ids = sources if combined else [source]
                ids = ",".join("${{ " + value + " }}" for value in required_ids)
                binding = "ARTIFACT_IDS: " + ids + "\n"
                self.assertIn(binding, before)
                bound_guard = before[before.rindex(binding):]
                self.assertIn(guard, bound_guard)
                self.assertIn("exit 65", bound_guard[bound_guard.rindex(guard):])

    def test_release_downloads_exact_artifact_ids_with_fatal_integrity_checks(self):
        self.assert_release_artifact_contract(self.workflow("release.yml"))

    def test_artifact_guards_reject_fallback_or_unsigned_replacement(self):
        text = self.workflow("release.yml")
        mutations = (
            ("artifact_id: ${{ steps.artifact.outputs.artifact-id }}", "artifact_id: ${ steps.artifact.outputs.artifact-id }"),
            ("digest-mismatch: error", "digest-mismatch: warn"),
            ("artifact-ids: ${{ needs.rpm-build.outputs.artifact_id }}", "pattern: unsigned-rpm"),
            ("artifact-ids: ${{ needs.rpm-test.outputs.artifact_id }}", "artifact-ids: ${{ needs.rpm-build.outputs.artifact_id }}"),
            ("artifact-ids: ${{ needs.publish.outputs.zip_artifact_id }}", "pattern: release-*"),
            ('[[ ${ARTIFACT_IDS} =~ ^[1-9][0-9]{0,19}$ ]]', "true"),
            ('[[ ${ARTIFACT_IDS} =~ ^[1-9][0-9]{0,19}(,[1-9][0-9]{0,19})$ ]]', "true"),
        )
        for old, new in mutations:
            with self.subTest(mutation=old):
                self.assertIn(old, text)
                with self.assertRaises(AssertionError):
                    self.assert_release_artifact_contract(text.replace(old, new, 1))

    def test_main_only_promotes_identity(self):
        text = self.workflow("promotion.yml")
        self.assertRegex(text, r"(?m)^  push:")
        self.assertRegex(text, r"(?m)^      - main$")
        self.assertIn("scripts/ci-validation.py verify --commit", text)
        self.assertNotIn("tests/run-all.sh", text)
        self.assertNotIn("contents: write", text)

    def assert_required_stress_gate(self, text):
        jobs = self.jobs(text)
        shards = jobs["mock-stress"]
        self.assertIn("      fail-fast: false\n", shards)
        self.assertIn("        shard: [1, 2, 3, 4]\n", shards)
        self.assertNotIn("continue-on-error:", shards)
        gate = jobs["mock-stress-gate"]
        self.assertIn("scripts/ci-validation.py wait-required --commit", gate)
        self.assertIn("Mock process/cancellation stress (20x deterministic jitter)", gate)
        self.assertEqual(self.dependencies(gate), {"mock-stress", "runtime-hardening-stress"})
        self.assertIn("if: ${{ always() }}", gate)
        self.assertIn("if: github.event_name == 'pull_request'", gate)
        self.assertIn('EXPECTED_SHA: ${{ github.sha }}', gate)
        self.assertIn('${MOCK_STRESS_RESULT} != success', gate)
        self.assertIn('${RUNTIME_STRESS_RESULT} != success', gate)
        self.assertNotIn("package-cleanup-stress", jobs)
        self.assertIn('wait-required --commit "${EXPECTED_SHA}" --timeout-minutes 75', gate)
        gate_minutes = int(re.search(r"(?m)^    timeout-minutes: (\d+)$", gate).group(1))
        self.assertEqual(gate_minutes, 80)
        media_jobs = self.jobs(self.workflow("real-tools.yml"))
        maximum_job = max(int(re.search(r"(?m)^    timeout-minutes: (\d+)$", media_jobs[name]).group(1))
                          for name in ("pinned-local-media", "current-stable-local-media"))
        identity = int(re.search(r"(?m)^    timeout-minutes: (\d+)$", media_jobs["identity"]).group(1))
        self.assertGreaterEqual(75, maximum_job + identity + 5, "Reserve identity and runner queue margin")
        self.assertGreaterEqual(gate_minutes, 75 + 5, "Leave time for checkout and final API revalidation")

    def test_existing_required_stress_gate_waits_for_complementary_qualification(self):
        self.assert_required_stress_gate(self.workflow("stress.yml"))

    def test_parallel_graph_cannot_remove_or_skip_the_complete_final_gate(self):
        text = self.workflow("stress.yml")
        mutations = (
            ("      fail-fast: false", "      fail-fast: true"),
            ("      - runtime-hardening-stress\n", ""),
            ("if: ${{ always() }}", "if: false"),
            ("if: github.event_name == 'pull_request'", "if: false"),
            ("scripts/ci-validation.py wait-required --commit", "true"),
            ('${MOCK_STRESS_RESULT} != success', "false"),
            ('${RUNTIME_STRESS_RESULT} != success', "false"),
            (' --timeout-minutes 75', ''),
            (' --timeout-minutes 75', ' --timeout-minutes 45'),
            ('    timeout-minutes: 80', '    timeout-minutes: 50'),
        )
        for old, new in mutations:
            with self.subTest(mutation=old):
                self.assertIn(old, text)
                with self.assertRaises(AssertionError):
                    self.assert_required_stress_gate(text.replace(old, new, 1))


class WaitBudgetTests(unittest.TestCase):
    def test_wait_budget_rejects_invalid_values_before_external_reads(self):
        for value in ("0", "91", "100", "-1", "01", "+2", "1.5", "", "9" * 1000):
            with self.subTest(value=value), patch.object(CHECK.signal, "signal"), \
                    patch.object(CHECK, "GitHub") as api, \
                    patch.object(sys, "argv", ["ci-validation", "wait-required", "--commit", SOURCE,
                                               "--timeout-minutes", value]), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    CHECK.main()
                self.assertEqual(raised.exception.code, 2)
                api.assert_not_called()
        for value in ("1", "45", "75", "90"):
            self.assertEqual(CHECK.wait_minutes(value), int(value))

    def test_wait_budget_cannot_change_promotion_or_schedule_verification(self):
        for command in ("verify", "verify-schedule", "verify-dispatch"):
            with self.subTest(command=command), patch.object(CHECK.signal, "signal"), \
                    patch.object(CHECK, "GitHub") as api, \
                    patch.object(sys, "argv", ["ci-validation", command, "--commit", SOURCE,
                                               "--timeout-minutes", "75"]), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(CHECK.main(), 1)
                self.assertIn("only valid for required qualification waiting", errors.getvalue())
                api.assert_not_called()

    def test_default_wait_stays_45_minutes_and_explicit_75_accepts_later_proof(self):
        event = fixture().responses["pulls/23"]
        completed = ({"id": 1}, {"id": 100})
        for explicit, accepted in ((False, False), (True, True)):
            clock = [0]
            calls = []

            def required(_verifier, sha, pull, verified):
                self.assertEqual((sha, pull), (SOURCE, event))
                calls.append(clock[0])
                if len(calls) == 1:
                    self.assertEqual(verified, {})
                    verified["shell.yml"] = completed
                    clock[0] = 46 * 60
                    raise CHECK.Pending("incomplete fixture")
                self.assertEqual(verified, {"shell.yml": completed})
                return {"shell.yml": 100, "real-tools.yml": 400}

            arguments = ["ci-validation", "wait-required", "--commit", SOURCE]
            if explicit:
                arguments += ["--timeout-minutes", "75"]
            with self.subTest(explicit=explicit), patch.object(CHECK.signal, "signal"), \
                    patch.object(CHECK, "GitHub"), patch.object(CHECK, "event_pull", return_value=event), \
                    patch.object(CHECK.Verifier, "required", autospec=True, side_effect=required), \
                    patch.object(sys, "argv", arguments), \
                    patch.object(CHECK.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(CHECK.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)), \
                    contextlib.redirect_stdout(io.StringIO()) as output, \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(CHECK.main(), 0 if accepted else 1)
                self.assertEqual(len(calls), 2 if accepted else 1)
                self.assertEqual("qualification accepted" in output.getvalue(), accepted)
                if not accepted:
                    self.assertIn("within 45 minutes", errors.getvalue())

    def test_explicit_wait_still_expires_and_preserves_interruption(self):
        event = fixture().responses["pulls/23"]
        for interrupted in (False, True):
            clock = [0]

            def required(_verifier, sha, pull, verified):
                self.assertEqual((sha, pull, verified), (SOURCE, event, {}))
                if interrupted:
                    raise CHECK.Interrupted(CHECK.signal.SIGTERM)
                raise CHECK.Pending("incomplete fixture")

            with self.subTest(interrupted=interrupted), patch.object(CHECK.signal, "signal"), \
                    patch.object(CHECK, "GitHub"), patch.object(CHECK, "event_pull", return_value=event), \
                    patch.object(CHECK.Verifier, "required", autospec=True, side_effect=required) as gate, \
                    patch.object(sys, "argv", ["ci-validation", "wait-required", "--commit", SOURCE,
                                               "--timeout-minutes", "75"]), \
                    patch.object(CHECK.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(CHECK.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)), \
                    contextlib.redirect_stdout(io.StringIO()) as output, \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(CHECK.main(), 143 if interrupted else 1)
                self.assertTrue(gate.called)
                self.assertNotIn("qualification accepted", output.getvalue())
                if interrupted:
                    self.assertIn("interrupted; no proof was accepted", errors.getvalue())
                else:
                    self.assertEqual(clock[0], 75 * 60)
                    self.assertIn("within 75 minutes", errors.getvalue())


def require_fixture_process_exit(pid, starttime, *, read_stat=None,
                                 monotonic=time.monotonic, sleep=time.sleep):
    """Observe asynchronous kernel exit without accepting a surviving fixture."""
    if read_stat is None:
        read_stat = Path("/proc", str(pid), "stat").read_text
    deadline = monotonic() + 1.0
    while True:
        try:
            try:
                snapshot = read_stat()
            except ProcessLookupError:
                # A procfs descriptor opened before reap can return ESRCH.
                # Reopen once: only absence or the same terminal identity is
                # evidence of exit; repeated unreadability remains a failure.
                snapshot = read_stat()
            fields = snapshot.rsplit(") ", 1)[1].split()
        except FileNotFoundError:
            return
        if fields[19] != starttime:
            raise AssertionError("Fixture PID identity changed before terminal observation")
        if fields[0] in ("Z", "X"):
            return
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise AssertionError("Bounded fixture is still executing after 1s")
        sleep(min(0.005, remaining))


class ProcessExitObservationTests(unittest.TestCase):
    """Exercise bounded fixture exit and conservative procfs observations."""

    @staticmethod
    def observation(snapshots):
        clock = [0.0]
        sleeps = []
        reads = [0]

        def read_stat():
            snapshot = snapshots[min(reads[0], len(snapshots) - 1)]
            reads[0] += 1
            if isinstance(snapshot, BaseException):
                raise snapshot
            if snapshot is None:
                raise FileNotFoundError
            state, starttime = snapshot
            fields = ["0"] * 20
            fields[0], fields[6], fields[19] = state, "4", starttime
            return "123 (exit fixture) " + " ".join(fields)

        def sleep(delay):
            sleeps.append(delay)
            clock[0] += delay

        def observe():
            require_fixture_process_exit(123, "71", read_stat=read_stat,
                                         monotonic=lambda: clock[0], sleep=sleep)

        return observe, clock, sleeps, reads

    def test_absent_or_terminal_fixture_needs_no_wait(self):
        for snapshot in (None, ("Z", "71"), ("X", "71")):
            with self.subTest(snapshot=snapshot):
                observe, clock, sleeps, reads = self.observation([snapshot])
                observe()
                self.assertEqual((clock[0], sleeps, reads[0]), (0, [], 1))

    def test_running_fixture_must_become_terminal_or_absent(self):
        for terminal in (None, ("Z", "71"), ("X", "71")):
            with self.subTest(terminal=terminal):
                observe, clock, sleeps, reads = self.observation([("R", "71"), terminal])
                observe()
                self.assertEqual((clock[0], sleeps, reads[0]), (0.005, [0.005], 2))

    def test_surviving_fixture_is_rejected_at_the_bounded_deadline(self):
        # Even PF_EXITING in stat flags is not evidence of terminal state.
        for state in ("R", "S", "D", "T"):
            with self.subTest(state=state):
                observe, clock, sleeps, reads = self.observation([(state, "71")])
                with self.assertRaisesRegex(AssertionError, "still executing after 1s"):
                    observe()
                self.assertEqual(clock[0], 1.0)
                self.assertTrue(all(0 < delay <= 0.005 for delay in sleeps))
                self.assertLessEqual(reads[0], 202)

    def test_reused_pid_cannot_supply_another_process_terminal_state(self):
        observe, clock, sleeps, reads = self.observation([("R", "71"), ("Z", "72")])
        with self.assertRaisesRegex(AssertionError, "PID identity changed"):
            observe()
        self.assertEqual((clock[0], sleeps, reads[0]), (0.005, [0.005], 2))

    def test_reaped_proc_stat_descriptor_requires_a_fresh_absence_observation(self):
        with subprocess.Popen([sys.executable, "-I", "-B", "-c",
                               "import signal; signal.pause()"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            path = Path("/proc", str(process.pid), "stat")
            try:
                starttime = path.read_text().rsplit(") ", 1)[1].split()[19]
                with path.open() as held:
                    process.terminate()
                    process.wait(timeout=3)
                    with self.assertRaises(ProcessLookupError) as reaped:
                        held.read()
                    self.assertEqual(reaped.exception.errno, errno.ESRCH)
                    reads = []

                    def stale_once():
                        reads.append(path)
                        return held.read() if len(reads) == 1 else path.read_text()

                    require_fixture_process_exit(process.pid, starttime, read_stat=stale_once)
                    self.assertEqual(len(reads), 2)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=3)

    def test_esrch_recheck_keeps_terminal_identity_and_survival_guards(self):
        for terminal in (None, ("Z", "71"), ("X", "71")):
            with self.subTest(terminal=terminal):
                observe, clock, sleeps, reads = self.observation([
                    ProcessLookupError(errno.ESRCH, "stale fixture stat"), terminal])
                observe()
                self.assertEqual((clock[0], sleeps, reads[0]), (0, [], 2))
        observe, clock, sleeps, reads = self.observation([
            ProcessLookupError(errno.ESRCH, "stale fixture stat"), ("R", "71")])
        with self.assertRaisesRegex(AssertionError, "still executing after 1s"):
            observe()
        self.assertEqual(clock[0], 1.0)
        self.assertLessEqual(reads[0], 203)
        observe, clock, sleeps, reads = self.observation([
            ProcessLookupError(errno.ESRCH, "stale fixture stat"), ("Z", "72")])
        with self.assertRaisesRegex(AssertionError, "PID identity changed"):
            observe()
        self.assertEqual((clock[0], sleeps, reads[0]), (0, [], 2))

    def test_unreadable_proc_stat_never_authorizes_fixture_exit(self):
        for error in (ProcessLookupError(errno.ESRCH, "still unreadable"),
                      PermissionError(errno.EACCES, "denied"), OSError(errno.EIO, "read failed")):
            with self.subTest(error=type(error).__name__):
                observe, clock, sleeps, reads = self.observation([
                    ProcessLookupError(errno.ESRCH, "stale fixture stat"), error])
                with self.assertRaises(type(error)) as refused:
                    observe()
                self.assertIs(refused.exception, error)
                self.assertEqual((clock[0], sleeps, reads[0]), (0, [], 2))
        for error in (PermissionError(errno.EACCES, "denied"), OSError(errno.EIO, "read failed")):
            with self.subTest(first_error=type(error).__name__):
                observe, clock, sleeps, reads = self.observation([error])
                with self.assertRaises(type(error)) as refused:
                    observe()
                self.assertIs(refused.exception, error)
                self.assertEqual((clock[0], sleeps, reads[0]), (0, [], 1))


class VersionBoundaryTests(unittest.TestCase):
    """Replay real workflow scripts with inert remote-read fixtures, never GitHub."""

    def test_fedora_media_cleans_only_an_allocated_workspace(self):
        # Exercise the entry point with a fixed platform and no package tools.
        fixture = r"""
source() { [[ $1 == /etc/os-release ]] || exit 97; ID=fedora VERSION_ID=45; }
uname() { printf '%s\n' x86_64; }
rpm() { printf '%s\n' x86_64; }
mktemp() {
    [[ $1 == -d ]] || exit 74
    printf '%s\n' "$TMPDIR/bootstrap"
    [[ $FAIL != allocation ]] || return 72
    [[ ! -e $TMPDIR/bootstrap ]] || exit 74
    /usr/bin/mkdir -- "$TMPDIR/bootstrap"
}
mkdir() { return 73; }
rm() {
    [[ $* == "-rf -- $TMPDIR/bootstrap" ]] || exit 75
    /usr/bin/rmdir -- "$TMPDIR/bootstrap"
}
builtin source "$0"
"""
        for failure, status in (("allocation", 72), ("setup", 73)):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                decoy = Path(tmp) / "bootstrap"
                if failure == "allocation":
                    # An unsuccessful allocator can still print a path we do not own.
                    decoy.mkdir()
                result = subprocess.run(["/usr/bin/bash", "--norc", "-c", fixture, PROJECT / "scripts/ci-fedora-media.sh"],
                                        env={"PATH": tmp, "TMPDIR": tmp, "FAIL": failure},
                                        capture_output=True, timeout=5, check=False)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (status, b"", b""))
                self.assertEqual(list(Path(tmp).iterdir()), [decoy] if failure == "allocation" else [])

    def test_release_rpm_inventory_preserves_and_sorts_one_nevra_per_line(self):
        step = self.step("release.yml", "Record resolved release dependency versions")
        lines = [line.strip() for line in step.splitlines() if "rpm -qa" in line]
        self.assertEqual(len(lines), 1)
        # Select two installed headers in reverse order. RPM receives the workflow's exact format.
        selectors = 'rpm() { command rpm "$@" python3 && command rpm "$@" bash; }\n'
        expected = [subprocess.check_output(["rpm", "-q", "--qf", "%{NEVRA}", pkg], timeout=5)
                    for pkg in ("bash", "python3")]
        output = subprocess.check_output(["bash", "-eo", "pipefail", "-c", selectors + lines[0]], timeout=10)
        self.assertEqual(output, b"\n".join(expected) + b"\n")

    @staticmethod
    def step(workflow, name, *, job=None):
        """Read a unique named literal run block in the repository's validated YAML layout."""
        text = WorkflowContractTests.workflow(workflow)
        if job is not None:
            if text.split("\n").count(f"  {job}:") != 1:
                raise ValueError(f"Expected one job {job} in {workflow}")
            text = WorkflowContractTests.jobs(text)[job]

        # A step ends at the next sibling or enclosing key. A scalar ends sooner
        # if the step has more fields. Blank lines inside a heredoc are data.
        lines = text.split("\n")
        marker = f"      - name: {name}"
        if lines.count(marker) != 1:
            raise ValueError(f"Expected one step {name} in {workflow}")
        body = []
        for line in lines[lines.index(marker) + 1:]:
            if line.strip() and not line.startswith("        "):
                break
            body.append(line)
        runs = [line for line in body if line.startswith("        run:")]
        if runs != ["        run: |"]:
            raise ValueError(f"Expected one literal run block for {name}")

        script = []
        for line in body[body.index(runs[0]) + 1:]:
            if line.strip() and not line.startswith("          "):
                break
            script.append(line[10:])
        command = "\n".join(script).rstrip("\n")
        if not command.strip():
            raise ValueError(f"Empty run block for {name}")
        return command + "\n"

    def test_step_preserves_literal_data_and_rejects_ambiguous_replays(self):
        """A duplicated step name must never redirect a replay to a different job."""
        prefix = "name: Example\njobs:\n  first:\n    steps:\n"
        marker = "      - name: Replay\n"
        run = marker + "        run: |\n"
        first = run + "          exit 99\n"
        second = run + "          cat <<'END'\n          a\n\n          b\n          END\n\n"
        sample = (prefix + first + "  second:\n    steps:\n" + second
                   + "        env:\n          VAR: inert\n")
        with patch.object(WorkflowContractTests, "workflow", return_value=sample):
            with self.assertRaisesRegex(ValueError, "Expected one step"):
                self.step("fixture.yml", "Replay")
            with self.assertRaisesRegex(ValueError, "Expected one job"):
                self.step("fixture.yml", "Replay", job="missing")
            self.assertEqual(self.step("fixture.yml", "Replay", job="second"),
                             "cat <<'END'\na\n\nb\nEND\n")
        for fragment, reason in (
            (first + second, "Expected one step"),
            (marker + "        run: exit 0\n", "Expected one literal"),
            (run + "\n", "Empty run block"),
        ):
            with self.subTest(reason=reason), patch.object(
                WorkflowContractTests, "workflow", return_value=prefix + fragment
            ), self.assertRaisesRegex(ValueError, reason):
                self.step("fixture.yml", "Replay", job="first")

    def test_previous_package_authentication_in_both_workflows(self):
        tag, commit, repo = "v2.4.6", "a" * 40, CHECK.REPOSITORY
        rpm = "yt-dlp-aria2-downloader-gui-2.4.6-1.fc45.x86_64.rpm"
        checksum = hashlib.sha256(b"previous package").hexdigest()
        # The fixture represents one release and its two signed subjects. Keep the
        # expected identities independent of the inputs supplied to each workflow.
        gh = r'''#!/bin/bash
set -eu
op="$1 $2"
shift 2
case "$op" in
    'release view')
        [[ "$*" == "$TAG -R $REPO --json isImmutable --jq .isImmutable" ]]
        if [[ $CASE == mutable ]]; then echo false; else echo true; fi ;;
    'release verify') [[ "$*" == "$TAG -R $REPO" ]] ;;
    'release download')
        [[ "$*" == "$TAG -R $REPO --pattern *.rpm --pattern SHA256SUMS" ]]
        cp -- "$FIXTURE"/*.rpm "$FIXTURE/SHA256SUMS" . ;;
    'release verify-asset')
        [[ "$*" == "$TAG $2 -R $REPO" && -f $2 && $CASE != "bad-asset-$2" ]]
        op+=" $2" ;;
    'attestation verify')
        [[ "$*" == "$1 --repo $REPO --signer-workflow $REPO/.github/workflows/release.yml --source-digest $COMMIT --source-ref refs/tags/$TAG" ]]
        [[ $CASE != "missing-attestation-$1" ]]
        op+=" $1" ;;
    *) exit 99 ;;
esac
printf '%s\n' "$op" >> "$FIXTURE/calls"
'''
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "gh"
            executable.write_text(gh)
            executable.chmod(0o755)
            for workflow, step_name in (("packages.yml", "Verify exact published previous packages"),
                                        ("release.yml", "Download and verify exact previous immutable packages")):
                step = self.step(workflow, step_name)
                for case in ("valid", "historic", "mutable", "wrong-tag", "wrong-commit", "wrong-rpm", "wrong-arch", "duplicate",
                             "bad-checksum", "bad-asset-" + rpm, "bad-asset-SHA256SUMS",
                             "missing-attestation-" + rpm, "missing-attestation-SHA256SUMS"):
                    with self.subTest(workflow=workflow, case=case):
                        work = root / workflow / case
                        fixture = work / "fixture"
                        fixture.mkdir(parents=True)
                        (work / "scripts").symlink_to(PROJECT / "scripts", target_is_directory=True)
                        filename = rpm.replace("2.4.6", "2.4.5") if case == "wrong-rpm" else rpm
                        release_tag = "v2.4.5" if case == "historic" else tag
                        if case == "historic":
                            filename = rpm.replace("2.4.6-1.fc45.x86_64", "2.4.5-1.fc44.noarch")
                        if case == "wrong-arch":
                            filename = rpm.replace("x86_64", "noarch")
                        (fixture / filename).write_bytes(b"previous package")
                        row = f"{'0' * 64 if case == 'bad-checksum' else checksum}  {filename}\n"
                        (fixture / "SHA256SUMS").write_text(row * (2 if case == "duplicate" else 1))
                        env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"], TAG=release_tag,
                                   COMMIT=commit, REPO=repo, FIXTURE=str(fixture), CASE=case, GITHUB_REPOSITORY=repo,
                                   PREVIOUS_TAG="v2.4.5" if case == "wrong-tag" else release_tag,
                                   PREVIOUS_COMMIT="b" * 40 if case == "wrong-commit" else commit)
                        result = subprocess.run(["bash", "-e", "-c", step], cwd=work, env=env,
                                                capture_output=True, text=True, timeout=10)
                        receipt = work / "previous/PREVIOUS_SHA256SUMS"
                        if case in ("valid", "historic"):
                            calls = ["release view", "release verify", "release download",
                                     "release verify-asset " + filename, "attestation verify " + filename,
                                     "release verify-asset SHA256SUMS", "attestation verify SHA256SUMS"]
                            self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertEqual(receipt.read_text(), row)
                            self.assertEqual((fixture / "calls").read_text().splitlines(), calls)
                        else:
                            self.assertNotEqual(result.returncode, 0)
                            self.assertFalse(receipt.exists())

    def test_each_stress_iteration_runs_without_a_diagnostic_selector(self):
        step = self.step("stress.yml", "Repeat race-sensitive integration scenarios with bounded jitter")
        with tempfile.TemporaryDirectory() as temporary:
            user = Path(temporary) / "runuser"
            user.write_text('#!/bin/sh\ntest "$1 $2 $3" = "-u qualification --" || exit 98\nshift 3\nexec "$@"\n')
            user.chmod(0o755)
            probe = Path(temporary) / "bash"
            probe.write_text('#!/bin/sh\n'
                             'test "$*" = "./tests/mock-integration.sh --group stress-signals" || exit 65\n'
                             'test -z "${YTDLP_STRESS_FIRST_FAILURE+x}" || exit 66\n'
                             'echo stress-signals\n')
            probe.chmod(0o755)
            for shard in range(1, 5):
                with self.subTest(shard=shard):
                    env = dict(os.environ, STRESS_SHARD=str(shard), PATH=temporary + os.pathsep + os.environ["PATH"])
                    env.pop("YTDLP_STRESS_FIRST_FAILURE", None)
                    output = subprocess.check_output(["/bin/bash", "-c", step], env=env, text=True)
                    lines = output.splitlines()
                    expected = list(range(shard, 21, 4))
                    self.assertEqual(len(lines), 2 * len(expected))
                    for n, header, result in zip(expected, lines[::2], lines[1::2], strict=True):
                        self.assertTrue(header.startswith(f"=== mock jitter iteration {n}/20: "), header)
                        self.assertEqual(result, "stress-signals")

    def test_failed_fedora_provision_never_starts_tool_installation(self):
        """Require one exact provisioning attempt and no subsequent venv invocation."""
        expected = b"\0".join((b"timeout", b"--signal=TERM", b"--kill-after=10s", b"6m",
                               b"bash", b"./scripts/ci-fedora-media.sh", b""))
        stub = r'''#!/bin/sh
printf '%s\0' "${0##*/}" "$@" >>"${TRACE:?}" || exit 73
exit 71
'''
        for workflow, step_name in (
            ("real-tools.yml", "Install real engines"),
            ("real-tools.yml", "Install real engines and current yt-dlp stable"),
            ("release.yml", "Install current Fedora 45 engines and pinned yt-dlp"),
        ):
            with (
                self.subTest(workflow=workflow, step=step_name),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp)
                trace = root / "trace"
                for tool in ("timeout", "python3"):
                    executable = root / tool
                    executable.write_text(stub, encoding="ascii")
                    executable.chmod(0o700)
                source = self.step(workflow, step_name)
                p = subprocess.run(["/usr/bin/bash", "--norc", "-c", source], cwd=root,
                                   env={"PATH": tmp, "TRACE": str(trace), "RUNNER_TEMP": tmp},
                                   capture_output=True, timeout=2, check=False)
                self.assertEqual(p.returncode, 71, step_name)
                self.assertTrue(trace.is_file() and trace.read_bytes() == expected,
                                "unexpected provisioning trace")

    def test_fedora_media_refuses_arguments_before_provisioning(self):
        for argument in ("--help", ""):
            with self.subTest(argument=argument), tempfile.TemporaryDirectory() as empty:
                result = subprocess.run(["/usr/bin/bash", "--", PROJECT / "scripts/ci-fedora-media.sh", argument],
                                        env={"PATH": empty}, capture_output=True, timeout=5, check=False)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (64, b"", b"Usage: scripts/ci-fedora-media.sh\n"))

    def test_fedora_media_identity_tracks_installed_rpm_and_rejects_substitution(self):
        source = (PROJECT / "scripts/ci-fedora-media.sh").read_text()
        body, entry = source.rsplit('main "$@"', 1)
        self.assertFalse(entry.strip())
        with tempfile.TemporaryDirectory(prefix="media tools ") as tmp:
            root = Path(tmp)
            for tool in ("ffmpeg", "ffprobe"):
                target = root / tool
                target.write_text('#!/bin/sh\n[ "$#" = 1 ] && [ "$1" = -version ] || exit 64\n'
                                  'printf "%s\\n" "${0##*/}" >>"$CHECK_TOOLS" || exit 74\n'
                                  'printf "%s version %s\\n" "${0##*/}" "${VERSION}-1.fc45"\n', encoding="ascii")
                target.chmod(0o755)
            fixture = """
rpm() {
  [[ $# == 5 && $1 == -qf && $2 == --qf && $4 == -- &&
     ( $5 == "$CHECK_BIN/ffmpeg" || $5 == "$CHECK_BIN/ffprobe" ) ]] || return 83
  case $3 in
    '%{NAME}')
      if [[ $5 == "$CHECK_BIN/ffprobe" ]]; then printf '%s' "$PROBE_PKG"; else printf '%s' "$PKG"; fi ;;
    '%{NEVRA}') printf 'ffmpeg-10.2-1.fc45.x86_64' ;;
    '%{VERSION}') printf '10.2' ;;
    *) return 83 ;;
  esac
}
dnf() {
  [[ $# == 5 && $1 == repoquery && $2 == --installed && $3 == --queryformat &&
     $4 == '%{from_repo}' && $5 == ffmpeg-10.2-1.fc45.x86_64 ]] || return 83
  printf '%s' "$ORIGIN"
}
verify_media
"""
            wrong_package = "Error: {} comes from RPM package ffmpeg-free, expected ffmpeg.\n"
            both = ("ffmpeg", "ffprobe")
            for pkg, probe_pkg, origin, version, probes, verified, error in (
                    ("ffmpeg", "ffmpeg", "rpmfusion-free", "10.2", b"ffmpeg\nffprobe\n", both, ""),
                    ("ffmpeg", "ffmpeg", "rpmfusion-free-updates", "10.2", b"ffmpeg\nffprobe\n", both, ""),
                    ("ffmpeg-free", "ffmpeg-free", "updates", "10.2", b"", (), wrong_package.format("ffmpeg")),
                    ("ffmpeg-free", "ffmpeg-free", "rpmfusion-free", "10.2", b"", (), wrong_package.format("ffmpeg")),
                    ("ffmpeg", "ffmpeg-free", "rpmfusion-free", "10.2", b"ffmpeg\n", ("ffmpeg",),
                     wrong_package.format("ffprobe")),
                    ("ffmpeg", "ffmpeg", "rpmfusion-free-updates-testing", "10.2", b"", (),
                     "Error: unapproved origin for ffmpeg-10.2-1.fc45.x86_64: rpmfusion-free-updates-testing\n"),
                    ("ffmpeg", "ffmpeg", "rpmfusion-free", "10.20", b"ffmpeg\n", (),
                     "Error: ffmpeg reports 10.20-1.fc45, RPM version is 10.2.\n")):
                with self.subTest(pkg=pkg, probe_pkg=probe_pkg, origin=origin, version=version):
                    journal = root / "probes"
                    journal.write_bytes(b"")
                    env = dict(os.environ, PKG=pkg, PROBE_PKG=probe_pkg, ORIGIN=origin, VERSION=version,
                               CHECK_BIN=str(root), PATH=str(root) + os.pathsep + os.defpath, CHECK_TOOLS=str(journal))
                    result = subprocess.run(["bash", "-c", body + fixture], env=env, timeout=5,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 65 if error else 0, result.stderr)
                    self.assertEqual(result.stderr, error)
                    self.assertEqual(journal.read_bytes(), probes)
                    self.assertEqual(result.stdout.splitlines(), [
                        f"{tool}: 10.2-1.fc45; RPM ffmpeg-10.2-1.fc45.x86_64; repository {origin}"
                        for tool in verified
                    ])

    def test_pinned_engine_installation_preserves_hashes_and_pip_failure(self):
        lock = "scripts/dev-tools/yt-dlp-requirements.txt"
        lines = [line for line in (PROJECT / lock).read_text().splitlines() if not line.startswith("#")]
        self.assertEqual(lines, ["yt-dlp==2026.11.23 --hash=sha256:e9188e0c559905f7ee05acc1ba0b6fb3f310e7565bf6dea5f62b5300e0775e35"])
        for workflow, step in (("real-tools.yml", "Install real engines"),
                               ("release.yml", "Install current Fedora 45 engines and pinned yt-dlp"),
                               ("qualification.yml", "Install pinned yt-dlp")):
            script = self.step(workflow, step)
            with tempfile.TemporaryDirectory() as temporary:
                run = Path(temporary)
                binary = run / "yt-dlp-venv/bin"
                binary.mkdir(parents=True)
                pip = binary / "pip"
                pip.write_text('#!/bin/bash\nprintf "%s\\0" "$0" "$@" >>"$CHECK_ARGUMENTS" || exit 92\nexit "$CHECK_STATUS"\n')
                pip.chmod(0o755)
                (binary / "yt-dlp").symlink_to("/usr/bin/true")
                for status in (23, 0):
                    with self.subTest(workflow=workflow, status=status):
                        prefix = "set -Eeuo pipefail\npython3() { return 0; }\ntimeout() { return 0; }\n"
                        arguments = run / f"args-{status}"
                        env = dict(os.environ, RUNNER_TEMP=str(run), GITHUB_PATH=str(run/"path"),
                                   CHECK_ARGUMENTS=str(arguments), CHECK_STATUS=str(status))
                        result = subprocess.run(["bash", "-c", prefix + script], cwd=PROJECT, env=env,
                                                capture_output=True, timeout=5)
                        self.assertEqual(result.returncode, status, result.stderr)
                        self.assertTrue(arguments.is_file(), "pinned pip invocation did not record its arguments")
                        self.assertEqual(arguments.read_bytes().split(b"\0"),
                                         [os.fsencode(pip), b"--isolated", b"install", b"--disable-pip-version-check",
                                          b"--index-url", b"https://pypi.org/simple", b"--only-binary=:all:",
                                          b"--require-hashes", b"--requirement", os.fsencode(lock), b""])
                        self.assertEqual((run/"path").exists(), status == 0)

    def test_deno_bootstrap_refuses_bad_digest_before_extracting_or_executing(self):
        for step_name, expected_version in (
                ("Install verified Deno for shared-destination qualification", "2.9.8"),
                ("Install verified Deno for current-stable shared qualification", "2.9.8")):
            script = self.step("real-tools.yml", step_name)
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / "deno.zip"
                with zipfile.ZipFile(archive, "w") as output:
                    output.writestr("deno", '#!/bin/bash\nprintf executed >>"${CHECK_EXECUTE}"\n'
                                    'printf "deno %s\\n" "${CHECK_VERSION}"\n')
                digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                fixture = r'''
    curl() {
        printf '%s\0' "$@" >>"$RUNNER_TEMP/curl-argv"
        while (($#)); do
            if [[ $1 == --output ]]; then cp -- "${CHECK_ARCHIVE}" "$2"; return; fi
            shift
        done
        return 99
    }
    unzip() { printf inspect >>"${CHECK_EXTRACT}"; command unzip "$@"; }
    '''
                for condition, valid_digest, installed_version, expected in (
                        ("bad-digest", False, expected_version, 1),
                        ("wrong-version", True, "0.0.0", 1),
                        ("valid", True, expected_version, 0)):
                    with self.subTest(step=step_name, condition=condition):
                        run = root / condition
                        run.mkdir()
                        current = re.sub(r"readonly archive_sha=[0-9a-f]{64}",
                                         "readonly archive_sha=" + (digest if valid_digest else "0" * 64), script)
                        env = dict(os.environ, RUNNER_TEMP=str(run), GITHUB_PATH=str(run / "path"),
                                   CHECK_ARCHIVE=str(archive), CHECK_EXECUTE=str(run / "execute"),
                                   CHECK_EXTRACT=str(run / "extract"), CHECK_VERSION=installed_version)
                        result = subprocess.run(["bash", "-c", fixture + current], env=env,
                                                capture_output=True, timeout=10, check=False)
                        self.assertEqual(result.returncode, expected, result.stderr)
                        arguments = (run / "curl-argv").read_bytes().split(b"\0")
                        self.assertEqual(arguments.count(b"--output"), 1)
                        self.assertEqual(arguments.count(b"--retry"), 1)
                        self.assertEqual(arguments[arguments.index(b"--retry") + 1], b"3")
                        self.assertEqual(arguments.count(b"--retry-connrefused"), 1)
                        self.assertEqual((run / "extract").exists(), valid_digest)
                        self.assertEqual((run / "execute").exists(), valid_digest)
                        self.assertEqual((run / "path").exists(), expected == 0)

    def test_current_stable_metadata_requires_bounded_official_stable_release(self):
        import contextlib
        import io
        from types import SimpleNamespace
        import urllib.error
        import urllib.request

        script = self.step("real-tools.yml", "Install real engines and current yt-dlp stable")
        program = script.split("<<'PY_STABLE_VERSION'\n", 1)[1].split("\nPY_STABLE_VERSION", 1)[0]
        valid = {"name": "yt-dlp", "version": "2026.8.19", "yanked": False, "requires_python": ">=3.10"}
        variants = [("valid", json.dumps({"info": valid}).encode(), True)]
        for name, replacement in (("prerelease", {"version": "2026.8.19rc1"}),
                                  ("development", {"version": "2026.8.19.dev1"}),
                                  ("multiline", {"version": "2026.8.19\nFORGED=value"}),
                                  ("invalid-calendar", {"version": "2026.2.30"}),
                                  ("non-string", {"version": 2026}),
                                  ("other-project", {"name": "other-project"}),
                                  ("yanked", {"yanked": True})):
            variants.append((name, json.dumps({"info": dict(valid, **replacement)}).encode(), False))
        variants.extend((("missing-info", b"{}", False), ("invalid-json", b"broken", False),
                         ("oversized", b" " * (8 * 1024 * 1024 + 1), False)))
        with tempfile.TemporaryDirectory() as temporary:
            for name, payload, accepted in variants:
                with self.subTest(variant=name):
                    destination = Path(temporary) / (name + ".json")
                    calls = []

                    def read(size):
                        calls.append(("read", size))
                        return payload

                    def open_response(source, timeout):
                        calls.append(("open", source, timeout))
                        return contextlib.nullcontext(SimpleNamespace(read=read))

                    def opener(handler):
                        with self.assertRaisesRegex(ValueError, "redirects"):
                            handler.redirect_request(None, None, 302, "redirect", {}, "http://fixture.invalid/")
                        return SimpleNamespace(open=open_response)

                    output = io.StringIO()
                    with patch.object(sys, "argv", ["-", str(destination)]), \
                            patch.object(urllib.request, "build_opener", side_effect=opener), \
                            contextlib.redirect_stdout(output):
                        if accepted:
                            exec(compile(program, "workflow-stable-metadata", "exec"), {})
                        else:
                            with self.assertRaises((ValueError, KeyError)):
                                exec(compile(program, "workflow-stable-metadata", "exec"), {})
                    self.assertEqual(calls, [("open", "https://pypi.org/pypi/yt-dlp/json", 30),
                                             ("read", 8 * 1024 * 1024 + 1)])
                    self.assertEqual(destination.exists(), accepted)
                    self.assertEqual(output.getvalue(), "2026.8.19\n" if accepted else "")
                    if accepted:
                        record = json.loads(destination.read_text())
                        self.assertEqual(record["package_version"], valid["version"])
                        self.assertEqual(record["source"], "https://pypi.org/pypi/yt-dlp/json")
                        self.assertIsNotNone(datetime.fromisoformat(record["observed_at"]).tzinfo)
            with patch.object(urllib.request, "build_opener", side_effect=urllib.error.URLError("unavailable")):
                with self.assertRaises(urllib.error.URLError):
                    exec(compile(program, "workflow-stable-metadata", "exec"), {})

    def test_current_stable_installs_exact_selected_version_or_preserves_failure(self):
        script = self.step("real-tools.yml", "Install real engines and current yt-dlp stable")
        # Exercise version resolution and installation with a local pip fixture.
        script = "set -Eeuo pipefail\n" + script[script.index('python3 -m venv "${RUNNER_TEMP}/yt-dlp-venv"'):]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for variant, pip_status, installed, expected in (("valid", 0, "2026.8.19", 0),
                                                            ("dependency-refusal", 23, "2026.8.19", 23),
                                                            ("substituted-version", 0, "2026.7.4", 1)):
                with self.subTest(variant=variant):
                    run = root / variant
                    binary = run / "yt-dlp-venv/bin"
                    binary.mkdir(parents=True)
                    python = binary / "python"
                    python.write_text('#!/bin/bash\nif [[ $1 == - ]]; then printf "2026.8.19\\n"; '
                                      'else printf "%s\\n" "${CHECK_INSTALLED}"; fi\n')
                    python.chmod(0o755)
                    pip = binary / "pip"
                    pip.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >"${CHECK_ARGUMENTS}"\n'
                                   'exit "${CHECK_PIP_STATUS}"\n')
                    pip.chmod(0o755)
                    env = dict(os.environ, RUNNER_TEMP=str(run), GITHUB_ENV=str(run / "env"),
                               GITHUB_PATH=str(run / "path"), CHECK_ARGUMENTS=str(run / "arguments"),
                               CHECK_INSTALLED=installed, CHECK_PIP_STATUS=str(pip_status))
                    result = subprocess.run(["bash", "-c", "python3() { return 0; }\n" + script],
                                            env=env, capture_output=True, timeout=10, check=False)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    arguments = (run / "arguments").read_text().splitlines()
                    self.assertEqual(arguments[-1], "yt-dlp[pin-curl-cffi]==2026.8.19")
                    self.assertNotIn("--upgrade", arguments)
                    self.assertEqual((run / "env").exists(), not expected)
                    self.assertEqual((run / "path").exists(), not expected)

    def test_current_stable_version_record_rejects_multiline_and_run_rejects_substitution(self):
        record = self.step("real-tools.yml", "Record resolved current-stable tool versions")
        run = self.step("real-tools.yml", "Run current-stable shared-destination GUI and CLI qualification")
        fixture = r'''
deno() { [[ $# == 1 && $1 == --version ]] && printf 'deno 2.9.4\n'; }
aria2c() { [[ $# == 1 && $1 == --version ]] && printf 'aria2 fixture\n'; }
ffmpeg() { [[ $# == 2 && $1 == -hide_banner && $2 == -version ]] && printf 'ffmpeg fixture\n'; }
ffprobe() { [[ $# == 2 && $1 == -hide_banner && $2 == -version ]] && printf 'ffprobe fixture\n'; }
timeout() {
    /bin/bash -c 'printf "%s\0" "${YTDLP_REAL_BINARY:?}" "$@" >>"${CHECK_RUN}"' bash "$@"
}
'''
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "yt-dlp-venv/bin"
            binary.mkdir(parents=True)
            for name, body in (
                    ("yt-dlp", '[[ $# == 3 && $1 == --ignore-config && $2 == --no-plugin-dirs && $3 == --version ]]'
                     ' || exit 64\nprintf "%s\\n" "${CHECK_VERSION}"'),
                    ("python", """[[ $# == 2 && $1 == -c && $2 == *'version("yt-dlp")'* ]] || exit 64"""
                     '\nprintf "%s\\n" "${CHECK_PACKAGE_VERSION}"'),
                    ("pip", '[[ $# == 4 && $1 == --isolated && $2 == --no-cache-dir && $3 == list && $4 == --format=freeze ]]'
                     ' || exit 64\nprintf "fixture==1\\n"')):
                path = binary / name
                path.write_text("#!/bin/bash\n" + body + "\n")
                path.chmod(0o755)
            evidence = root / "shared-destination-evidence"
            evidence.mkdir()
            (evidence / "stable-resolution.json").write_text('{"package_version":"2026.8.19"}\n')
            env = dict(os.environ, RUNNER_TEMP=str(root), GITHUB_ENV=str(root / "env"),
                       TMPDIR=str(root / "evidence"), CHECK_RUN=str(root / "invoked"),
                       CURRENT_STABLE_YTDLP_PACKAGE_VERSION="2026.8.19", CHECK_PACKAGE_VERSION="2026.8.19")
            env.pop("YTDLP_REAL_BINARY", None)
            for version, expected in (("2026.08.19\nFORGED=value", 1), ("2026.08.19", 0)):
                with self.subTest(version=version):
                    result = subprocess.run(["bash", "-c", fixture + record],
                                            env=dict(env, CHECK_VERSION=version), capture_output=True,
                                            timeout=10, check=False)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    self.assertEqual((root / "env").exists(), not expected)
                    self.assertEqual((evidence / "tool-versions.log").exists(), not expected)
            self.assertEqual((root / "env").read_text(), "CURRENT_STABLE_YTDLP_VERSION=2026.08.19\n")
            self.assertEqual((evidence / "tool-versions.log").read_bytes(),
                             b'{"package_version":"2026.8.19"}\nyt-dlp: 2026.08.19\n'
                             b'deno 2.9.4\naria2 fixture\nffmpeg fixture\nffprobe fixture\nfixture==1\n')
            for selected, expected in (("2026.07.04", 1), ("2026.08.19", 0)):
                with self.subTest(selected=selected):
                    result = subprocess.run(["bash", "-c", fixture + run],
                                            env=dict(env, CHECK_VERSION="2026.08.19", CURRENT_STABLE_YTDLP_VERSION=selected),
                                            capture_output=True, timeout=10, check=False)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    self.assertEqual((root / "invoked").exists(), not expected)
            self.assertEqual((root / "invoked").read_bytes().split(b"\0"), [
                os.fsencode(binary / "yt-dlp"), b"--signal=TERM", b"--kill-after=10s", b"8m",
                b"bash", b"./tests/repeat-qualification.sh", b"--runs", b"1", b"--jobs", b"1",
                b"--label", b"Shared-destination real tools", b"--",
                b"python3", b"-B", b"./tests/multi-instance-real.py", b"",
            ])

    def test_current_stable_deno_metadata_policy_fails_closed(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from importlib import metadata

        script = self.step("real-tools.yml", "Validate current-stable shared prerequisites")
        program = script.split("<<'PY_DENO_COMPAT'\n", 1)[1].split("\nPY_DENO_COMPAT", 1)[0]
        # pip supplies PEP 508 parsing in the workflow venv. Replace only that
        # external parser so ordinary repository validation need not install pip.
        usable = SimpleNamespace(name="deno", marker=None, url=None, specifier={"2.9.8"})
        too_new = copy.copy(usable)
        too_new.specifier = {"99.0.0"}
        direct = copy.copy(usable)
        direct.url = "https://fixture.invalid/deno.whl"
        other_extra = copy.copy(too_new)
        other_extra.marker = SimpleNamespace(evaluate=lambda context: context["extra"] == "pin-deno")
        unrelated = copy.copy(too_new)
        unrelated.name = "other-runtime"
        modules = {
            "pip._vendor.packaging.requirements": SimpleNamespace(Requirement=lambda value: value),
            "pip._vendor.packaging.version": SimpleNamespace(Version=lambda value: value),
        }
        for requirements, version, accepted in (
                ([usable], "2.9.8", True), ([usable], "2.9.4", False),
                ([usable, other_extra, unrelated], "2.9.8", True),
                ([], "2.9.8", False), ([other_extra], "2.9.8", False),
                ([too_new], "2.9.8", False), ([usable, too_new], "2.9.8", False),
                ([direct], "2.9.8", False)):
            with self.subTest(requirements=requirements, version=version), patch.dict(sys.modules, modules), \
                    patch.object(sys, "argv", ["-", version]), \
                    patch.object(metadata, "requires", return_value=requirements), \
                    contextlib.redirect_stdout(io.StringIO()):
                if accepted:
                    exec(compile(program, "workflow-deno-compatibility", "exec"), {})
                else:
                    with self.assertRaisesRegex(SystemExit, "does not satisfy"):
                        exec(compile(program, "workflow-deno-compatibility", "exec"), {})

    def test_development_artifact_names_bind_source_and_run_across_consumer_reruns(self):
        text = (PROJECT / ".github/workflows/packages.yml").read_text()
        rpm_names = re.findall(r"(?m)^          name: (rpm-under-test-.+)$", text)
        # Producer and consumer share a run-scoped identity even if only the
        # consumer is rerun. Attempt metadata belongs to the artifact producer.
        self.assertEqual(rpm_names, [
            "rpm-under-test-${{ github.sha }}-${{ github.run_id }}",
            "rpm-under-test-${{ github.sha }}-${{ github.run_id }}",
        ])
        self.assertNotIn("name: deb-under-test-${{ github.sha }}-${{ github.run_id }}", text)

    def test_ordinary_same_version_package_candidate_keeps_real_upgrade_baseline(self):
        script = self.step("packages.yml", "Resolve previous semantic-version release")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            engine = root / "src/download-video.sh"
            engine.parent.mkdir()
            engine.write_text('#!/bin/bash\nprintf "download-video.sh version 2.3.26\\n"\n')
            engine.chmod(0o755)
            fixture = r'''
git() {
    case $1 in
        rev-parse) printf '%s\n' "${CHECK_COMMIT}" ;;
        merge-base) [[ ${CHECK_ANCESTRY} == yes ]] ;;
        *) printf 'Unexpected Git operation\n' >&2; return 99 ;;
    esac
}
gh() {
    [[ $1 == api ]] || return 99
    [[ ${CHECK_API_FAILURE} == no ]] || return 17
    printf '%s\n' "${CHECK_RELEASES}"
}
'''
            for releases, ancestry, api_failure, expected in (
                    ("v99.0.0\nv2.3.26\nv2.3.17", "yes", "no", 0),
                    ("v2.3.26\nv2.3.17", "no", "no", 65),
                    ("v2.3.26", "yes", "no", 65),
                    ("v2.3.26\nv2.3.17", "yes", "yes", 17)):
                with self.subTest(releases=releases, ancestry=ancestry, api_failure=api_failure):
                    output = root / "output"
                    output.unlink(missing_ok=True)
                    env = dict(os.environ, GITHUB_OUTPUT=str(output), CHECK_COMMIT=SOURCE,
                               GITHUB_EVENT_NAME="pull_request", GITHUB_HEAD_REF="ordinary-change",
                               GITHUB_REPOSITORY="fixture/project", CHECK_RELEASES=releases,
                               CHECK_ANCESTRY=ancestry, CHECK_API_FAILURE=api_failure)
                    result = subprocess.run(["bash", "-c", fixture + script], cwd=root, env=env,
                                            capture_output=True, timeout=10, check=False)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if expected == 0:
                        self.assertEqual(output.read_text(),
                                         f"tag=v2.3.17\nversion=2.3.17\ncommit={SOURCE}\n")
                    else:
                        self.assertFalse(output.exists())

    def test_release_still_refuses_tag_version_mismatch(self):
        script = self.step("release.yml", "Verify tag and versions")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # The actual candidate carriers retain their real source/published checks.
            for path in ("src/download-video.sh", "src/install-fedora.sh", "README.md", "README.fr.md",
                         "test-static.sh", "CHANGELOG.md", "scripts/check-push-version.py",
                         "scripts/release/update-published-version.py",
                         "packaging/rpm/yt-dlp-aria2-downloader-gui.spec"):
                destination = root / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(PROJECT / path, destination)
            version = subprocess.check_output([str(root / "src/download-video.sh"), "--version"], text=True).split()[-1]
            fixture = 'git() { if [[ $1 == rev-parse ]]; then printf "%s\\n" "${GITHUB_SHA}"; fi; }\n'
            for tag, expected in (("v" + version, 0), ("v999.9.9", 65)):
                with self.subTest(tag=tag):
                    result = subprocess.run(["bash", "-c", fixture + script], cwd=root,
                                            env=dict(os.environ, RELEASE_TAG=tag, GITHUB_SHA=SOURCE,
                                                     GITHUB_EVENT_NAME="push"), capture_output=True,
                                            timeout=10, check=False)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if expected:
                        self.assertIn(b"release executable version mismatch", result.stderr)

    def test_release_payloads_require_the_exact_fedora_package_before_attestation(self):
        script = self.step("release.yml", "Verify payloads and checksums")
        name = "yt-dlp-aria2-downloader-gui-2.4.6"
        for arch, extra, success in (("x86_64", False, True), ("noarch", False, False),
                                     ("x86_64", True, False)):
            with self.subTest(arch=arch, extra=extra), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                dist = root / "dist"
                dist.mkdir()
                (root / "packaging/keys").mkdir(parents=True)
                (root / "packaging/keys/RPM-GPG-KEY-OscarFrog").write_bytes(b"public test key")
                (root / "src").mkdir()
                (root / "src/install-fedora.sh").write_bytes(b"test installer")
                (dist / f"{name}.zip").write_bytes(b"test archive")
                (dist / f"{name}-1.fc45.{arch}.rpm").write_bytes(b"test package")
                if extra:
                    (dist / ".unexpected").write_bytes(b"foreign data")
                result = subprocess.run(["bash", "-c", script], cwd=root, capture_output=True,
                                        env=dict(os.environ, RELEASE_TAG="v2.4.6"), timeout=5)
                self.assertEqual(result.returncode == 0, success, result.stderr)
                sums = dist / "SHA256SUMS"
                self.assertEqual(sums.exists(), success)
                if success:
                    expected = {f"{name}.zip", f"{name}-1.fc45.x86_64.rpm", "install-fedora.sh", "RPM-GPG-KEY-OscarFrog"}
                    self.assertEqual({path.name for path in dist.iterdir()}, expected | {"SHA256SUMS"})
                    for row in sums.read_text().splitlines():
                        digest, filename = row.split("  ")
                        self.assertEqual(hashlib.sha256((dist / filename).read_bytes()).hexdigest(), digest)
                        expected.remove(filename)
                    self.assertFalse(expected)

    def test_existing_publication_accepts_only_identical_bytes(self):
        script = self.step("release.yml", "Publish and verify immutable release")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "dist").mkdir()
            (root / "published").mkdir()
            names = ("fixture.zip", "fixture.fc45.x86_64.rpm", "install-fedora.sh",
                     "RPM-GPG-KEY-OscarFrog", "SHA256SUMS")
            for name in names:
                (root / "dist" / name).write_text("tested bytes\n")
                (root / "published" / name).write_text("tested bytes\n")
            fixture = r'''
gh() {
    [[ $1 == release ]] || return 99
    case $2 in
        view)
            if [[ $# == 3 ]]; then return 0; fi
            case $5 in
                assets) printf '%s\n' fixture.zip fixture.fc45.x86_64.rpm install-fedora.sh RPM-GPG-KEY-OscarFrog SHA256SUMS ;;
                isImmutable) printf 'true\n' ;;
                *) return 99 ;;
            esac ;;
        download) cp -- "published/${7}" "${5}/${7}" ;;
        verify|verify-asset) return 0 ;;
        *) printf 'Forbidden publication mutation: %s\n' "$2" >&2; return 99 ;;
    esac
}
'''
            for changed in (False, True):
                with self.subTest(changed=changed):
                    if changed:
                        (root / "dist/fixture.fc45.x86_64.rpm").write_text("different source payload\n")
                    result = subprocess.run(["bash", "-c", fixture + script], cwd=root,
                                            env=dict(os.environ, RELEASE_TAG="v2.3.26",
                                                     GITHUB_REPOSITORY="fixture/project"),
                                            capture_output=True, timeout=10, check=False)
                    self.assertEqual(result.returncode, 65 if changed else 0, result.stderr)
                    if changed:
                        self.assertIn(b"differs byte-for-byte", result.stderr)


class PassiveDiagnosticsTests(unittest.TestCase):
    """Exercise passive reads and the real Fedora non-root step without running suites."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "ci_diagnostics", PROJECT / "scripts/ci-validation-diagnostics.py")
        cls.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.helper)

    def directories(self, root):
        diagnostics, logs = root / "diagnostics", root / "logs"
        for directory in (diagnostics, logs):
            directory.mkdir(mode=0o700)
        return diagnostics, logs

    @staticmethod
    @contextlib.contextmanager
    def close_log_resource(close, *arguments):
        """Close a test-owned resource once and keep any assertion or setup failure primary."""
        try:
            yield
        except BaseException as primary:
            try:
                close(*arguments)
            except BaseException as secondary:
                number = secondary.errno if isinstance(secondary, OSError) else None
                primary.add_note(f"Log fixture cleanup also failed ({type(secondary).__name__}, errno {number}).")
            raise
        else:
            close(*arguments)

    @contextlib.contextmanager
    def open_log_reader(self, diagnostics):
        """Give each subtest its own reader and directory, releasing both before the next."""
        directory = self.helper.private_directory(str(diagnostics))
        with self.close_log_resource(os.close, directory):
            reader = self.helper.LogReader(directory)
            with self.close_log_resource(reader.close):
                yield reader

    def test_directory_close_failure_preserves_primary_and_releases_child(self):
        with tempfile.TemporaryDirectory() as temporary:
            for cleanup_failure in (False, True):
                with self.subTest(cleanup_failure=cleanup_failure):
                    real_open, real_close = os.open, os.close
                    opened, closed = [], []
                    primary = OSError(errno.EIO, "injected after closing the parent")

                    def open_directory(*args, **kwargs):
                        handle = real_open(*args, **kwargs)
                        opened.append(handle)
                        return handle

                    def close_directory(handle):
                        closed.append(handle)
                        real_close(handle)
                        if len(closed) == 1:
                            raise primary
                        if cleanup_failure:
                            raise OSError(errno.EIO, "injected after closing the child")

                    try:
                        with patch.object(self.helper.os, "open", open_directory), \
                                patch.object(self.helper.os, "close", close_directory), self.assertRaises(OSError) as failure:
                            self.helper.private_directory(temporary)
                        self.assertIs(failure.exception, primary)
                        self.assertEqual(bool(getattr(primary, "__notes__", ())), cleanup_failure)
                        self.assertEqual(len(opened), 2)
                        self.assertEqual(closed, opened)
                        for handle in opened:
                            with self.assertRaises(OSError) as invalid:
                                os.fstat(handle)
                            self.assertEqual(invalid.exception.errno, errno.EBADF)
                    finally:
                        for handle in set(opened) - set(closed):
                            real_close(handle)

    def test_passive_close_consumes_each_log_even_after_two_errors(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            helper.publish(str(diagnostics), str(logs))
            directory = helper.private_directory(str(diagnostics))
            with self.close_log_resource(os.close, directory):
                reader = helper.LogReader(directory)
                real_close = os.close
                checking_close = False

                def release_logs():
                    if not checking_close:
                        reader.close()
                        return
                    # Once the close under test has taken ownership, rescue only unvisited logs.
                    with contextlib.ExitStack() as remaining:
                        for handle in owned - set(attempts):
                            remaining.enter_context(self.close_log_resource(real_close, handle))

                with self.close_log_resource(release_logs):
                    reader.attach()
                    owned = {record["fd"] for record in reader.logs.values()}
                    self.assertEqual(len(owned), 2)
                    attempts = []
                    first = OSError(errno.EIO, "private first close")
                    second = OSError(errno.ENOSPC, "private second close")

                    def refuse_after_close(handle):
                        self.assertIn(handle, owned)
                        attempts.append(handle)
                        real_close(handle)
                        raise first if len(attempts) == 1 else second

                    checking_close = True
                    with patch.object(os, "close", side_effect=refuse_after_close):
                        with self.assertRaises(OSError) as failure:
                            reader.close()
                        self.assertIs(failure.exception, first)
                        self.assertEqual(set(attempts), owned)
                        self.assertEqual(len(attempts), 2)
                        self.assertEqual(reader.logs, {})
                        reader.close()
                        self.assertEqual(len(attempts), 2)
                    self.assertEqual(getattr(first, "__notes__", ()), [f"Descriptor cleanup also failed (errno {errno.ENOSPC})."])
                    for handle in owned:
                        with self.assertRaises(OSError) as released:
                            os.fstat(handle)
                        self.assertEqual(released.exception.errno, errno.EBADF)

    def test_passive_sample_error_survives_two_log_and_directory_close_errors(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            helper.publish(str(diagnostics), str(logs))
            first = OSError(errno.ESTALE, "private sample failure")
            real_close, real_directory = os.close, helper.private_directory
            owned, attempts = {}, []

            def open_directory(path):
                handle = real_directory(path)
                if path == str(diagnostics):
                    owned[handle] = "directory"
                return handle

            def failed_sample(reader, *, final):
                self.assertFalse(final)
                reader.attach()
                owned.update((record["fd"], name) for name, record in reader.logs.items())
                self.assertEqual(set(owned.values()), {"directory", *helper.LOG_NAMES})
                raise first

            def refuse_after_close(handle):
                real_close(handle)
                if handle in owned:
                    attempts.append(handle)
                    raise OSError(errno.EIO, "private close message")

            try:
                with (patch.object(helper, "private_directory", side_effect=open_directory),
                      patch.object(helper.LogReader, "sample", failed_sample),
                      patch.object(os, "close", side_effect=refuse_after_close)):
                    with self.assertRaises(OSError) as failure:
                        helper.observe(str(diagnostics))
                self.assertIs(failure.exception, first)
                self.assertEqual(sorted(attempts), sorted(owned))
                self.assertEqual(getattr(first, "__notes__", ()), [f"Descriptor cleanup also failed (errno {errno.EIO})."] * 3)
                for handle in owned:
                    with self.assertRaises(OSError) as released:
                        os.fstat(handle)
                    self.assertEqual(released.exception.errno, errno.EBADF)
            finally:
                for handle in set(owned) - set(attempts):
                    real_close(handle)

    def test_passive_publish_link_error_survives_close_of_both_directories(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            real_close, real_directory = os.close, helper.private_directory
            owned, attempts = {}, []
            first = OSError(errno.EROFS, "private publication failure")

            def open_directory(path):
                handle = real_directory(path)
                owned[handle] = path
                return handle

            def refuse_after_close(handle):
                real_close(handle)
                if handle in owned:
                    attempts.append(handle)
                    raise OSError(errno.EBUSY, "private close message")

            try:
                with (patch.object(helper, "private_directory", side_effect=open_directory),
                      patch.object(os, "close", side_effect=refuse_after_close),
                      patch.object(os, "link", side_effect=first) as link):
                    with self.assertRaises(OSError) as failure:
                        helper.publish(str(diagnostics), str(logs))
                self.assertIs(failure.exception, first)
                self.assertEqual(set(owned.values()), {str(diagnostics), str(logs)})
                self.assertEqual(sorted(attempts), sorted(owned))
                self.assertEqual(getattr(first, "__notes__", ()), [f"Descriptor cleanup also failed (errno {errno.EBUSY})."] * 2)
                link.assert_called_once()
                self.assertFalse((diagnostics / "logs.json").exists())
                for handle in owned:
                    with self.assertRaises(OSError) as released:
                        os.fstat(handle)
                    self.assertEqual(released.exception.errno, errno.EBADF)
            finally:
                for handle in set(owned) - set(attempts):
                    real_close(handle)

    def test_partial_attach_releases_the_only_log_then_admits_both_on_retry(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            helper.publish(str(diagnostics), str(logs))
            with self.open_log_reader(diagnostics) as reader:
                first, second = helper.LOG_NAMES
                record = logs / second
                record.chmod(0o644)
                admitted = []
                open_file = helper.private_file

                def record_open(parent, name, **kwargs):
                    handle = open_file(parent, name, **kwargs)
                    if name == first:
                        admitted.append(handle)
                    return handle

                with patch.object(helper, "private_file", side_effect=record_open):
                    with self.assertRaisesRegex(ValueError, "^file is not private, regular and owned$"):
                        reader.attach()
                self.assertEqual(len(admitted), 1)
                self.assertFalse(reader.attached)
                self.assertEqual(reader.logs, {})
                with self.assertRaises(OSError) as released:
                    os.fstat(admitted[0])
                self.assertEqual(released.exception.errno, errno.EBADF)
                record.chmod(0o600)
                self.assertEqual(set(reader.sample()), set(helper.LOG_NAMES))
                self.assertTrue(reader.attached)

    def test_failed_private_file_stat_is_never_a_missing_rendezvous(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            helper.publish(str(diagnostics), str(logs))
            with self.open_log_reader(diagnostics) as reader:
                first = FileNotFoundError(errno.ENOENT, "private stat failure")
                real_close = os.close
                attempts = []

                def refuse_after_close(handle):
                    attempts.append(handle)
                    real_close(handle)
                    raise OSError(errno.EIO, "private close failure")

                with (patch.object(os, "fstat", side_effect=first),
                      patch.object(os, "close", side_effect=refuse_after_close)):
                    with self.assertRaises(FileNotFoundError) as failure:
                        reader.attach()
                self.assertIs(failure.exception, first)
                self.assertEqual(getattr(first, "__notes__", ()), [f"Descriptor cleanup also failed (errno {errno.EIO})."])
                self.assertEqual(len(attempts), 1)
                with self.assertRaises(OSError) as released:
                    os.fstat(attempts[0])
                self.assertEqual(released.exception.errno, errno.EBADF)
                self.assertFalse(reader.attached)
                self.assertFalse(reader.logs)

    def test_publish_requires_complete_progress_before_linking_rendezvous(self):
        helper = self.helper
        real_write = os.write
        for stalled in (False, True):
            with self.subTest(stalled=stalled), tempfile.TemporaryDirectory() as temporary:
                diagnostics, logs = self.directories(Path(temporary))
                calls = []

                def partial(handle, remainder):
                    calls.append(len(remainder))
                    if stalled and len(calls) > 1:
                        return 0
                    return real_write(handle, remainder[:5])

                with patch.object(os, "write", side_effect=partial):
                    if stalled:
                        with self.assertRaises(OSError) as failure:
                            helper.publish(str(diagnostics), str(logs))
                        self.assertEqual(failure.exception.errno, errno.EIO)
                    else:
                        helper.publish(str(diagnostics), str(logs))
                self.assertGreater(len(calls), 1)
                self.assertEqual(calls[0] - calls[1], 5)
                if stalled:
                    self.assertFalse((diagnostics / "logs.json").exists())
                else:
                    metadata = logs.stat()
                    self.assertEqual(json.loads((diagnostics / "logs.json").read_bytes()),
                                     {"directory": str(logs), "device": metadata.st_dev, "inode": metadata.st_ino})

    def test_counter_keeps_the_read_errno_if_close_also_fails(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "aggregate"
            path.write_bytes(b"unused")
            real_close = os.close
            calls = []

            def refuse_after_close(handle):
                calls.append(handle)
                real_close(handle)
                raise OSError(errno.EIO, "private cleanup message")

            with (patch.object(os, "read", side_effect=OSError(errno.EACCES, "private read message")) as read,
                  patch.object(os, "close", side_effect=refuse_after_close)):
                self.assertEqual(helper.counter(path), {"error": "PermissionError", "errno": errno.EACCES})
            self.assertEqual(calls, [read.call_args.args[0]])
            with self.assertRaises(OSError) as released:
                os.fstat(calls[0])
            self.assertEqual(released.exception.errno, errno.EBADF)

    def test_rendezvous_read_admits_short_reads_and_refuses_a_valid_prefix_followed_by_data(self):
        helper = self.helper
        for trailing in (False, True):
            with self.subTest(trailing=trailing), tempfile.TemporaryDirectory() as temporary:
                diagnostics, logs = self.directories(Path(temporary))
                helper.publish(str(diagnostics), str(logs))
                record = diagnostics / "logs.json"
                original_size = record.stat().st_size
                if trailing:
                    with record.open("ab") as stream:
                        stream.write(b"unexpected")
                with self.open_log_reader(diagnostics) as reader:
                    real_read = os.read
                    counts = []

                    def short_read(handle, limit):
                        if os.fstat(handle).st_ino != record.stat().st_ino:
                            self.fail("unexpected descriptor while reading rendezvous")
                        chunk = real_read(handle, min(limit, original_size if trailing else 7))
                        counts.append(len(chunk))
                        return chunk

                    with patch.object(os, "read", side_effect=short_read):
                        if trailing:
                            with self.assertRaisesRegex(json.JSONDecodeError, "Extra data"):
                                reader.attach()
                            self.assertFalse(reader.attached)
                            self.assertEqual(reader.logs, {})
                        else:
                            reader.attach()
                            self.assertTrue(reader.attached)
                            self.assertEqual(set(reader.logs), set(helper.LOG_NAMES))
                    self.assertGreater(len(counts), 1)
                    self.assertEqual(sum(counts), record.stat().st_size)
                    self.assertEqual(counts[-1], 0)

    def test_exact_vocabulary_does_not_disclose_valid_prefix_secrets(self):
        helper = self.helper
        accepted = b"Mock scenario: config-crlf"
        self.assertEqual(helper.selected_line(accepted), accepted.decode())
        for label in (b"failed-download-close", b"failed-download-view", b"failed-download-silent-filter",
                      b"gui-directory-download-video.sh", b"gui-directory-progress-monitor.sh"):
            line = b"Mock scenario: " + label
            self.assertEqual(helper.selected_line(line), line.decode())
        for line in (b"Mock scenario: secret-token-valid-alnum",
                     b"Mock scenario: failed-download", b"Mock scenario: failed-download-other",
                     b"Mock scenario: gui-directory-other.sh", b"Mock scenario: failed-download-view ",
                     b"Mock scenario: failed-download-view\xff", b"Payload unknown.sh: " + b"a" * 64,
                     b"Payload private-process-signals.sh: " + b"a" * 63,
                     accepted + b"-secret-token", accepted + b" secret-token",
                     b"Payload secret-token: " + b"a" * 64,
                     b"Payload download-video.sh: " + b"x" * 64):
            with self.subTest(line=line):
                self.assertIsNone(helper.selected_line(line))
        for line, expected in (
            (b"FAIL: https://private.invalid/?secret-token", "failure-diagnostic-present"),
            (b"Installed helper contract passed: /secret-token", "installed-helper-contract-passed"),
            (b"Payload download-video.sh: " + b"a" * 64, "installed-payload-checked"),
            (b"Payload private-process-signals.sh: " + b"a" * 64, "installed-payload-checked"),
        ):
            self.assertEqual(helper.selected_line(line), expected)
            self.assertNotIn("secret-token", helper.selected_line(line))

    def test_open_log_descriptors_preserve_late_data_after_unlink(self):
        helper = self.helper
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        diagnostics, logs = self.directories(Path(temporary))
        helper.publish(str(diagnostics), str(logs))
        directory = helper.private_directory(str(diagnostics))
        self.addCleanup(os.close, directory)
        reader = helper.LogReader(directory)
        self.addCleanup(reader.close)
        self.assertEqual(set(reader.sample()), {"mock-gui-state.log", "packaging.log"})
        with (logs / "mock-gui-state.log").open("ab") as producer:
            for name in helper.LOG_NAMES:
                (logs / name).unlink()
            logs.rmdir()
            producer.write(b"Mock scenario: config-crlf\nFAIL: secret-token\n")
            producer.flush()
            sample = reader.sample()["mock-gui-state.log"]
            self.assertEqual(sample["events"], ["Mock scenario: config-crlf",
                                                "failure-diagnostic-present"])
            self.assertNotIn("secret-token", json.dumps(sample))

    def test_refuses_unsafe_paths_rendezvous_and_log_files_without_blocking(self):
        helper = self.helper
        variants = ("directory-link", "ancestor-link", "permissions", "wrong-owner",
                    "record-link", "oversize-record", "wrong-identity", "log-link", "log-fifo")
        for variant in variants:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                diagnostics, logs = self.directories(root)
                helper.publish(str(diagnostics), str(logs))
                if variant in ("directory-link", "ancestor-link", "permissions", "wrong-owner"):
                    target = str(diagnostics)
                    if variant == "directory-link":
                        (root / "alias").symlink_to(diagnostics)
                        target = str(root / "alias")
                    elif variant == "ancestor-link":
                        (root / "alias").symlink_to(root)
                        target = str(root / "alias/diagnostics")
                    elif variant == "permissions":
                        diagnostics.chmod(0o755)
                    owner = os.geteuid() + (1 if variant == "wrong-owner" else 0)
                    with patch.object(helper.os, "geteuid", return_value=owner):
                        if variant in ("directory-link", "ancestor-link"):
                            with self.assertRaises(OSError) as failure:
                                helper.private_directory(target)
                            self.assertEqual(failure.exception.errno, errno.ENOTDIR)
                        else:
                            with self.assertRaisesRegex(ValueError, "^directory is not private and owned$"):
                                helper.private_directory(target)
                    continue
                record = diagnostics / "logs.json"
                if variant == "record-link":
                    record.rename(diagnostics / "original")
                    record.symlink_to(diagnostics / "original")
                elif variant == "oversize-record":
                    record.write_bytes(b"secret-token" * helper.MAX_READ)
                elif variant == "wrong-identity":
                    payload = json.loads(record.read_text())
                    payload["inode"] += 1
                    record.write_text(json.dumps(payload))
                elif variant.startswith("log-"):
                    (logs / helper.LOG_NAMES[0]).unlink()
                    if variant == "log-link":
                        (logs / helper.LOG_NAMES[0]).symlink_to(record)
                    else:
                        os.mkfifo(logs / helper.LOG_NAMES[0], 0o600)
                with self.open_log_reader(diagnostics) as reader:
                    if variant in ("record-link", "log-link"):
                        with self.assertRaises(OSError) as failure:
                            reader.sample()
                        self.assertEqual(failure.exception.errno, errno.ELOOP)
                    else:
                        reason = {"oversize-record": "rendezvous exceeds bound",
                                  "wrong-identity": "runner directory identity changed",
                                  "log-fifo": "file is not private, regular and owned"}[variant]
                        with self.assertRaisesRegex(ValueError, "^" + reason + "$"):
                            reader.sample()
                    self.assertFalse(reader.attached)
                    self.assertFalse(reader.logs)

    def test_unknown_and_oversized_lines_and_total_read_bound(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            helper.publish(str(diagnostics), str(logs))
            path = logs / helper.LOG_NAMES[0]
            path.write_bytes(b"x" * (helper.MAX_LINE + 1) + b"Mock scenario: config-crlf\n"
                             b"Mock scenario: secret-token\nMock scenario: config-crlf\n")
            with self.open_log_reader(diagnostics) as reader:
                sample = reader.sample()[helper.LOG_NAMES[0]]
                self.assertEqual(sample["events"], ["Mock scenario: config-crlf"])
                with patch.object(helper, "MAX_LOG_BYTES", sample["bytes_read"] + 7):
                    with path.open("ab") as producer:
                        producer.write(b"secret-token" * 50)
                    bounded = reader.sample()[helper.LOG_NAMES[0]]
                    self.assertTrue(bounded["size_bound"])
                    self.assertEqual(bounded["bytes_read"], sample["bytes_read"] + 7)
                    self.assertEqual(reader.sample()[helper.LOG_NAMES[0]]["events"], [])

    def test_observer_real_counters_stop_and_finite_bound(self):
        import contextlib
        import io
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            helper.publish(str(diagnostics), str(logs))
            (diagnostics / "done").touch(mode=0o600)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(helper.observe(str(diagnostics)), 0)
            row = json.loads(output.getvalue())
            self.assertTrue(row["done"])
            self.assertTrue(row["logs_attached"])
            self.assertIn("/proc/stat", row["counters"])
            self.assertEqual(len(row["counters"]["/proc/loadavg"]["value"].split()), 3)
            (diagnostics / "done").unlink()
            output = io.StringIO()
            with patch.object(helper, "MAX_SAMPLES", 2), patch.object(helper.time, "sleep"), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(helper.observe(str(diagnostics)), 70)
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertTrue(rows[-1]["expired"])
            # The observer must outlive FULL and its KILL grace, even when
            # the last suite never produces a completion event.
            output = io.StringIO()
            with patch.object(helper.time, "monotonic", side_effect=[0, 610, 610, 629, 629, 630]), \
                    patch.object(helper.time, "sleep"), contextlib.redirect_stdout(output):
                self.assertEqual(helper.observe(str(diagnostics)), 70)
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual([(row["elapsed_seconds"], row["expired"]) for row in rows],
                             [(610, False), (629, False), (630, True)])
            self.assertEqual(helper.MAX_SAMPLES, 631)
            with patch.object(helper.os, "open", side_effect=PermissionError(13, "secret-token")):
                self.assertEqual(helper.counter("/proc/stat"), {"error": "PermissionError", "errno": 13})

    def test_done_requires_handoff_and_drains_tail_beyond_one_chunk(self):
        import contextlib
        import io
        helper = self.helper
        for variant in ("missing", "tail", "size-bound"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as temporary:
                diagnostics, logs = self.directories(Path(temporary))
                if variant != "missing":
                    helper.publish(str(diagnostics), str(logs))
                    size = helper.MAX_READ * 2 if variant == "tail" else helper.MAX_LOG_BYTES + 1
                    (logs / helper.LOG_NAMES[0]).write_bytes(
                        b"x" * size + b"\nMock scenario: config-crlf\n")
                (diagnostics / "done").touch(mode=0o600)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    status = helper.observe(str(diagnostics))
                row = json.loads(output.getvalue())
                self.assertEqual(status, 0 if variant == "tail" else 65)
                self.assertEqual(row["complete"], variant == "tail")
                if variant == "tail":
                    self.assertEqual(row["logs"][helper.LOG_NAMES[0]]["last_event"],
                                     "Mock scenario: config-crlf")
                elif variant == "size-bound":
                    self.assertTrue(row["logs"][helper.LOG_NAMES[0]]["size_bound"])
                    self.assertEqual(row["logs"][helper.LOG_NAMES[0]]["bytes_read"],
                                     helper.MAX_LOG_BYTES)
                else:
                    self.assertFalse(row["logs_attached"])

    def test_failed_fstat_closes_the_opened_descriptor(self):
        # A failed close can leak a descriptor; its number may also have a new owner.
        # Let the probe process reap its own descriptors after the observation.
        with tempfile.TemporaryDirectory() as temporary:
            (Path(temporary) / "done").touch(mode=0o600)
            probe = (
                "import runpy, sys\n"
                "case = runpy.run_path(sys.argv[1])['PassiveDiagnosticsTests']\n"
                "case.setUpClass()\n"
                "case().check_failed_fstat(sys.argv[2])\n"
            )
            result = subprocess.run(
                [sys.executable, "-IB", "-c", probe, __file__, temporary],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        self.assertEqual(result.stdout, b"fstat refusal checked\n")

    def check_failed_fstat(self, temporary):
        """Check closure before this single-use worker exits and releases its fd table."""
        helper = self.helper
        directory = helper.private_directory(temporary)
        opened = []
        real_open = os.open
        first = OSError(errno.EIO, "fixture")

        def record_open(*args, **kwargs):
            descriptor = real_open(*args, **kwargs)
            opened.append(descriptor)
            return descriptor

        with (patch.object(helper.os, "open", side_effect=record_open) as acquire,
              patch.object(helper.os, "fstat", side_effect=first) as stat,
              self.assertRaises(OSError) as failed_stat):
            helper.private_file(directory, "done")
        acquire.assert_called_once()
        descriptor, = opened
        stat.assert_called_once_with(descriptor)
        self.assertIs(failed_stat.exception, first)
        with self.assertRaises(OSError) as released:
            os.fstat(descriptor)
        self.assertEqual(released.exception.errno, errno.EBADF)
        print("fstat refusal checked")

    def test_publish_does_not_replace_existing_rendezvous(self):
        helper = self.helper
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            record = diagnostics / "logs.json"
            record.write_text("preserve-me")
            record.chmod(0o600)
            with self.assertRaises(FileExistsError):
                helper.publish(str(diagnostics), str(logs))
            self.assertEqual(record.read_text(), "preserve-me")

    def test_runner_consumes_optional_variable_before_any_child(self):
        source = (PROJECT / "tests/run-all.sh").read_text()
        admission = source.split("is_fedora_45_x86_64() (", 1)[1].split("\n)\n", 1)[0]
        main = "is_fedora_45_x86_64() (" + admission + "\n)\n" + source[source.rindex("\nmain() {\n"):]
        fixture = r'''
set -euo pipefail
parse_arguments() { DOCTOR_ONLY=false; LIST_ONLY=false; PROFILE=full; JOBS=4; }
validate_shell_file_arrays() { :; }
validate_suite_manifest() { :; }
test_runner_initialize() { TEST_RUNNER_LOG_DIR=${CHECK_LOGS}; }
test_runner_exit_cleanup() { printf 'runner EXIT fixture reached\n'; }
test_runner_now_ms() { printf '1\n'; }
test_runner_format_duration() { printf -v "$2" '0.000s'; }
run_static_validation() {
    python3 -c 'import os, sys; sys.exit("private rendezvous leaked to validation child" if "YTDLP_ARIA2_CI_DIAGNOSTICS_DIR" in os.environ else 0)'
    [[ -f ${CHECK_DIAGNOSTICS}/logs.json ]]
    printf 'private rendezvous, child environment clean\n'
}
run_integration_suites() { run_static_validation; }
'''
        with tempfile.TemporaryDirectory() as temporary:
            diagnostics, logs = self.directories(Path(temporary))
            result = subprocess.run(["bash", "-c", fixture + main], cwd=PROJECT,
                                    env=dict(os.environ, PROJECT_DIR=str(PROJECT),
                                             CHECK_LOGS=str(logs), CHECK_DIAGNOSTICS=str(diagnostics),
                                             YTDLP_ARIA2_CI_DIAGNOSTICS_DIR=str(diagnostics)),
                                    capture_output=True, text=True, timeout=5, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines().count("runner EXIT fixture reached"), 1)
            self.assertEqual(result.stdout.count("child environment clean"), 2)
            self.assertEqual(json.loads((diagnostics / "logs.json").read_text())["directory"], str(logs))

    def test_real_workflow_step_preserves_statuses_and_observer_failure(self):
        script = VersionBoundaryTests.step("shell.yml", "Run validation", job="validate-nonroot")
        command = "timeout --signal=TERM --kill-after=10s 10m bash ./tests/run-all.sh --jobs 4"
        self.assertIn(command, script)
        self.assertEqual(script.count("./tests/run-all.sh"), 1)
        fixture = r'''
umask "${CHECK_INCOMING_UMASK}"
TMPDIR="${RUNNER_TEMP}"
runuser() {
    [[ "$*" == "-u qualification -- bash -se" ]] || return 97
    ( source /dev/stdin )
}
python3() {
    if [[ ${4:-} == observe && ${CHECK_OBSERVER_FAILURE} == 1 ]]; then
        command python3 "$1" "$2" "$3" "$4" "${CHECK_INVALID_DIAGNOSTICS}"
        return
    fi
    command python3 "$@"
}
timeout() {
    [[ "$*" == '--signal=TERM --kill-after=10s 10m bash ./tests/run-all.sh --jobs 4' ]] || return 98
    # Exercise the EXIT path before normal collection or log handoff.
    if [[ ${CHECK_COMMAND_STATUS} == 27 ]]; then exit 27; fi
    shift 3
    if [[ ${CHECK_TIMEOUT} == 1 ]]; then
        command timeout --signal=TERM --kill-after=10s 0.05s "$@"
    else
        "$@"
    fi
}
'''
        cases = ((0, False, False, 0), (23, False, False, 23), (27, False, False, 27),
                 (0, True, False, 124), (0, False, True, 65), (23, False, True, 23))
        for case, incoming_umask in ((case, mask) for case in cases for mask in ("0022", "0077")):
            command_status, expired, observer_failed, expected = case
            with self.subTest(status=expected, expired=expired, observer_failed=observer_failed,
                              umask=incoming_umask), \
                    tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                for directory in ("scripts", "tests", "runner-temp", "logs"):
                    (root / directory).mkdir(mode=0o700)
                (root / "invalid").mkdir(mode=0o755)
                (root / "invalid").chmod(0o755)
                shutil.copyfile(PROJECT / "scripts/ci-validation-diagnostics.py",
                                root / "scripts/ci-validation-diagnostics.py")
                (root / "tests/run-all.sh").write_text(r'''
set -euo pipefail
[[ $(umask) == "${CHECK_INCOMING_UMASK}" ]] || exit 96
command python3 -I -B scripts/ci-validation-diagnostics.py publish \
    "${YTDLP_ARIA2_CI_DIAGNOSTICS_DIR}" "${CHECK_LOGS}"
printf 'Mock scenario: config-crlf\n' >"${CHECK_LOGS}/mock-gui-state.log"
if [[ ${CHECK_TIMEOUT} == 1 ]]; then sleep 1; fi
exit "${CHECK_COMMAND_STATUS}"
''')
                result = subprocess.run(["bash", "-c", fixture + script], cwd=root,
                                        env=dict(os.environ, RUNNER_TEMP=str(root / "runner-temp"),
                                                 CHECK_LOGS=str(root / "logs"),
                                                 CHECK_INVALID_DIAGNOSTICS=str(root / "invalid"),
                                                 CHECK_INCOMING_UMASK=incoming_umask,
                                                 CHECK_COMMAND_STATUS=str(command_status),
                                                 CHECK_TIMEOUT=str(int(expired)),
                                                 CHECK_OBSERVER_FAILURE=str(int(observer_failed))),
                                        capture_output=True, text=True, timeout=5, check=False)
                self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
                records = list((root / "runner-temp").glob("*/samples.jsonl"))
                self.assertEqual(len(records), 1)
                self.assertTrue((records[0].parent / "done").is_file())
                if not observer_failed:
                    rows = [json.loads(line) for line in records[0].read_text().splitlines()]
                    self.assertTrue(rows[-1]["done"])
                self.assertIn(f"Validation status: {124 if expired else command_status};", result.stdout)


class SharedDestinationPublicEvidenceTests(unittest.TestCase):
    # Public examples of inputs that must stay out of exported evidence.
    # Check the values independently so a leak with its field label removed still fails.
    EXAMPLE_FIELDS = (
        ('argv[1]=', 'fixture-only-argument'),
        ('url=https://example.invalid/', 'fixture-only-path'),
        ('Cookie: session=', 'fixture-only-session'),
        ('QUALIFICATION_TOKEN=', 'fixture-only-identifier'),
    )

    def assert_examples_absent(self, data):
        for _, marker in self.EXAMPLE_FIELDS:
            self.assertNotIn(marker.encode('ascii'), data)

    def setUp(self):
        spec = importlib.util.spec_from_file_location('shared_destination', PROJECT / 'tests/multi-instance-real.py')
        self.driver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.driver)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.private = self.root / 'container' / 'private'
        self.fixture = self.private / 'shared-destination-real-fixture0'
        self.fixture.mkdir(parents=True)
        self.output = self.root / 'workspace' / 'public'
        self.output.parent.mkdir()
        self.raw_lines = '\n'.join(prefix + value for prefix, value in self.EXAMPLE_FIELDS)
        self.log = '\n'.join(
            (
                '=== Shared-destination real tools 1/1 ===',
                'Evidence: ' + str(self.fixture),
                self.raw_lines,
                self.driver.PASS_LINE,
                'Qualification passed.',
                'Shared-destination real tools 1/1: PASS (60.000s)',
                '',
            )
        )
        (self.private / 'qualification.log').write_text(self.log)

    def write_fixture(self, name, value):
        (self.fixture / name).write_text(json.dumps(value) + '\n')

    def test_scripted_dialog_refuses_an_incomplete_opening_record(self):
        executable = self.root / 'zenity'
        self.driver.write_scripted_zenity(executable)
        program = compile(executable.read_bytes(), str(executable), 'exec')
        real_write = os.write
        for label, count in (('zero', 0), ('prefix', 5)):
            with self.subTest(label=label):
                record = self.root / (label + '.dialogs.log')
                observed = []

                def write_prefix(handle, payload):
                    observed.append((handle, os.fstat(handle), payload))
                    return real_write(handle, payload[:count])

                old_mask = os.umask(0o077)
                try:
                    with (patch.dict(os.environ, FIXTURE_LABEL=label, FIXTURE_DIALOG_LOG_DIR=str(self.root)),
                          patch.object(sys, 'argv', [str(executable), '--version']),
                          patch.object(os, 'write', side_effect=write_prefix),
                          contextlib.redirect_stdout(io.StringIO()) as output,
                          contextlib.redirect_stderr(io.StringIO()) as errors,
                          self.assertRaises(SystemExit) as failure):
                        exec(program, {'__name__': '__main__'})
                finally:
                    os.umask(old_mask)
                self.assertEqual(failure.exception.code, 70)
                self.assertEqual(errors.getvalue(), 'Scripted Zenity fixture failed\n')
                self.assertEqual(output.getvalue(), '')
                self.assertEqual(len(observed), 1)
                handle, identity, payload = observed[0]
                self.assertTrue(os.path.samestat(identity, record.stat()))
                self.assertTrue(payload.endswith(b'\n'))
                row = json.loads(payload)
                self.assertEqual((row['label'], row['event'], row['dialog']), (label, 'dialog-opened', 'version'))
                self.assertEqual(record.read_bytes(), payload[:count])
                with self.assertRaises(OSError) as closed:
                    os.fstat(handle)
                self.assertEqual(closed.exception.errno, errno.EBADF)

    def fill(self):
        # Construct the simulated transcript from the scenario contract, independently of
        # the validator’s expected-files set. This fixture is only a unit-test input.
        groups = {
            0: [
                'native-resumed',
                'after-conflict',
                'stopping-independent',
                'stopping-relaunch',
                'new-before-old',
                *[f'cycle{i}-{c}' for i in range(3) for c in 'BCD'],
            ],
            75: [
                'conflict-other-url',
                'conflict-other-profile',
                'stopping-contender',
                'truncated-other',
                'old-before-new-0',
                'old-before-new-1',
            ],
            143: ['cycle0-A', 'cycle1-A', 'cycle2-A', 'conflict-owner', 'stopping-owner', 'truncated-owner'],
        }
        self.write_fixture('fixture-environment.log', {'private': self.raw_lines})
        self.write_fixture('qualification-errors.json', [])
        self.write_fixture(
            'fixture-tools.log', dict(process_scope='authenticated-consumers', yt_dlp_version='2026.11.23',
                                      yt_dlp_kind='ELF', deno_version='2.9.8')
        )
        events = []
        for status, labels in groups.items():
            for label in labels:
                labels_events = [(1, 'launched'), (9, 'parent-exited'), (11, 'consumers-observed-quiescent')]
                if status != 75:
                    labels_events.append((2, 'bytes-served-barrier'))
                if status == 143 and (label.startswith('cycle') or label == 'stopping-owner'):
                    labels_events.append((4, 'closure-request'))
                if label == 'stopping-owner':
                    labels_events.extend(
                        (
                            (3, 'consumer-stopped-with-open-fd'),
                            (5, 'reservation-refused-before-last-access'),
                            (12, 'staging-cleaned'),
                        )
                    )
                events.extend((t, label, event) for t, event in sorted(labels_events))
                self.write_fixture(label + '.log', self.raw_lines)
                self.write_fixture(
                    label + '.status.log',
                    dict(monotonic_ns=15, label=label, parent_status=status, event='parent-status-before-rescue'),
                )
                for suffix, ts in (('.before-rescue.json', 10), ('.final-before-rescue.json', 14)):
                    self.write_fixture(label + suffix, dict(monotonic_ns=ts, live={}, zombies=[101], url_in_argv=[]))
        self.write_fixture('events.json', events)
        for label in ('cycle0-A', 'cycle0-B', 'cycle0-C', 'cycle1-A', 'cycle1-C', 'stopping-owner'):
            rows = [
                dict(monotonic_ns=i, label=label, event='dialog-result', dialog=kind, status=0, dialog_error=None)
                for i, kind in enumerate(('entry', 'list', 'file-selection'), 1)
            ]
            rows.append(
                dict(
                    monotonic_ns=4,
                    label=label,
                    event='dialog-opened',
                    dialog='progress',
                    status=None,
                    dialog_error=None,
                )
            )
            (self.fixture / (label + '.dialogs.log')).write_text(''.join(json.dumps(r) + '\n' for r in rows))

    def test_real_files_staged_without_free_text_or_private_sources(self):
        self.fill()
        self.driver.stage_evidence(self.private, self.output)
        files = [f for f in self.output.rglob('*') if f.is_file()]
        self.assertEqual(len(files), 88)
        for path in files:
            self.assert_examples_absent(path.read_bytes())
        self.assertEqual(
            json.loads((self.output / self.fixture.name / 'cycle0-A.final-before-rescue.json').read_bytes())['zombies'],
            [101],
        )
        self.assertTrue((self.output / self.fixture.name / 'stopping-owner.status.log').is_file())

    def require_rejection(self):
        result = subprocess.run(
            [sys.executable, '-IB', self.driver.__file__, '--stage-evidence', self.private, self.output],
            capture_output=True,
        )
        self.assertEqual(result.returncode, 65)
        self.assert_examples_absent(result.stderr)
        self.assert_examples_absent(result.stdout)
        self.assertFalse(self.output.exists())

    def test_summary_or_incomplete_bundle_never_proves_success(self):
        self.require_rejection()
        self.fill()
        for name in (
            'qualification-errors.json',
            'events.json',
            'truncated-other.status.log',
            'cycle0-C.before-rescue.json',
            'stopping-owner.final-before-rescue.json',
            'fixture-tools.log',
        ):
            with self.subTest(name=name):
                p = self.fixture / name
                valid = p.read_bytes()
                p.unlink()
                self.require_rejection()
                p.write_bytes(valid)
        for name, corrupt in (
            ('events.json', '{'),
            (
                'events.json',
                json.dumps(
                    [r for r in json.loads((self.fixture / 'events.json').read_bytes()) if r[1] != 'truncated-owner']
                ),
            ),
            (
                'stopping-owner.status.log',
                json.dumps(
                    dict(monotonic_ns=15, label='cycle0-A', parent_status=143, event='parent-status-before-rescue')
                ),
            ),
            (
                'cycle0-A.final-before-rescue.json',
                json.dumps(dict(monotonic_ns=14, live={}, zombies=[], url_in_argv=[[1, 1]])),
            ),
        ):
            with self.subTest(file=name):
                p = self.fixture / name
                valid = p.read_bytes()
                p.write_text(corrupt)
                self.require_rejection()
                p.write_bytes(valid)

    def test_only_complete_scripted_dialog_records_are_exported(self):
        self.fill()
        name = 'cycle0-A.dialogs.log'
        log = self.fixture / name
        data = log.read_bytes()
        self.assertTrue(data.endswith(b'\n'))
        lines = data.splitlines(keepends=True)
        self.assertGreaterEqual(len(lines), 2)
        for damaged in (data[:-1], data.replace(b'\n', b'\r')):
            with self.subTest(damage=damaged[-1:]):
                log.write_bytes(damaged)
                self.require_rejection()

        failure = self.log.replace(self.driver.PASS_LINE, '').replace(
            'Qualification passed.', 'Qualification FAILED; evidence preserved.'
        ).replace('PASS (60.000s)', 'FAIL (status 1, 60.000s)')
        (self.private / 'qualification.log').write_text(failure)
        for index, (damaged, expected) in enumerate(((data[:-1], lines[:-1]), (lines[0][:-1], []))):
            with self.subTest(complete=len(expected)):
                out = self.output.with_name(f'partial-dialog-{index}')
                log.write_bytes(damaged)
                self.driver.stage_evidence(self.private, out, partial=True)
                self.assertIn('Qualification FAILED', (out / 'qualification.log').read_text())
                exported = out / self.fixture.name / name
                if expected:
                    self.assertEqual(exported.read_bytes(), b''.join(expected))
                else:
                    self.assertFalse(exported.exists())

    def test_foreign_link_special_files_and_old_host_paths_are_refused(self):
        self.fill()
        name = self.fixture / 'foreign.json'
        name.write_text(self.raw_lines)
        self.require_rejection()
        name.unlink()
        status = self.fixture / 'after-conflict.status.log'
        original = self.root / 'other'
        status.rename(original)
        status.symlink_to(original)
        self.require_rejection()
        status.unlink()
        os.link(original, status)
        self.require_rejection()
        status.unlink()
        os.mkfifo(status)
        self.require_rejection()
        status.unlink()
        original.rename(status)
        host = self.root / 'host'
        host.mkdir()
        (host / 'qualification.log').write_text(self.log)
        with self.assertRaises(AssertionError):
            self.driver.stage_evidence(host, self.output)
        self.driver.stage_evidence(self.private, self.output)
        self.assertTrue((self.output / self.fixture.name / 'events.json').is_file())

    def test_summary_for_another_fixture_and_impossible_conflict_transfer_are_rejected(self):
        self.fill()
        summary = self.private / 'qualification.log'
        summary.write_text(self.log.replace(self.fixture.name, 'shared-destination-real-foreign0'))
        self.require_rejection()
        summary.write_text(self.log)
        events = self.fixture / 'events.json'
        rows = json.loads(events.read_bytes())
        self.write_fixture('events.json', [*rows, [5, 'truncated-other', 'bytes-served-barrier']])
        self.require_rejection()

    def test_partial_export_binds_launch_close_to_the_original_scenario(self):
        primary = dict(phase='scenario', label=None, category='operating-system-error', errno=13)
        close = dict(phase='launch-log-close', label='cycle0-A', category='operating-system-error')
        later = dict(phase='terminal-observation', label='cycle0-A')
        cases = {
            'no-errno': ([primary, close], True),
            'orphan': ([close], False),
            'wrong-parent': ([later, close], False),
            'late': ([primary, later, close], False),
            'parent-label': ([dict(primary, label='cycle0-A'), close], False),
            'no-primary-category': ([{'phase': 'scenario', 'label': None}, close], False),
            'no-label': ([primary, dict(close, label=None)], False),
            'no-category': ([primary, {'phase': 'launch-log-close', 'label': 'cycle0-A'}], False),
            'repeated': ([primary, close, close], False),
        }
        (self.private / 'qualification.log').write_text(
            'Evidence: ' + str(self.fixture) + '\nQualification FAILED; evidence preserved.\n'
            'Shared-destination real tools 1/1: FAIL (status 1, 2.124s)\n')
        for case, (rows, admitted) in cases.items():
            with self.subTest(case=case):
                self.write_fixture('qualification-errors.json', rows)
                output = self.root / ('public-launch-' + case)
                self.driver.stage_evidence(self.private, output, partial=True)
                published = output / self.fixture.name / 'qualification-errors.json'
                self.assertTrue((output / 'qualification.log').is_file())
                self.assertEqual(published.exists(), admitted)
                if admitted:
                    self.assertEqual(json.loads(published.read_bytes()), rows)


    def test_partial_export_keeps_actual_failure_and_excludes_invalid_bytes(self):
        phases = [('scenario', 13), ('launch-log-close', 5), ('terminal-observation', 5),
                  ('descendant-rescue', 1), ('descendant-rescue-close', 5),
                  ('observer-close', 5), ('observer-utilities-close', 9)]
        records = [dict(phase=phase, label=None if phase in ('scenario', 'observer-utilities-close') else 'stopping-owner',
                        category='operating-system-error', errno=number)
                   for phase, number in phases]
        self.write_fixture('qualification-errors.json', records)
        self.write_fixture('cycle0-A.log', self.raw_lines)
        (self.fixture / 'events.json').write_text(self.raw_lines)
        (self.private / 'qualification.log').write_text(
            'Evidence: ' + str(self.fixture) + '\n' + self.raw_lines
            + '\nQualification FAILED; evidence preserved.\nShared-destination real tools 1/1: FAIL (status 1, 2.124s)\n'
        )
        self.driver.stage_evidence(self.private, self.output, partial=True)
        public = self.output / self.fixture.name
        self.assertEqual(json.loads((public / 'qualification-errors.json').read_bytes()), records)
        self.write_fixture('qualification-errors.json', [*records, dict(phase='unknown', label=None)])
        other = self.root / 'unknown-phase-export'
        self.driver.stage_evidence(self.private, other, partial=True)
        self.assertFalse((other / self.fixture.name / 'qualification-errors.json').exists())
        self.assertIn('FAIL (status 1', (other / 'qualification.log').read_text())
        self.assertFalse((public / 'events.json').exists())
        self.assertFalse((public / 'cycle0-A.log').exists())
        self.assertIn('FAIL (status 1', (self.output / 'qualification.log').read_text())
        for path in self.output.rglob('*'):
            if path.is_file():
                self.assert_examples_absent(path.read_bytes())

    def test_partial_without_a_unique_matching_receipt_retains_only_safe_failure_summary(self):
        self.fill()
        failure = 'Qualification FAILED; evidence preserved.\nShared-destination real tools 1/1: FAIL (status 13, 1.000s)\n'
        for variant, receipt in (('absent', ''), ('contradictory', 'Evidence: /tmp/shared-destination-real-foreign0\n'),
                                 ('ambiguous', ('Evidence: ' + str(self.fixture) + '\n') * 2)):
            with self.subTest(variant=variant):
                output = self.output.parent / variant
                (self.private / 'qualification.log').write_text(receipt + self.raw_lines + '\n' + failure)
                self.driver.stage_evidence(self.private, output, partial=True)
                self.assertEqual([f.name for f in output.iterdir()], ['qualification.log'])
                self.assertEqual((output / 'qualification.log').read_text(), failure)
                self.assertTrue((self.fixture / 'cycle0-A.status.log').is_file())

    def test_stable_requires_selected_and_executed_versions(self):
        self.fill()
        tools = self.fixture / 'fixture-tools.log'
        tools.write_text(tools.read_text().replace('2026.11.23', '2026.08.19'))
        meta = dict(
            source='https://pypi.org/pypi/yt-dlp/json',
            package_version='2026.8.19',
            observed_at='2026-11-25T12:00:00+00:00',
            requires_python='>=3.10',
        )
        (self.private / 'stable-resolution.json').write_text(json.dumps(meta))
        with self.assertRaises(AssertionError):
            self.driver.stage_evidence(self.private, self.output, current_stable=True)
        lines = [
            json.dumps(meta),
            'yt-dlp: 2026.08.19',
            'deno 2.9.8 (stable, release, x86_64-unknown-linux-gnu)',
            'v8 15.0.245.2-rusty',
            'typescript 6.0.3',
            'certifi==2026.7.22',
            'cffi==2.1.1',
            'pycparser==3.0',
            'aria2 version 1.37.0',
            'ffmpeg version 9.0.2-4.fc45 Fedora',
            'ffprobe version 9.0.2 Fedora',
            'curl_cffi==0.16.0',
            'yt-dlp==2026.8.19',
        ]
        versions = self.private / 'tool-versions.log'
        versions.write_text('\n'.join(lines).replace('deno 2.9.8', 'deno 2.9.4'))
        with self.assertRaises(AssertionError):
            self.driver.stage_evidence(self.private, self.output, current_stable=True)
        versions.write_text('\n'.join(lines))
        self.driver.stage_evidence(self.private, self.output, current_stable=True)
        record = (self.output / 'tool-versions.log').read_text().splitlines()
        for expected in (
            'deno: 2.9.8',
            'certifi: 2026.7.22',
            'cffi: 2.1.1',
            'pycparser: 3.0',
            'v8: 15.0.245.2-rusty',
            'typescript: 6.0.3',
            'ffmpeg: 9.0.2-4.fc45',
        ):
            self.assertIn(expected, record)


class ContractRegisterTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.database = Path(private.name) / "register.sqlite"
        with contextlib.closing(sqlite3.connect(self.database)) as db:
            db.executescript("""
                CREATE TABLE meta(cle TEXT, valeur TEXT);
                CREATE TABLE declarations(fichier, id, langue, nature, qualifie, ligne,
                                          colonne, fin, signature, parametres, compte);
                CREATE TABLE sites(fichier, id, porteur, langue, nature, ligne, colonne,
                                   cible_textuelle, operandes, usage, flux, auxiliaire, supplement);
            """)
            db.executemany("INSERT INTO meta VALUES (?, ?)", [("commit", HEAD), ("arbre", TREE)])
            for name, lang in (("t.sh", "Bash"), ("t.py", "Python"), ("é.rs", "Rust")):
                db.execute("INSERT INTO declarations VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (name, name + "-d", lang, "function", "same", 1, 1, 3, "()", "[]", 1))
                db.execute("INSERT INTO sites VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (name, name + "-s", name + "-d", lang, "call", 2, 1, "same",
                            '["needle"]', "return", None, 0, 0))
            db.execute("INSERT INTO sites(fichier, id) VALUES ('t.py', NULL)")
            db.execute("INSERT INTO sites VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("t.py", "helper", "t.py-d", "Python", "callback", 3, 5, "same",
                        '[]', None, None, 1, 0))
            db.execute("INSERT INTO declarations VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       ("é.rs", "embedded", "Python", "lambda", "nested", 3, 5, 3, "()", None, 0))
            db.commit()
        self.digest = hashlib.sha256(self.database.read_bytes()).hexdigest()

    def invoke(self, *files, digest=None, tree=TREE, details=False, options=()):
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-contracts.py"), "query",
                   "--register", str(self.database), "--sha256", digest or self.digest,
                   "--commit", HEAD, "--tree", tree]
        if details:
            command.append("--details")
        return subprocess.run([*command, *options, "--", *files], capture_output=True, timeout=10)

    def test_queue_ranks_distinct_ordinary_sites_and_keeps_partial_decisions(self):
        with contextlib.closing(sqlite3.connect(self.database)) as db:
            db.execute("INSERT INTO sites VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("t.py", "extra", "t.py-d", "Python", "call", 3, 1, "same",
                        '[]', None, None, 0, 1))
            db.commit()
        self.digest = hashlib.sha256(self.database.read_bytes()).hexdigest()
        names = ("é.rs", "t.sh", "t.py")
        initial = self.invoke(*names, options=("--queue", "1"))
        self.assertEqual((initial.returncode, initial.stderr), (0, b""))
        report = json.loads(initial.stdout)
        self.assertIsNone(report["decisions_sha256"])
        self.assertEqual(report["queue"], {
            "ordinary_sites": 4, "reported_reviewed": 0, "remaining": 4, "group_count": 3,
            "groups": [{"language": "Python", "spelling": "same", "remaining": 2,
                        "first": {"id": "t.py-s", "file": "t.py", "line": 2, "column": 1}}],
        })
        ledger = self.database.with_name("decisions.json")
        complete = dict(target=True, binding=True, behavior=True, evidence="receipt:42")
        ledger.write_bytes(json.dumps({
            "schema": 1, "commit": HEAD, "tree": TREE, "register_sha256": self.digest,
            "sites": {"t.py-s": complete, "extra": dict(complete, behavior=False)},
        }).encode())
        digest = hashlib.sha256(ledger.read_bytes()).hexdigest()
        result = self.invoke(*reversed(names), details=True,
                             options=("--queue", "3", "--decisions", str(ledger), "--decisions-sha256", digest))
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        report = json.loads(result.stdout)
        self.assertEqual(report["decisions_sha256"], digest)
        queue = report["queue"]
        self.assertEqual((queue["reported_reviewed"], queue["remaining"]), (1, 3))
        self.assertEqual([(group["language"], group["ids"]) for group in queue["groups"]],
                         [("Bash", ["t.sh-s"]), ("Python", ["extra"]), ("Rust", ["é.rs-s"])])
        self.assertEqual(report["files"]["t.py"], {"ordinary_sites": 2, "auxiliary_sites": 1,
                                                  "indexed_declarations": 1, "additional_declarations": 0})
        self.assertNotIn(b"needle", result.stdout)

    def test_queue_refuses_unbound_or_ambiguous_decisions_without_output(self):
        path = self.database.with_name("decisions.json")
        complete = dict(target=True, binding=True, behavior=True, evidence="receipt:1")
        ledger = dict(schema=1, commit=HEAD, tree=TREE, register_sha256=self.digest, sites={"t.py-s": complete})
        for change, reason in (
            (dict(commit=OTHER), b"decision identity mismatch"),
            (dict(tree=OTHER), b"decision identity mismatch"),
            (dict(register_sha256="b" * 64), b"decision identity mismatch"),
            (dict(schema=True), b"decision identity mismatch"),
            (dict(sites={"t.sh-s": complete}), b"outside selected ordinary sites"),
            (dict(sites={"helper": complete}), b"outside selected ordinary sites"),
            (dict(sites={"t.py-s": dict(complete, target=1)}), b"invalid site decision"),
            (dict(sites={"t.py-s": dict(complete, evidence=" ")}), b"invalid site decision"),
        ):
            with self.subTest(change=change):
                path.write_bytes(json.dumps({**ledger, **change}).encode())
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                result = self.invoke("t.py", options=("--queue", "1", "--decisions", str(path),
                                                      "--decisions-sha256", digest))
                self.assertEqual((result.returncode, result.stdout), (65, b""))
                self.assertIn(reason, result.stderr)
        path.write_bytes(b'{"sites":{},"sites":{}}')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for options, reason in (
            (("--queue", "0"), b"queue size"),
            (("--queue", "257"), b"queue size"),
            (("--decisions", str(path)), b"decisions require a queue"),
            (("--queue", "1", "--decisions", str(path)), b"supply decisions"),
            (("--queue", "1", "--decisions-sha256", digest), b"supply decisions"),
            (("--queue", "1", "--decisions", str(path), "--decisions-sha256", "0" * 64), b"decision digest"),
            (("--queue", "1", "--decisions", str(path), "--decisions-sha256", digest), b"duplicate key"),
        ):
            with self.subTest(options=options):
                result = self.invoke("t.py", options=options)
                self.assertEqual((result.returncode, result.stdout), (65, b""))
                self.assertIn(reason, result.stderr)

    def test_batch_keeps_sites_separate_and_excludes_retired_rows(self):
        names = ("t.py", "é.rs", "t.sh")
        summary = self.invoke(*names)
        self.assertEqual((summary.returncode, summary.stderr), (0, b""))
        self.assertEqual(json.loads(summary.stdout)["files"],
                         {name: {"indexed_declarations": 1, "additional_declarations": int(name == "é.rs"),
                                 "ordinary_sites": 1, "auxiliary_sites": int(name == "t.py")} for name in names})
        full = self.invoke(*names, details=True)
        self.assertEqual((full.returncode, full.stderr), (0, b""))
        report = json.loads(full.stdout)
        self.assertEqual((report["schema"], report["commit"], report["tree"],
                          report["register_sha256"], report["evidence"]),
                         (1, HEAD, TREE, self.digest, "recorded-syntax"))
        for name in names:
            declaration = report["files"][name]["declarations"][0]
            site = report["files"][name]["sites"][0]
            self.assertEqual((declaration["id"], declaration["parametres"]), (name + "-d", []))
            self.assertEqual((site["id"], site["porteur"], site["cible_textuelle"], site["operandes"],
                              site["usage"], site["flux"]), (name + "-s", name + "-d", "same",
                                                            ["needle"], "return", None))
        self.assertEqual([x["compte"] for x in report["files"]["é.rs"]["declarations"]], [1, 0])
        self.assertEqual([x["auxiliaire"] for x in report["files"]["t.py"]["sites"]], [0, 1])

    def test_queue_rejects_an_id_also_used_outside_the_selected_files(self):
        with contextlib.closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE sites SET id = 't.py-s' WHERE id = 't.sh-s'")
            db.commit()
        self.digest = hashlib.sha256(self.database.read_bytes()).hexdigest()
        ledger = self.database.with_name("decisions.json")
        ledger.write_bytes(json.dumps({
            "schema": 1, "commit": HEAD, "tree": TREE, "register_sha256": self.digest,
            "sites": {"t.py-s": dict(target=True, binding=True, behavior=True, evidence="t.sh:2")},
        }).encode())
        digest = hashlib.sha256(ledger.read_bytes()).hexdigest()
        result = self.invoke("t.py", options=("--queue", "1", "--decisions", str(ledger),
                                              "--decisions-sha256", digest))
        self.assertEqual((result.returncode, result.stdout), (65, b""))
        self.assertIn(b"ambiguous decision ID", result.stderr)

    def test_query_refuses_incompatible_column_names_and_paths(self):
        image = self.database.read_bytes()
        for table in ("declarations", "sites"):
            for column, path, reason in (("Fichier", "t.py", b"incompatible register column names"),
                                         ("fichier", "T.py", b"unexpected register path")):
                with self.subTest(table=table, path=path):
                    self.database.write_bytes(image)
                    with contextlib.closing(sqlite3.connect(self.database)) as db:
                        db.execute(f"ALTER TABLE {table} RENAME TO original")
                        db.execute("ALTER TABLE original RENAME COLUMN fichier TO path")
                        db.execute(f"CREATE VIEW {table} AS SELECT path COLLATE NOCASE AS {column}, * FROM original")
                        db.commit()
                    digest = hashlib.sha256(self.database.read_bytes()).hexdigest()
                    result = self.invoke("t.sh", path, digest=digest)
                    self.assertEqual((result.returncode, result.stdout), (65, b""))
                    self.assertEqual(result.stderr, b"Error: " + reason + b".\n")

    def test_numeric_flags_require_integer_storage(self):
        with contextlib.closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE sites SET auxiliaire = 1.0 WHERE id = 'helper'")
            self.assertEqual(db.execute("SELECT typeof(auxiliaire) FROM sites WHERE id = 'helper'").fetchone(),
                             ("real",))
            db.commit()
        digest = hashlib.sha256(self.database.read_bytes()).hexdigest()
        result = self.invoke("t.py", digest=digest)
        self.assertEqual((result.returncode, result.stdout), (65, b""))
        self.assertIn(b"invalid counting flag", result.stderr)

    def test_rejects_mismatches_and_partial_results(self):
        cases = [
            (("t.py",), {"digest": "a" * 64}, b"register digest mismatch"),
            (("t.py",), {"tree": OTHER}, b"register commit or tree mismatch"),
            (("t.py", "absent.rs"), {}, b"no inventory rows"),
            (("t.py", "t.py"), {}, b"distinct repository paths"),
            (("../t.py",), {}, b"repository-relative paths"),
        ]
        for files, options, reason in cases:
            with self.subTest(reason=reason):
                result = self.invoke(*files, **options)
                self.assertEqual((result.returncode, result.stdout), (65, b""))
                self.assertIn(reason, result.stderr)

    def test_malformed_operands_are_refused_in_summary_and_detail(self):
        for operands, flow, reason in (('[42]', None, b"invalid source operands"),
                                       (42, None, b"invalid structured syntax"),
                                       ('[]', '{"path":{"used":false,"used":true}}', b"duplicate key"),
                                       ('[]', '{"x":NaN}', b"invalid numeric value"),
                                       ('[]', '{"x":1e999}', b"invalid numeric value")):
            with contextlib.closing(sqlite3.connect(self.database)) as db:
                db.execute("UPDATE sites SET operandes = ?, flux = ? WHERE fichier = ?", (operands, flow, "é.rs"))
                db.commit()
            digest = hashlib.sha256(self.database.read_bytes()).hexdigest()
            for details in (False, True):
                with self.subTest(operands=operands, flow=flow, details=details):
                    result = self.invoke("t.py", "é.rs", digest=digest, details=details)
                    self.assertEqual((result.returncode, result.stdout), (65, b""))
                    self.assertIn(reason, result.stderr)

    def test_source_scan_keeps_operands_and_exits_without_executing_code(self):
        source = ("raise RuntimeError('must never execute')\n"
                  "def rôle(f, *args, **kw):\n"
                  "    return f(label='é', *args, **kw)\n"
                  "alias = lambda: rôle(None)\n")
        root = self.database.parent
        path = root / "probe.py"
        path.write_text(source, encoding="utf-8")
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-contracts.py"),
                   "scan-python", "--details", "--"]
        result = subprocess.run([*command, "probe.py"], cwd=root, capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        row = json.loads(result.stdout)["files"]["probe.py"]
        self.assertEqual(row["sha256"], hashlib.sha256(source.encode()).hexdigest())
        self.assertEqual((row["declaration_count"], row["site_count"], row["explicit_exit_count"]), (2, 3, 2))
        function, closure = row["declarations"]
        self.assertEqual((function["name"], function["parameters"], closure["kind"]), ("rôle", "f, *args, **kw", "Lambda"))
        self.assertEqual([(x["owner"], x["kind"]) for x in row["exits"]],
                         [(None, "Raise"), (function["id"], "Return")])
        target = next(x for x in row["sites"] if x["owner"] == function["id"])
        line = source.splitlines()[2].encode()
        self.assertEqual([line[start:end].decode() for _, start, _, end in
                          (arg["span"] for arg in target["operands"])], ["label='é'", "*args", "**kw"])
        self.assertEqual([x["kind"] for x in target["operands"]], ["keyword", "star", "double-star"])
        self.assertEqual(row["sites"][-1]["owner"], closure["id"])

        (root / "broken.py").write_text("def incomplete(", encoding="utf-8")
        (root / "linked.py").symlink_to(path)
        for invalid, reason in (("broken.py", b"cannot read or export"), ("linked.py", b"regular Python source"),
                                ("absent.rs", b"regular Python source")):
            with self.subTest(path=invalid):
                refused = subprocess.run([*command, "probe.py", invalid], cwd=root, capture_output=True, timeout=10)
                self.assertEqual((refused.returncode, refused.stdout), (65, b""))
                self.assertIn(reason, refused.stderr)


def load_review_evidence():
    spec = importlib.util.spec_from_file_location(
        "review_evidence", PROJECT / "scripts/review/review-evidence.py")
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load the evidence verifier")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader


class ReviewEvidenceTests(unittest.TestCase):
    def test_partition_binds_every_site_exactly_once_even_when_counts_match(self):
        partition = self.reader.site_partition
        self.assertEqual(partition(["a", "b", "c"], {"p": ("b", "a")}, ["c"]),
                         {"a": "p", "b": "p", "c": None})
        self.assertEqual(partition(["a"], {}, ["a"]), {"a": None})
        for selected, groups, pending, reason in (
                ([], {}, [], "empty or duplicate selection"),
                (["a", "a"], {}, ["a"], "empty or duplicate selection"),
                (["a"], {"p": ["b"]}, [], "site selection mismatch"),
                (["a"], {}, [], "site selection mismatch"),
                (["a"], {"p": []}, ["a"], "invalid proof group"),
                (["a"], {" ": ["a"]}, [], "invalid proof group"),
                (["a"], {"p": "a"}, [], "invalid site list"),
                (["a"], {"p": ["a"], "q": ["a"]}, [], "repeated site"),
                (["a"], {"p": ["a"]}, ["a"], "repeated site"),
                (["a"], {}, ["a", "a"], "repeated site")):
            with self.subTest(selected=selected, groups=groups, pending=pending):
                with self.assertRaisesRegex(ValueError, f"^{reason}$"):
                    partition(selected, groups, pending)

    def test_progress_separates_priority_history_and_unreconciled_fragments(self):
        source = {"commit": "a" * 40, "tree": "b" * 40}
        selection = dict(source, direct=["a", "b", "c", "d"], embedded=["e"])
        rows = [dict(source, id=site, decision=decision, reference="proof", reference_id=site)
                for site, decision in (("a", "local review"), ("b", "output scope limited"),
                                       ("c", "historical continuity pending"), ("d", "priority"),
                                       ("e", "not reconciled"))]
        progress = self.reader.site_progress
        report = progress(**selection, rows=iter(rows))
        self.assertEqual(report["direct"], dict(total=4, reviewed=1, limited=1, continuity=1,
                                                open=1, priority=1, unreconciled=0, remaining_local=3))
        self.assertEqual(report["embedded"]["unreconciled"], 1)
        self.assertEqual(report["all"]["total"], 5)
        self.assertIsNone(report["all"]["remaining_local"])
        rows[-1]["decision"] = "open"
        summary = progress(**selection, rows=reversed(rows))["all"]
        self.assertEqual((summary["open"], summary["priority"], summary["remaining_local"]), (2, 1, 4))

        for change, reason in (({"id": "b"}, "repeated site"),
                               ({"id": "z"}, "site selection mismatch"),
                               ({"decision": "pass"}, "unknown site decision"),
                               ({"reference_id": ""}, "missing evidence link"),
                               ({"commit": "c" * 40}, "candidate mismatch"),
                               ({"tree": "d" * 40}, "candidate mismatch")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, f"^{reason}$"):
                progress(**selection, rows=[{**rows[0], **change}, *rows[1:]])
        with self.assertRaisesRegex(ValueError, "^empty or duplicate selection$"):
            progress(**{**selection, "embedded": ["a"]}, rows=rows)
        with self.assertRaisesRegex(ValueError, "^site selection mismatch$"):
            progress(**selection, rows=rows[:-1])
        with self.assertRaisesRegex(ValueError, "^invalid selection$"):
            progress(**{**selection, "embedded": "e"}, rows=rows)
        with self.assertRaisesRegex(ValueError, "^invalid candidate$"):
            progress(**{**selection, "commit": "abc"}, rows=rows)

    def test_owner_rows_keep_embedded_top_level_and_homonyms_distinct(self):
        source = {"commit": HEAD, "tree": TREE}
        unit = "host.sh@4:body.py"
        records = {"declarations": [{"id": "f"}, {"id": "empty"}],
                   "sites": [{"span": [1, 0, 1, 3], "owner": None},
                             {"span": [2, 0, 2, 3], "owner": "f"}]}
        direct = ["host.sh@1:0:1:3", "host.sh@2:0:2:3"]
        embedded = [unit + "@1:0:1:3", unit + "@2:0:2:3"]
        rows = [dict(source, id=site, decision=decision, reference="e", reference_id=site)
                for site, decision in zip(direct + embedded, ("priority", "local review",
                                          "not reconciled", "historical continuity pending"), strict=True)]
        inputs = dict(source, direct=direct, embedded=embedded, rows=rows)
        sources = [("direct", "host.sh", records), ("embedded", unit, records)]
        report = self.reader.site_progress(**inputs, sources=iter(sources))
        groups = report.pop("owners")
        self.assertEqual(report, self.reader.site_progress(**inputs))
        self.assertEqual([(g["source"], g["owner"], g["total"], g["remaining_local"]) for g in groups],
                         [("host.sh", None, 1, 1), ("host.sh", "f", 1, 0), ("host.sh", "empty", 0, 0),
                          (unit, None, 1, None), (unit, "f", 1, 1), (unit, "empty", 0, 0)])
        self.assertEqual([groups[i][field] for i, field in enumerate(
            ["priority", "reviewed", "total", "unreconciled", "continuity"])], [1, 1, 0, 1, 1])
        first, second = records["sites"]
        for damaged, reason in (
                (sources[:1], "incomplete owner selection"),
                (sources + sources[:1], "invalid or duplicate progress source"),
                ([sources[0], ("direct", unit, records)], "unexpected or repeated owner site"),
                ([sources[0], ("embedded", unit, dict(records, sites=[first, first]))],
                 "unexpected or repeated owner site"),
                ([sources[0], ("embedded", unit, dict(records, declarations=[{"id": "f"}] * 2))],
                 "invalid or duplicate progress owner"),
                ([sources[0], ("embedded", unit, dict(records, sites=[first, dict(second, owner="other")]))],
                 "unknown progress owner")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, f"^{reason}$"):
                self.reader.site_progress(**inputs, sources=damaged)

    def test_plan_preserves_jobs_ties_and_better_original_schedule(self):
        plan = self.reader.plan_checks
        self.assertEqual(plan({"b": 1, "a": 1, "c": 3}, 2), (["c", "b", "a"], 4, 3))
        # A balanced 6 + 6 split would become 7 + 5 under longest-first.
        self.assertEqual(plan({"a": 3, "b": 2, "c": 2, "d": 3, "e": 2}, 2),
                         (["a", "b", "c", "d", "e"], 6, 6))
        self.assertEqual(plan({"a": 1, "b": 2}, 1), (["a", "b"], 3, 3))
        for workers in (0, 5, True):
            with self.assertRaisesRegex(ValueError, "invalid worker count"):
                plan({"a": 2}, workers)
        with self.assertRaisesRegex(ValueError, "empty plan"):
            plan({}, 2)
        for times in ({"a": 0}, {"a": True}, {"a": -1}, {"": 1}):
            with self.assertRaisesRegex(ValueError, "invalid timing"):
                plan(times, 2)

    def setUp(self):
        self.reader = load_review_evidence()
        self.log = [
            "Runner event: phase=integration task=mock-a event=start monotonic_ms=2",
            "Runner event: phase=integration task=mock-a event=complete monotonic_ms=4 status=0",
            "Mock scenario: once", "Mock integration group passed: a.",
        ]
        self.calls = []

    def validate(self, receipt):
        self.calls.append(receipt)
        if receipt != b"ok":
            raise ValueError("wrong receipt")

    def report(self, lines, controls=(("damaged", "wrong receipt", (b"bad",)),), *, group="a"):
        return self.reader.full_report(
            commit=HEAD, tree=TREE, lines=lines, tasks={"mock-a": "integration"},
            groups={group: ["once"]}, validate=self.validate, actual=(b"ok",), controls=controls)

    def test_one_iteration_keeps_all_four_views(self):
        report = self.report(iter(self.log))
        self.assertEqual(self.calls, [b"ok", b"bad"])
        self.assertEqual(report, {
            "commit": HEAD, "tree": TREE, "mock_runs": 1, "mock_labels": 1,
            "first_to_last_ms": 2, "tasks": 1, "negative": ["damaged"],
            "events": [{"phase": "integration", "task": "mock-a", "start": 2, "end": 4,
                        "status": 0}],
            "groups": [{"group": "a", "label": "once", "commit": HEAD, "index": 0}],
        })

    def test_incomplete_or_substituted_evidence_is_refused(self):
        start, end, label, group = self.log
        for log, reason in [
            (["Runner event: malformed"], "malformed runner event"),
            ([start, end, label + " (skipped: unavailable)", group], "invalid mock label"),
            ([start, label, group], "incomplete runner tasks"),
            ([label, group, start, end], "runner event after mock replay"),
            ([start, label, end, group], "runner event after mock replay"),
            ([start, start, end, label, group], "invalid task start"),
            ([start, end, end, label, group], "invalid task completion"),
            ([start, end[:-1] + "1", label, group], "invalid task completion"),
            ([start, end.replace("=4 ", "=1 "), label, group], "invalid task completion"),
            ([start, end.replace("mock-a", "mock-b"), label, group], "unexpected task or phase"),
            ([start, end, label, label, group], "invalid mock group"),
            ([start, end, "Mock scenario: other", group], "mock selection mismatch"),
            ([start, end, label], "mock selection mismatch"),
        ]:
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, "^" + reason + "$"):
                self.report(log)
        with self.assertRaisesRegex(ValueError, "^mock selection mismatch$"):
            self.report([start, end, label, "Mock integration group passed: b."], group="b")
        self.assertEqual(self.calls, [])

    def test_control_must_change_input_and_reach_the_exact_error(self):
        for controls, reason, expected in [
            ([], "no negative controls", [b"ok"]),
            ([("fake", "wrong receipt", (b"ok",))], "invalid negative control", [b"ok"]),
            ([("first", "wrong receipt", (b"bad",)), ("second", "wrong receipt", (b"bad",))],
             "invalid negative control", [b"ok", b"bad"]),
            ([("other", "unrelated", (b"bad",))], "wrong receipt", [b"ok", b"bad"]),
        ]:
            self.calls.clear()
            with self.subTest(controls=controls):
                with self.assertRaisesRegex(ValueError, "^" + reason + "$"):
                    self.report(self.log, controls)
                self.assertEqual(self.calls, expected)
        with patch.object(self, "validate", return_value=None) as accepted:
            with self.assertRaisesRegex(ValueError, "^negative control accepted$"):
                self.report(self.log)
            self.assertEqual(accepted.call_count, 2)

    def test_declaration_matches_require_unique_lexical_owners(self):
        """A new setUp must not steal the old setUp from a later class."""
        def row(identifier, name, parent=None, kind="FunctionDef"):
            return dict(id=identifier, name=name, parent=parent, kind=kind)

        def scan(items, mark, collector="same"):
            return {"f.py": dict(language="python", source_sha256=mark, records_sha256=mark,
                                 collector_sha256=collector, records={"declarations": items})}

        pair = self.reader.declaration_pairs
        left = [row("a1", "Workspace", kind="ClassDef"),
                row("b1", "Coordination", kind="ClassDef"), row("s1", "setUp", "b1"),
                row("n1", "callback", "s1"), row("l1", "lambda", "s1", "Lambda")]
        right = [row("a2", "Workspace", kind="ClassDef"), row("s2", "setUp", "a2"),
                 row("n2", "callback", "s2"), row("b2", "Coordination", kind="ClassDef"),
                 row("s3", "setUp", "b2"), row("n3", "callback", "s3"),
                 row("l3", "lambda", "s3", "Lambda")]
        old, new = scan(left, "old"), scan(right, "new")
        self.assertEqual(pair(old, new, "f.py"), {
            "pairs": [[0, 0], [1, 3], [2, 4], [3, 5]], "open_before": [4], "open_after": [1, 2, 6],
        })
        duplicate = scan([*right, row("s4", "setUp", "b2")], "more")
        self.assertEqual(pair(old, duplicate, "f.py"), {
            "pairs": [[0, 0], [1, 3]], "open_before": [2, 3, 4], "open_after": [1, 2, 4, 5, 6, 7],
        })
        self.assertEqual(pair(duplicate, old, "f.py"), {
            "pairs": [[0, 0], [3, 1]], "open_before": [1, 2, 4, 5, 6, 7], "open_after": [2, 3, 4],
        })
        self.assertEqual(pair(old, scan(left, "old", "different"), "f.py"), {
            "pairs": [], "open_before": list(range(5)), "open_after": list(range(5)),
        })
        for invalid in ([left[2]], left + [left[0]]):
            with self.assertRaisesRegex(ValueError, "^invalid declaration owner or identity$"):
                pair(old, scan(invalid, "bad"), "f.py")
        new["f.py"]["source_sha256"] = "old"
        with self.assertRaisesRegex(ValueError, "^conflicting scans for identical inputs$"):
            pair(old, new, "f.py")

    def test_anonymous_rust_owners_never_pair_named_descendants(self):
        for kind, name in (("AsyncBlock", "<async>"), ("Closure", "<closure>")):
            with self.subTest(kind=kind):
                items = [
                    dict(id="root", name="run", parent=None, kind="Function"),
                    dict(id="unit", name=name, parent="root", kind=kind),
                    dict(id="inner", name="callback", parent="unit", kind="Function"),
                ]
                record = dict(language="rust", collector_sha256="same", records={"declarations": items})
                before = {"f.rs": dict(record, source_sha256="a", records_sha256="left")}
                after = {"f.rs": dict(record, source_sha256="b", records_sha256="right")}
                self.assertEqual(self.reader.declaration_pairs(before, after, "f.rs"), {
                    "pairs": [[0, 0]], "open_before": [1, 2], "open_after": [1, 2],
                })

    def test_library_never_succeeds_as_an_obsolete_command(self):
        result = subprocess.run(
            [sys.executable, "-IB", self.reader.__file__, "groups"],
            capture_output=True, check=False, timeout=10)
        self.assertEqual((result.returncode, result.stdout), (64, b""))
        self.assertEqual(result.stderr, b"Import this library from the trusted evidence verifier.\n")


class BashSyntaxTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        spec = importlib.util.spec_from_file_location("review_bash", PROJECT / "scripts/review/review-bash.py")
        if spec is None or spec.loader is None:
            self.fail("Cannot load the Bash source collector")
        self.backend = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.backend)

    def cli(self, *files, shfmt=None):
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-contracts.py"), "scan", "--details"]
        if shfmt is not None:
            command.extend(["--shfmt", str(shfmt)])
        return subprocess.run([*command, "--", *files], cwd=self.root, capture_output=True, timeout=15)

    def cached_parser(self):
        # The suite works offline. The CLI authenticates the cached executable
        # on its open descriptor before supplying it to the collector.
        pin = (PROJECT / "scripts/dev-tools/shfmt-pin.env").read_text(encoding="ascii")
        version, = re.findall(r"^SHFMT_VERSION=([0-9]+\.[0-9]+\.[0-9]+)$", pin, re.M)
        root = Path(os.environ.get("SHFMT_TOOL_ROOT") or
                    Path.home() / ".local/lib/yt-dlp-aria2-downloader-gui/dev-tools/shfmt")
        parser = root / f"v{version}" / "shfmt"
        try:
            parser.lstat()
        except FileNotFoundError:
            self.skipTest("Pinned shfmt is absent from the managed cache")
        return parser

    def test_only_read_changed_bash_and_reopen_equal_width_guard_replacement(self):
        """Check exact ordinals on the same line, repeated calls and a changed owner."""
        parser = self.cached_parser()
        first = (b"g() { test -f x || fail 'same'; }\n"
                 b"f() { ping; pong; }\n"
                 b"k() { test -r x || fail 'same'; }\n"
                 b"h() { same; same; }\n"
                 b"old() { run; }\n"
                 b"p() { show old; }\n")
        second = (first.replace(b"-f x", b"-d x").replace(b"f() {", b"# header\nf() {")
                  .replace(b"ping; pong", b"pong; ping")
                  .replace(b"old()", b"new()").replace(b"show old", b"show new"))
        sources = {"before": first, "after": second}
        (self.root / "fixed.sh").write_bytes(b"untouched\n")
        cases = []
        for raw in sources.values():
            (self.root / "changed.sh").write_bytes(raw)
            result = self.cli("changed.sh", "fixed.sh", shfmt=parser)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            cases.append(json.loads(result.stdout)["files"])

        calls = []

        def read(side, name):
            calls.append((side, name))
            return sources[side]

        reader = load_review_evidence()
        result = reader.bash_pairs(*cases, read)
        self.assertEqual(calls, [("before", "changed.sh"), ("after", "changed.sh")])
        self.assertEqual(result, {"changed.sh": {
            "pairs": [[2, 3], [3, 2], [4, 4], [5, 5]],
            "open_before": [0, 1, 6, 7, 8, 9], "open_after": [0, 1, 6, 7, 8, 9],
        }})
        changed = cases[1]["changed.sh"]
        with patch.dict(changed, collector_sha256="0" * 64):
            reopened = reader.bash_pairs(*cases, read)["changed.sh"]
            self.assertEqual(reopened, {
                "pairs": [], "open_before": list(range(10)), "open_after": list(range(10)),
            })
        with patch.dict(cases[1]["fixed.sh"], records_sha256="0" * 64):
            with self.assertRaisesRegex(ValueError, "^conflicting scans for identical inputs$"):
                reader.bash_pairs(*cases, read)
        sources["after"] = first
        with self.assertRaisesRegex(ValueError, "^Bash source mismatch$"):
            reader.bash_pairs(*cases, read)

    def test_compare_matches_only_changed_bash_inputs_and_rejects_stale_bytes(self):
        """A missing unchanged source is immaterial. A stale changed source invalidates the report."""
        parser = self.cached_parser()
        old = self.root / "old"
        old.mkdir()
        (self.root / "fixed.sh").write_bytes(b"untouched\n")
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-index.py"), "changes"]
        for side, condition in (("before", b"x"), ("after", b"y")):
            data = b'f() { test -f ' + condition + b' || fail "absent"; }\ng() { keep; }\n'
            (self.root / "case.sh").write_bytes(data)
            if side == "before":
                (old / "case.sh").write_bytes(data)
            scan = self.cli("case.sh", "fixed.sh", shfmt=parser)
            self.assertEqual((scan.returncode, scan.stderr), (0, b""))
            (self.root / side).write_bytes(scan.stdout)
            command.extend(["--" + side, side, hashlib.sha256(scan.stdout).hexdigest()])
        command.extend(["--expect-changed", "case.sh", "--pair-sources", "old", "."])
        matched = subprocess.run(command, cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual((matched.returncode, matched.stderr), (0, b""))
        self.assertEqual(json.loads(matched.stdout)["lexical"]["bash_sites"], {"case.sh": {
            "pairs": [[2, 2]], "open_before": [0, 1], "open_after": [0, 1]}})
        (old / "case.sh").write_bytes(b"stale PRIVATE_SENTINEL\n")
        refused = subprocess.run(command, cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (65, b"", b"Error: cannot verify Bash source pair.\n"))

    def test_index_keeps_a_quoted_carriage_return_on_its_shell_line(self):
        """shfmt counts newlines, even when a quoted operand contains a raw CR."""
        source = self.root / "quoted.sh"
        source.write_bytes(b"printf 'a\rb'\nsecond_command\n")
        scan = self.cli(source.name, shfmt=self.cached_parser())
        self.assertEqual((scan.returncode, scan.stderr), (0, b""))
        records = json.loads(scan.stdout)["files"][source.name]["records"]
        self.assertEqual([s["callee"] for s in records["sites"]], [[1, 0, 1, 6], [2, 0, 2, 14]])
        report = self.bash_lookup(scan.stdout, "second_command")
        ref, = report["matches"]["second_command"]["possible_target"]
        self.assertEqual(report["references"][str(ref)], [0, "sites", 1, 2])

    def bash_lookup(self, receipt, name, *options, error=None):
        """Exercise both real index operations, including refusal before any output."""
        snapshot = self.root / "scan"
        snapshot.write_bytes(receipt)
        reader = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-index.py")]
        context = ["--commit", HEAD, "--tree", TREE, "--baseline-sha256",
                   hashlib.sha256(receipt).hexdigest()]
        result = subprocess.run([*reader, "index", *context, "--baseline", str(snapshot)],
                                cwd=self.root, capture_output=True, check=False, timeout=15)
        if error is not None:
            self.assertEqual((result.returncode, result.stdout, result.stderr), (65, b"", error))
            return None
        self.assertEqual(result.returncode, 0, result.stderr)
        index = self.root / "index"
        index.write_bytes(result.stdout)
        lookup = subprocess.run([*reader, "lookup", *context, "--index", str(index),
                                 "--sha256", hashlib.sha256(result.stdout).hexdigest(),
                                 *options, "--", name],
                                cwd=self.root, capture_output=True, check=False, timeout=15)
        self.assertEqual(lookup.returncode, 0, lookup.stderr)
        return json.loads(lookup.stdout)

    def test_bash_groups_partition_candidates_without_changing_their_references(self):
        """Same spelling, different failure paths. A definition is not an invocation."""
        source = self.root / "paths.sh"
        source.write_bytes(
            b"if x; then f() { fail a; }; fi\n"
            b"[[ \xc3\xa9 ]] || fail b; (probe && fail c)\n"
            b"fail d | fail e\n"
            b"if fail f; then fail g; else fail h; fi\n"
            b"case x in *) fail i ;; esac\n"
            b"result=$(fail j)\n"
            b"fail k 2>/dev/null &\n"
            b"fail l || recover\n"
            b"fail m; fail m\n"
        )
        (self.root / "other.py").write_bytes(b"fail('m')\n")
        scan = self.cli(source.name, "other.py", shfmt=self.cached_parser())
        self.assertEqual((scan.returncode, scan.stderr), (0, b""))
        sites = json.loads(scan.stdout)["files"][source.name]["records"]["sites"]
        plain = self.bash_lookup(scan.stdout, "fail")
        grouped = self.bash_lookup(scan.stdout, "fail", "--bash-groups")
        self.assertEqual(plain["references"], grouped["references"])
        roles = grouped["matches"]["fail"]
        refs = roles.pop("possible_target")
        self.assertEqual(plain["matches"]["fail"], {"possible_target": refs})
        self.assertEqual(len(refs), 15)
        self.assertEqual(len(set(refs)), len(refs))
        self.assert_bash_partition(sites, grouped["paths"].index(source.name),
                                   grouped["references"], refs, roles)
        guarded, = [s for s in sites if s["command"]["literal"] == "fail"
                    and s["operands"][0]["literal"] == "b"]
        self.assertEqual(guarded["flow"][1], [2, 0, 2, 8])

    def assert_bash_partition(self, sites, file_pos, pointers, refs, roles):
        """Check the indexed Bash subset and its partition against the original ordinals."""
        expected = [[file_pos, "sites", i, s["span"][0]] for i, s in enumerate(sites)
                    if s["command"]["literal"] == "fail"]
        selected = [i for i in refs if pointers[str(i)][0] == file_pos]
        self.assertCountEqual([pointers[str(i)] for i in selected], expected)
        self.assertCountEqual([i for ids in roles.values() for i in ids], selected)
        actual = [(sites[pointers[str(i)][2]]["operands"][0]["literal"], key)
                  for key, ids in roles.items() for i in ids]
        categories = {
            "a": "bash:function:direct", "b": "bash:module:or-test",
            "c": "bash:module:and-call:Subshell", "d": "bash:module:direct:pipe-left",
            "e": "bash:module:direct:pipe-right", "f": "bash:module:direct:condition",
            "g": "bash:module:Then", "h": "bash:module:Else", "i": "bash:module:case",
            "j": "bash:module:direct:CmdSubst", "k": "bash:module:direct:Background:Redirs",
            "l": "bash:module:direct:status-or", "m": "bash:module:direct",
        }
        self.assertCountEqual(actual, [*categories.items(), ("m", "bash:module:direct")])

    def test_bash_flow_keeps_deferred_input_out_of_an_or_guard(self):
        """A heredoc ending on a later line does not subsume the guarded call."""
        source = self.root / "input.sh"
        source.write_bytes(b"cat <<EOF || fail x\nbody\nEOF\n")
        scan = self.cli(source.name, shfmt=self.cached_parser())
        self.assertEqual((scan.returncode, scan.stderr), (0, b""))
        records = json.loads(scan.stdout)["files"][source.name]["records"]
        self.assertEqual(records["sites"][1]["flow"],
                         ["or-call", [1, 10, 1, 12], ["operator-only"]])
        here, = records["boundaries"]
        self.assertEqual((here["kind"], here["body"][0]), ("heredoc", 2))

    def test_bash_flow_follows_each_elif_condition(self):
        """Later branches must point to the nearest probe."""
        source = self.root / "elif.sh"
        source.write_bytes(b"if one; then fail a; elif two; then fail b; "
                           b"elif three; then fail c; else fail d; fi\n")
        scan = self.cli(source.name, shfmt=self.cached_parser())
        self.assertEqual((scan.returncode, scan.stderr), (0, b""))
        sites = json.loads(scan.stdout)["files"][source.name]["records"]["sites"]
        flags = [s["flow"][2] for s in sites if s["command"]["literal"] != "fail"]
        # Reaching the third probe requires both earlier conditions to be false.
        self.assertEqual(flags, [["condition"], ["condition"], ["condition", "nested"]])
        branch = [s["flow"] for s in sites if s["command"]["literal"] == "fail"]
        self.assertEqual([row[0] for row in branch], ["Then", "Then", "Then", "Else"])
        self.assertEqual([row[1][1] for row in branch], [3, 26, 49, 49])
        self.assertEqual([row[2] for row in branch], [[], ["nested"], ["nested"], ["nested"]])

    def test_bash_groups_distinguish_legacy_from_malformed_flow(self):
        """An absent field allows no inference. Invalid fields invalidate the receipt."""
        source = self.root / "legacy.sh"
        source.write_bytes(b"check || fail\n")
        scan = self.cli(source.name, shfmt=self.cached_parser())
        self.assertEqual((scan.returncode, scan.stderr), (0, b""))
        data = json.loads(scan.stdout)
        row = data["files"][source.name]
        site = row["records"]["sites"][1]

        def receipt():
            payload = (source.name, "bash", row["source_sha256"], row["records"])
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
            row["records_sha256"] = hashlib.sha256(encoded).hexdigest()
            return json.dumps(data).encode("ascii")

        del site["flow"]
        result = self.bash_lookup(receipt(), "fail", "--bash-groups")
        roles = result["matches"]["fail"]
        self.assertEqual(roles["bash:module:unknown"], roles["possible_target"])
        site["flow"] = ["or-call", site["span"], []]
        self.bash_lookup(receipt(), "fail", error=b"Error: invalid Bash guard.\n")
        site["flow"] = ["direct", None, ["Subshell", "Subshell"]]
        self.bash_lookup(receipt(), "fail", error=b"Error: invalid Bash flow.\n")

    def test_pinned_cli_preserves_words_scopes_exits_and_boundaries(self):
        parser = self.cached_parser()
        source = (
            "exit 37\n"
            "outer() {\n"
            "  inner() { builtin return 7; }\n"
            "  printf 'é' \"$@\" c* ''\n"
            "  \"$cmd\" \"$(probe arg)\"\n"
            "  local x=\"$(assigned)\"\n"
            "  bash -c 'embedded() { :; }'\n"
            "  python3 --norc -c 'not a Python invocation'\n"
            "  cat <<'END' >dest\n"
            "ignored() { unseen; }\nEND\n"
            "  cat <<EXP\n$(in_here)\nEXP\n"
            "  cat <<<\"$x\"\n"
            "  command -- exit 9\n"
            "}\nouter\n"
        )
        (self.root / "probe.sh").write_bytes(source.encode("utf-8"))
        (self.root / "empty.sh").write_bytes(b"  # empty source\n\n")
        result = self.cli("probe.sh", "empty.sh", shfmt=parser)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        files = json.loads(result.stdout)["files"]
        self.assertEqual(list(files["empty.sh"]["counts"].values()), [0] * 4)
        records = files["probe.sh"]["records"]
        outer, inner = records["declarations"]
        self.assertEqual((outer["name"], outer["parent"], inner["name"], inner["parent"]),
                         ("outer", None, "inner", outer["id"]))
        sites = records["sites"]
        names = [row["command"]["literal"] for row in sites]
        self.assertCountEqual(names, ["exit", "builtin", "printf", None, "probe", "local", "assigned",
                                      "bash", "python3", "cat", "cat", "in_here", "cat", "command", "outer"])
        for row in sites:
            name = row["command"]["literal"]
            expected = None if name in ("exit", "outer") else inner["id"] if name == "builtin" else outer["id"]
            self.assertEqual(row["owner"], expected)
        printf = sites[names.index("printf")]
        self.assertEqual([(arg["kind"], arg["literal"]) for arg in printf["operands"]],
                         [("literal", "é"), ("unresolved", None), ("unresolved", None), ("literal", "")])
        self.assertEqual(printf["operands"][1]["span"], [4, len("  printf 'é' ".encode("utf-8")),
                                                        4, len("  printf 'é' \"$@\"".encode("utf-8"))])
        dynamic = sites[names.index(None)]
        self.assertEqual((dynamic["command"]["source"], dynamic["operands"][0]["source"]), ('"$cmd"', '"$(probe arg)"'))
        self.assertEqual([(r["owner"], r["kind"]) for r in records["exits"]],
                         [(None, "exit"), (inner["id"], "return"), (outer["id"], "exit")])
        boundaries = records["boundaries"]
        self.assertCountEqual([row["kind"] for row in boundaries],
                              ["dispatch", "interpreter", "interpreter", "heredoc", "output-redirection",
                               "heredoc", "here-string", "dispatch"])
        interpreter = next(r for r in boundaries if r["kind"] == "interpreter")
        self.assertEqual(interpreter["inline_source"], sites[names.index("bash")]["operands"][1]["span"])
        python = next(r for r in boundaries if r["kind"] == "interpreter" and r["span"] == sites[names.index("python3")]["span"])
        self.assertNotIn("inline_source", python)
        self.assertTrue(all(r["body"] for r in boundaries if r["kind"] == "heredoc"))

        # This failure follows an accepted file in the sorted selection.
        # Neither the partial index nor the private synthetic token may escape.
        (self.root / "z-broken.sh").write_bytes(b"if 'SYNTHETIC_PRIVATE_INPUT\n")
        refused = self.cli("probe.sh", "z-broken.sh", shfmt=parser)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (65, b"", b"Error: cannot read or export contract inventory.\n"))

    def test_command_path_option_preserves_exits_but_lookup_does_not(self):
        """Only literal dispatch through the path option identifies an exit."""
        source = (b"f() {\n  command -p -- return 7\n  command -pp exit 9\n"
                  b"  command -p -p -- return 3\n  command -v return\n"
                  b"  command -pV exit\n  command -p -- -v exit\n  command \"$mode\" exit\n}\n")
        (self.root / "dispatch.sh").write_bytes(source)
        result = self.cli("dispatch.sh", shfmt=self.cached_parser())
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        records = json.loads(result.stdout)["files"]["dispatch.sh"]["records"]
        owner, = records["declarations"]
        self.assertEqual(len(records["sites"]), 7)
        self.assertEqual([b["kind"] for b in records["boundaries"]], ["dispatch"] * 7)
        self.assertEqual([(e["owner"], e["kind"], e["span"][0]) for e in records["exits"]],
                         [(owner["id"], "return", 2), (owner["id"], "exit", 3),
                          (owner["id"], "return", 4)])

    def test_malformed_digest_cannot_hide_beside_a_valid_pin(self):
        (self.root / "sample.sh").write_bytes(b":\n")
        tools = self.root / "scripts/review"
        tools.mkdir(parents=True)
        for name in ("review-contracts.py", "review-bash.py"):
            shutil.copyfile(PROJECT / "scripts/review" / name, tools / name)
        pin = tools.parent / "dev-tools/shfmt-pin.env"
        pin.parent.mkdir()
        assignment = b"SHFMT_LINUX_AMD64_SHA256"
        valid = assignment + b"=" + b"0" * 64
        command = [sys.executable, "-IB", str(tools / "review-contracts.py"), "scan", "--", "sample.sh"]
        for malformed in (assignment, assignment + b"=", valid + b"="):
            with self.subTest(malformed=malformed):
                pin.write_bytes(malformed + b"\n" + valid)
                result = subprocess.run(command, cwd=self.root, capture_output=True, timeout=15)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (65, b"", b"Error: invalid repository shfmt pin.\n"))

    def test_requires_the_pinned_executable_before_parsing(self):
        (self.root / "sample.sh").write_bytes(b":\n")
        candidate = self.root / "different-tool"
        candidate.write_bytes(b"#!/bin/sh\nexit 17\n")
        candidate.chmod(0o700)
        for parser, expected in ((None, b"missing parser path or trusted build digest"),
                                 (candidate, b"parser executable digest mismatch")):
            with self.subTest(expected=expected):
                result = self.cli("sample.sh", shfmt=parser)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (65, b"", b"Error: " + expected + b".\n"))

    def test_refuses_missing_code_bad_schema_and_invalid_byte_columns(self):
        source = "é".encode("utf-8")
        start = {"Offset": 0, "Line": 1, "Col": 1}
        end = {"Offset": 2, "Line": 1, "Col": 3}
        for tree, expected in (({}, "invalid Bash parser root"), ({"Type": "File"}, "Bash parser returned no statements for source code"),
                               ({"Type": "File", "Stmts": [{}]}, "invalid Bash statement structure"),
                               ({"Type": "File", "Stmts": [{"Cmd": {"Type": "unknown"}}]}, "unsupported Bash command structure"),
                               ({"Type": "File", "Stmts": [{"Cmd": {"Type": []}}]}, "unsupported Bash command structure")):
            with self.subTest(expected=expected), patch.object(self.backend, "parse_image", return_value=tree):
                with self.assertRaises(self.backend.BashScanError) as caught:
                    self.backend.scan_bash(source, 3)
                self.assertEqual(str(caught.exception), expected)
        for endpoint, expected in ((dict(end, Offset=3), "invalid Bash source offset"),
                                   (dict(end, Offset=1), "Bash position splits a UTF-8 character"),
                                   (dict(end, Col=2), "inconsistent Bash source coordinates")):
            word = {"Pos": start, "End": endpoint, "Parts": [{"Type": "Lit", "Pos": start, "End": endpoint}]}
            tree = {"Type": "File", "Stmts": [{"Cmd": {"Type": "CallExpr", "Pos": start, "End": end, "Args": [word]}}]}
            with self.subTest(expected=expected), patch.object(self.backend, "parse_image", return_value=tree):
                with self.assertRaises(self.backend.BashScanError) as caught:
                    self.backend.scan_bash(source, 3)
                self.assertEqual(str(caught.exception), expected)
        with patch.object(self.backend, "parse_image") as parser, patch.object(self.backend, "MAX_SOURCE_BYTES", 3):
            for data, reason in ((b"1234", "Bash source exceeds the size limit"), (b"\x00", "Bash source contains a NUL byte"),
                                 (b"\xff", "Bash source is not UTF-8")):
                with self.subTest(reason=reason):
                    with self.assertRaises(self.backend.BashScanError) as caught:
                        self.backend.scan_bash(data, 3)
                    self.assertEqual(str(caught.exception), reason)
            parser.assert_not_called()

    def test_missing_word_parts_cannot_invent_a_literal_exit(self):
        raw = b'exit"$suffix"\n'
        start, middle, end = ({"Offset": n, "Line": 1, "Col": n + 1} for n in (0, 4, 13))
        parts = [{"Type": "Lit", "Pos": start, "End": middle},
                 {"Type": "DblQuoted", "Pos": middle, "End": end}]
        word = {"Pos": start, "End": end, "Parts": parts}
        command = {"Type": "CallExpr", "Pos": start, "End": end, "Args": [word]}
        tree = {"Type": "File", "Stmts": [{"Cmd": command}]}
        for altered, reason in ((parts, None), (parts[:1], "incomplete Bash word parts"),
                                (parts[1:], "incomplete Bash word parts"),
                                ([parts[0], *parts], "invalid Bash word part order or span")):
            damaged = copy.deepcopy(tree)
            damaged["Stmts"][0]["Cmd"]["Args"][0]["Parts"] = altered
            with self.subTest(reason=reason), patch.object(self.backend, "parse_image", return_value=damaged) as injected:
                if reason:
                    with self.assertRaisesRegex(self.backend.BashScanError, f"^{reason}$"):
                        self.backend.scan_bash(raw, 3)
                else:
                    records = self.backend.scan_bash(raw, 3)
                    self.assertIsNone(records["sites"][0]["command"]["literal"])
                    self.assertEqual(records["exits"], [])
                injected.assert_called_once_with(raw, 3)

    def test_parser_survives_closed_standard_input(self):
        source = self.root / "closed.sh"
        source.write_bytes(b"echo ok\n")
        # Close only the fixture child's stream, before opening the pinned parser.
        close = "import os,sys; os.close(0); os.execv(sys.executable,[sys.executable,'-IB',*sys.argv[1:]])"
        result = subprocess.run([sys.executable, "-IB", "-c", close,
                                 str(PROJECT / "scripts/review/review-contracts.py"), "scan", "--details",
                                 "--shfmt", str(self.cached_parser()), "--", source.name],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15, cwd=self.root)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        site, = json.loads(result.stdout)["files"][source.name]["records"]["sites"]
        self.assertEqual(site["command"]["literal"], "echo")

    def test_pinned_parser_bounds_collect_the_child_and_preserve_the_callers_descriptor(self):
        parser = self.cached_parser()
        pin = (PROJECT / "scripts/dev-tools/shfmt-pin.env").read_text(encoding="ascii")
        digest, = re.findall(r"^SHFMT_LINUX_AMD64_SHA256=([a-f0-9]{64})$", pin, re.M)
        with os.fdopen(os.open(parser, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
            self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), digest)
            children = []
            spawn = subprocess.Popen

            def remember_child(*args, **kwargs):
                proc = spawn(*args, **kwargs)
                children.append(proc)
                return proc

            for setting, reason in (("PARSER_SECONDS", "Bash parser timed out"),
                                    ("MAX_TREE_BYTES", "Bash parser output exceeds the size limit")):
                with self.subTest(setting=setting), patch.object(self.backend, setting, 0), \
                        patch.object(self.backend.subprocess, "Popen", side_effect=remember_child):
                    count = len(children)
                    with self.assertRaises(self.backend.BashScanError) as caught:
                        self.backend.scan_bash(b"true\n", stream.fileno())
                    self.assertEqual(str(caught.exception), reason)
                    self.assertEqual(len(children), count + 1)
                    self.assertIsNotNone(children[-1].returncode)
                    self.assertTrue(children[-1].stdin.closed and children[-1].stdout.closed)
                    os.fstat(stream.fileno())


class IncrementalSyntaxTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)
        self.baseline = self.root / "previous.json"

    def test_scan_selection_preserves_arguments_and_refuses_drift(self):
        """Keep option-like names literal and distinguish two equal-size file sets."""
        inventory = self.root / "inventory"
        paths = ["z.sh", "README.md", "d/é data.rs", ".githooks/pre-push", "--help.py", "a.bash"]
        tail = ["--", "--help.py", ".githooks/pre-push", "a.bash", "d/é data.rs", "z.sh"]
        raw = ("\n".join(paths) + "\n").encode("utf-8")
        inventory.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        options = ["--inventory", str(inventory), "--inventory-sha256"]
        first = json.loads(self.index_command("selection", *options, digest))
        expected = hashlib.sha256(
            br'["--","--help.py",".githooks/pre-push","a.bash","d/\u00e9 data.rs","z.sh"]'
        ).hexdigest()
        self.assertEqual(first, {
            "schema": 1, "evidence": "path-selection-only", "inventory_sha256": digest,
            "argv_tail": tail, "sha256": expected,
        })

        reordered = ("\n".join(reversed(paths)) + "\n").encode("utf-8")
        inventory.write_bytes(reordered)
        self.index_command("selection", *options, digest, error=b"inventory digest mismatch")
        updated = hashlib.sha256(reordered).hexdigest()
        same = self.index_command("selection", *options, updated, "--expect", expected)
        self.assertEqual(json.loads(same), dict(first, inventory_sha256=updated))

        for content, diagnostic in (
            (raw.replace(b"z.sh", b"x.sh"), b"scan selection changed"),
            (raw + b"extra.py\n", b"scan selection changed"),
            (raw.removeprefix(b"z.sh\n"), b"scan selection changed"),
            (raw + b"z.sh\n", b"duplicate inventory path"),
            (raw[:-1], b"incomplete or quoted inventory"),
            (raw + b"\xff.py\n", b"cannot read or export contract inventory"),
            (raw + b"\n", b"repository-relative paths"),
            (b"".join(f"{n}.py\n".encode() for n in range(257)), b"distinct repository paths"),
            (raw + b'"quoted.py"\n', b"incomplete or quoted inventory"),
            (raw + b"bad\tname.py\n", b"incomplete or quoted inventory"),
            (raw + b"../elsewhere.py\n", b"repository-relative paths"),
            (b"README.md\n", b"distinct repository paths"),
        ):
            with self.subTest(diagnostic=diagnostic, inventory=content):
                inventory.write_bytes(content)
                actual = hashlib.sha256(content).hexdigest()
                self.index_command("selection", *options, actual, "--expect", expected,
                                   error=diagnostic)

    def test_selected_paths_reach_the_real_scanner_without_resplitting(self):
        """Limit selected sources, independently of the size of the file list."""
        paths = ["--help.py", "d/é data.py"]
        (self.root / "d").mkdir()
        for name in paths:
            (self.root / name).write_bytes(b"def f(): return 1\n")
        inventory = self.root / "inventory"
        raw = "".join(f"{n}.txt\n" for n in range(256)) + "\n".join(paths) + "\n"
        data = raw.encode("utf-8")
        inventory.write_bytes(data)
        receipt = self.index_command("selection", "--inventory", str(inventory),
                                     "--inventory-sha256", hashlib.sha256(data).hexdigest())
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-contracts.py"),
                   "scan", "--details", *json.loads(receipt)["argv_tail"]]
        result = subprocess.run(command, cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(sorted(json.loads(result.stdout)["files"]), paths)

    def test_tool_inventory_detects_missing_or_changed_commands_without_running_them(self):
        """Check command identity and discovery independently of any installed tools."""
        names = (
            "python3", "ruff", "ty", "pylint", "bandit", "vulture", "radon", "pytest",
            "coverage", "pip-audit", "bash", "shfmt", "shellcheck", "actionlint", "jq",
            "cargo", "rustc", "rustfmt", "cargo-fmt", "cargo-clippy", "clippy-driver", "review-rust",
        )
        directory = self.root / "private-path-canary"
        directory.mkdir()
        for name in names:
            path = directory / name
            path.write_bytes(b"#!/bin/sh\n: > invoked\n")
            path.chmod(0o700)

        def probe(*args, expected=0, search=str(directory)):
            reader = PROJECT / "scripts/review/review-index.py"
            command = [sys.executable, "-IB", str(reader), "tools", *args]
            result = subprocess.run(command, cwd=self.root, env=dict(os.environ, PATH=search),
                                    capture_output=True, timeout=15, check=False)
            self.assertEqual(result.returncode, expected)
            self.assertFalse((self.root / "invoked").exists())
            self.assertNotIn(b"private-path-canary", result.stdout + result.stderr)
            return result

        first = probe()
        self.assertEqual(first.stderr, b"")
        report = json.loads(first.stdout)
        digest = report["sha256"]
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(report, {"schema": 1, "total": len(names), "unavailable": [],
                                  "sha256": digest, "matches": None})
        self.assertEqual(json.loads(probe("--expect", digest).stdout), dict(report, matches=True))

        def expect_drift():
            changed = json.loads(probe("--expect", digest, expected=65).stdout)
            self.assertIs(changed["matches"], False)
            self.assertRegex(changed["sha256"], r"^[0-9a-f]{64}$")
            self.assertNotEqual(changed["sha256"], digest)
            self.assertEqual(changed["unavailable"], [])

        original = directory / "ty"
        original.rename(directory / "copy")
        original.symlink_to("copy")
        expect_drift()
        original.unlink()
        (directory / "copy").rename(original)
        original.write_bytes(b"#!/bin/sh\n: > invoked\n# replacement\n")
        expect_drift()
        (directory / "pylint").unlink()
        (directory / "shfmt").chmod(0o600)
        missing = dict(report, unavailable=["pylint", "shfmt"], sha256=None)
        self.assertEqual(json.loads(probe(expected=65).stdout), missing)
        self.assertEqual(json.loads(probe("--expect", digest, expected=65).stdout),
                         dict(missing, matches=False))
        invalid = probe("--expect", "z" * 64, expected=65)
        self.assertEqual((invalid.stdout, invalid.stderr),
                         (b"", b"Error: invalid tool inventory digest.\n"))
        for search in ("", ".:" + str(directory), str(directory) + ":"):
            refused = probe(expected=65, search=search)
            self.assertEqual((refused.stdout, refused.stderr),
                             (b"", b"Error: audit tools require an absolute search path.\n"))

    def test_complexity_requires_the_optional_isolated_tool(self):
        source = self.root / "radon.py"
        source.write_bytes(b"raise RuntimeError('source was executed')\n")
        # Both errors return 65. Keep the environment and import path restricted
        # even in the control where the isolated interpreter flag is absent.
        for flags, reason in (("-EPSB", b"isolated Python (-I)"), ("-ISB", b"a compatible Radon environment")):
            with self.subTest(flags=flags):
                command = [sys.executable, flags, str(PROJECT / "scripts/review/review-contracts.py"), "scan",
                           "--python-complexity", "--", source.name]
                result = subprocess.run(command, cwd=self.root, capture_output=True, timeout=15)
                self.assertEqual((result.returncode, result.stdout), (65, b""))
                self.assertEqual(result.stderr, b"Error: Python complexity requires " + reason + b".\n")

    def test_complexity_covers_nested_methods_and_invalidates_only_matching_scores(self):
        from types import SimpleNamespace

        spec = importlib.util.spec_from_file_location("review_contracts", PROJECT / "scripts/review/review-contracts.py")
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        source = self.root / "case.py"
        source.write_bytes(b"def outer():\n    class Local:\n        async def run(self): pass\n"
                           b"    return lambda: Local\nraise RuntimeError('never import')\n")
        args = SimpleNamespace(files=[source.name], python_complexity=True, details=True,
                               baseline=None, baseline_sha256=None)
        measured = []

        def score(node):
            measured.append(node.name)
            return {"outer": 2, "run": 5}[node.name]

        with contextlib.chdir(self.root), patch.object(reader, "radon_backend", return_value=(["v1"], score)):
            first = reader.scan_selection(args)
            self.assertEqual(measured, ["outer", "run"])
            self.assertEqual(first["python_complexity"][source.name],
                             {"measured": 2, "peak": "run@3:8", "maximum": 5})
            entries = first["files"][source.name]["records"]["declarations"]
            self.assertEqual([d.get("cyclomatic") for d in entries], [2, None, 5, None])
            self.baseline.write_bytes(json.dumps(first).encode("ascii"))
            args.baseline = self.baseline
            args.baseline_sha256 = hashlib.sha256(self.baseline.read_bytes()).hexdigest()
            measured.clear()
            warm = reader.scan_selection(args)
            self.assertEqual((warm["reused"], warm["files"], measured), (1, first["files"], []))
            with patch.object(reader, "radon_backend", return_value=(["v2"], score)):
                self.assertEqual(reader.scan_selection(args)["reused"], 0)
            self.assertEqual(measured, ["outer", "run"])
            args.python_complexity = False
            plain = reader.scan_selection(args)
            self.assertEqual(plain["reused"], 0)
            self.assertNotIn("python_complexity", plain)
            self.assertFalse(any("cyclomatic" in d for d in plain["files"][source.name]["records"]["declarations"]))
            args.python_complexity = True
            for value in (True, 0, None):
                with self.subTest(score=value):
                    damaged = copy.deepcopy(first)
                    row = damaged["files"][source.name]
                    method = row["records"]["declarations"][2]
                    if value is None:
                        del method["cyclomatic"]
                    else:
                        method["cyclomatic"] = value
                    row["records_sha256"] = reader.syntax_digest(source.name, row)
                    self.baseline.write_bytes(json.dumps(damaged).encode("ascii"))
                    args.baseline_sha256 = hashlib.sha256(self.baseline.read_bytes()).hexdigest()
                    with self.assertRaisesRegex(reader.RegisterError, "Python complexity"):
                        reader.scan_selection(args)

    def scan(self, checkout, *files, baseline=False, details=True, expected_error=None):
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-contracts.py"), "scan"]
        if baseline:
            command.extend(["--baseline", str(self.baseline), "--baseline-sha256",
                            hashlib.sha256(self.baseline.read_bytes()).hexdigest()])
        if details:
            command.append("--details")
        result = subprocess.run([*command, "--", *files], cwd=checkout, capture_output=True, timeout=15)
        if expected_error is not None:
            self.assertEqual((result.returncode, result.stdout), (65, b""))
            self.assertIn(expected_error, result.stderr)
            return None
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        return json.loads(result.stdout)

    def index_command(self, action, *options, error=None):
        """Use the real CLI and require refusal before any bytes reach stdout."""
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-index.py"), action]
        if action in ("index", "lookup"):
            command.extend(["--commit", HEAD, "--tree", TREE, "--baseline-sha256",
                            hashlib.sha256(self.baseline.read_bytes()).hexdigest()])
        if action == "index":
            command.extend(["--baseline", str(self.baseline)])
        result = subprocess.run([*command, *options], cwd=self.root, capture_output=True,
                                check=False, timeout=15)
        if error is not None:
            self.assertEqual((result.returncode, result.stdout), (65, b""))
            self.assertIn(error, result.stderr)
            return None
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        return result.stdout

    def test_index_preserves_homonyms_exit_owners_and_private_note_pointers(self):
        """Retrieve the same occurrences by file, callee and lexical owner without merging names."""
        source = self.root / "a.py"
        source.write_bytes("class A:\r\n    def été(self):\r\n        return (self\r\n"
                           "                .été())\r\nA().été()\r\n".encode("utf-8"))
        (self.root / "b.py").write_bytes("def été(): raise ValueError()\n".encode("utf-8"))
        scan = self.scan(self.root, "b.py", "a.py")
        self.baseline.write_bytes(json.dumps(scan).encode("ascii"))
        note = {"file": "a.py", "line": 2, "commit": HEAD, "tree": TREE,
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "id": "prior-1", "name": "été", "comments": "never export this"}
        data = (json.dumps(note) + "\n").encode("ascii")
        ledger = self.root / "notes"
        ledger.write_bytes(data)
        notes = ("--notes", str(ledger), hashlib.sha256(data).hexdigest())
        image = self.index_command("index", *notes)
        path = self.root / "map"
        path.write_bytes(image)
        args = ("--index", str(path), "--sha256", hashlib.sha256(image).hexdigest())
        output = self.index_command("lookup", *args, *notes, "--",
                                    "été", "prior-1", "a.py", "b.py", "absent", "@unowned")
        self.assertNotIn(b"never export this", output)
        report = json.loads(output)
        self.assertEqual(report["evidence"], "lookup-only")
        self.assertEqual(report["paths"], ["a.py", "b.py"])
        matches, refs = report["matches"], report["references"]
        self.assertEqual(matches["absent"], {})
        self.assertEqual(matches["prior-1"]["note"], matches["été"]["note"])
        self.assertEqual(len(matches["prior-1"]["note"]), 1)
        self.assertEqual(refs[str(matches["prior-1"]["note"][0])], [0, "notes:0", 0, 2])
        self.assertEqual(len(matches["été"]["declaration"]), 2)
        self.assertCountEqual([refs[str(i)][3] for i in matches["été"]["possible_target"]], [3, 5])
        self.assertCountEqual([refs[str(i)][1] for i in matches["été"]["owned"]],
                              ["exits", "exits", "sites", "sites"])
        self.assertEqual(len(matches["@unowned"]["owned"]), 2)
        self.assert_index_inventory(scan, report)
        self.index_command("lookup", *args, "été", error=b"index context mismatch")
        self.index_command("lookup", *args, *notes, "été", "été", error=b"distinct nonempty")
        ledger.write_bytes(data + b"\n")
        self.index_command("lookup", *args, *notes, "été", error=b"note digest mismatch")
        ledger.write_bytes(data)
        path.write_bytes(image[:-1])
        self.index_command("lookup", *args, *notes, "été", error=b"index digest mismatch")
        path.write_bytes(image)
        source.write_bytes(source.read_bytes().replace(b"self", b"else"))
        self.index_command("lookup", *args, *notes, "été", error=b"stale index source")
        self.index_command("index", *notes, error=b"stale index source")

    def assert_index_inventory(self, scan, report):
        """Check both directions including the single note on the first source."""
        matches, refs = report["matches"], report["references"]
        all_refs = []
        for pos, name in enumerate(report["paths"]):
            expected = [[pos, part, index, row["span"][0]]
                        for part in ("declarations", "sites", "exits", "boundaries")
                        for index, row in enumerate(scan["files"][name]["records"][part])]
            if pos == 0:
                expected.append([0, "notes:0", 0, 2])
            self.assertCountEqual([refs[str(i)] for i in matches[name]["file"]], expected)
            all_refs.extend(matches[name]["file"])
        self.assertCountEqual(list(map(int, refs)), all_refs)

    def test_index_rejects_late_invalid_note_without_partial_image(self):
        """One valid row must never hide a bad final ID, location or source."""
        source = self.root / "note.py"
        source.write_bytes(b"def f(): pass\n")
        scan = self.scan(self.root, source.name)
        self.baseline.write_bytes(json.dumps(scan).encode("ascii"))
        ledger = self.root / "notes"
        note = {"id": "first", "file": source.name, "line": 1, "commit": HEAD, "tree": TREE,
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        for fields, error in (
                ({"id": "first"}, b"duplicate note identity"), ({"line": 2}, b"note source line"),
                ({"line": True}, b"note source line"), ({"commit": BASE}, b"note source identity"),
                ({"sha256": "0" * 64}, b"note source identity"), ({"owner": 42}, b"note label")):
            with self.subTest(fields=fields):
                last = {**note, "id": "last", **fields}
                data = (json.dumps(note) + "\n" + json.dumps(last)).encode("ascii")
                ledger.write_bytes(data)
                digest = hashlib.sha256(data).hexdigest()
                self.index_command("index", "--notes", str(ledger), digest, error=error)
        for tail, error in ((b'{"id":"a","id":"b"}', b"duplicate key"),
                            (b'{"value":NaN}', b"invalid numeric value"),
                            (b'{"id":', b"cannot read or export")):
            with self.subTest(tail=tail):
                data = json.dumps(note).encode("ascii") + b"\n" + tail
                ledger.write_bytes(data)
                digest = hashlib.sha256(data).hexdigest()
                self.index_command("index", "--notes", str(ledger), digest, error=error)

    def test_python_lookup_preserves_spelling_and_matches_normalized_identifiers(self):
        """Check name and attribute pointers independently of the emitted label set."""
        path = self.root / "aliases.py"
        path.write_text("def Kelvin(): pass\nKelvin(); obj.Kelvin(); Ⅳ.Kelvin()\n"
                        "Kelvin(); kelvin()\n", encoding="utf-8")
        scan = self.scan(self.root, path.name)
        self.baseline.write_bytes(json.dumps(scan).encode("ascii"))
        image = self.index_command("index")
        index = self.root / "map"
        index.write_bytes(image)
        expected = {"Kelvin": [0, 1, 2, 3], "Kelvin": [0, 1, 2],
                    "obj.Kelvin": [1], "IV.Kelvin": [2], "kelvin": [4]}
        report = json.loads(self.index_command(
            "lookup", "--index", str(index), "--sha256", hashlib.sha256(image).hexdigest(),
            "--", *expected,
        ))
        for label, ordinals in expected.items():
            with self.subTest(label=label):
                refs = report["matches"][label].get("possible_target", [])
                self.assertCountEqual([report["references"][str(i)] for i in refs],
                                      [[0, "sites", n, 2 if n < 3 else 3] for n in ordinals])

    def test_index_keeps_python_dynamic_boundaries_with_the_lexical_caller(self):
        """An indirect invocation and the lookup that supplies it belong to the method."""
        path = self.root / "dispatch.py"
        path.write_bytes("def caller(obj, key): return getattr(obj, key)()\r".encode("utf-8-sig"))
        scan = self.scan(self.root, path.name)
        self.baseline.write_bytes(json.dumps(scan).encode("ascii"))
        image = self.index_command("index")
        index = self.root / "map"
        index.write_bytes(image)
        report = json.loads(self.index_command(
            "lookup", "--index", str(index), "--sha256", hashlib.sha256(image).hexdigest(),
            "--", "caller", "getattr", "@indirect", "@unowned",
        ))
        owned = report["matches"]["caller"]["owned"]
        self.assertCountEqual([report["references"][str(i)][1] for i in owned],
                              ["sites", "sites", "exits", "boundaries"])
        self.assertEqual(len(report["matches"]["getattr"].get("possible_target", [])), 1)
        self.assertEqual(len(report["matches"]["@indirect"]["possible_target"]), 1)
        self.assertEqual(report["matches"]["@unowned"], {})

    def load_reader(self):
        """Load the tracked reader for focused tests without modifying the search path."""
        spec = importlib.util.spec_from_file_location(
            "reader", PROJECT / "scripts/review/review-index.py",
        )
        if spec is None or spec.loader is None:
            self.fail("Cannot load the review reader")
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        return reader

    def test_no_success_on_incomplete_or_missing_output(self):
        reader = self.load_reader()
        inventory = self.root / "inventory"
        inventory.write_bytes(b"probe.py\n")
        args = ["selection", "--inventory", str(inventory), "--inventory-sha256",
                hashlib.sha256(inventory.read_bytes()).hexdigest()]
        with contextlib.redirect_stdout(None), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(reader.main(args), 65)
        self.assertEqual(err.getvalue(), "Error: missing report output.\n")
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(None):
            self.assertEqual(reader.main([*args[:-1], "0" * 64]), 65)
        self.assertEqual(out.getvalue(), "")
        for binary in (False, True):
            for step in ("write", "flush"):
                with self.subTest(binary=binary, step=step), patch.object(sys, "stdout") as stream:
                    stream.isatty.return_value = False
                    sink = stream.buffer if binary else stream
                    sink.write.side_effect = len if step == "flush" else lambda data: len(data) - 1
                    sink.flush.side_effect = OSError(errno.ENOSPC, "synthetic output failure")
                    with patch.object(reader, "build_index", return_value=b"synthetic index") as build, \
                            contextlib.redirect_stderr(io.StringIO()) as err:
                        index = ["index", "--baseline", "unused", "--baseline-sha256", "0" * 64,
                                 "--commit", HEAD, "--tree", TREE]
                        self.assertEqual(reader.main(index if binary else args), 65)
                    self.assertEqual(build.call_count, int(binary))
                    sink.write.assert_called_once()
                    self.assertEqual(sink.flush.call_count, int(step == "flush"))
                    reason = ("cannot read or export contract inventory" if step == "flush" else
                              "incomplete index output" if binary else "incomplete report output")
                    self.assertEqual(err.getvalue(), f"Error: {reason}.\n")

    def test_index_build_refuses_lost_or_aliased_site_lookups(self):
        """A missing duplicate must fail even when both calls occupy the same source line."""
        source = self.root / "a.py"
        source.write_bytes(b"def f(): g(); g()\n")
        scan = self.scan(self.root, source.name)
        data = json.dumps(scan).encode("ascii")
        self.baseline.write_bytes(data)
        reader = self.load_reader()
        digest = hashlib.sha256(data).hexdigest()
        args = Namespace(baseline=self.baseline, baseline_sha256=digest,
                         commit=HEAD, tree=TREE, notes=[])
        lookup = reader.lookup_groups
        with contextlib.chdir(self.root):
            self.assertTrue(reader.build_index(args))
            for label, role, reason in (
                ("a.py", "file", "incomplete file site lookup"),
                ("a.py", "alias", "misdirected file site lookup"),
                ("f", "owned", "inconsistent site label lookup"),
                ("g", "possible_target", "inconsistent site label lookup"),
            ):
                with self.subTest(role=role):
                    self.check_missing_site(reader, args, lookup, (label, role, reason))

    def check_missing_site(self, reader, args, lookup, case):
        """Corrupt one real lookup result and require that exact observation to be rejected."""
        label, role, reason = case
        hits = []

        def damage(*params):
            groups, refs = lookup(*params)
            if label in groups:
                group = groups[label]["file" if role == "alias" else role]
                calls = [key for key in group if refs[key][1] == "sites"]
                self.assertEqual(len(calls), 2)
                if role == "alias":
                    group[group.index(calls[1])] = calls[0]
                else:
                    group.remove(calls[1])
                hits.append(label)
            return groups, refs

        with (patch.object(reader, "lookup_groups", side_effect=damage),
              self.assertRaises(reader.contracts.RegisterError) as caught):
            reader.build_index(args)
        self.assertEqual((hits, str(caught.exception)), ([label], reason))

    def test_lookup_respects_shell_paths_and_rust_generic_calls(self):
        """A shell path has no method suffix. A Rust type argument can hide a callee."""
        reader = self.load_reader()
        for word, literal, expected in ((b"./task.sh", "./task.sh", {"./task.sh"}),
                                        (b'"$tool"', None, {"@indirect"})):
            with self.subTest(word=word):
                site = {"callee": [1, 0, 1, len(word)], "command": {
                    "kind": "literal" if literal else "unresolved", "literal": literal}}
                self.assertEqual(reader.index_labels("bash", [word], site), expected)
        for spelling, expected in (
                ("module::checked::<Row>", "checked"),
                ("confirm_leaf_member::<()>", "confirm_leaf_member"),
                ("Option::<u8>::map::<u16, _>", "map"),
                ("Option::<Vec<u8>>::map::<Vec<u16>, _>", "map"),
                ("Type::<A>::convert::<fn(u8) -> std::option::Option<u8>>", "convert"),
                ("H::<u8>::été::<u8>", "été"),
                ("Vec::<T>::new", "new")):
            with self.subTest(spelling=spelling):
                raw = spelling.encode("utf-8")
                site = {"callee": [1, 0, 1, len(raw)]}
                self.assertEqual(reader.index_labels("rust", [raw], site),
                                 {spelling, expected, "@indirect"})
        for spelling in ("Type::<A>::f::<{ 8 >> 1 }>", "f::<T /* > */>", "f::<m::C::<'<'>>",
                         "Option::<u8>::map::/* explicit parameters */<u16, _>"):
            with self.subTest(spelling=spelling):
                site = {"callee": [1, 0, 1, len(spelling)]}
                self.assertEqual(reader.index_labels("rust", [spelling.encode("ascii")], site),
                                 {spelling, "@indirect"})

    def test_reader_change_reopens_index_without_reparsing_sources(self):
        """A reader-only edit must invalidate pointers while preserving the original scan."""
        source = self.root / "t.py"
        source.write_bytes(b"def f(): return 1\n")
        scan = self.scan(self.root, source.name)
        self.baseline.write_bytes(json.dumps(scan).encode("ascii"))
        image = self.index_command("index")
        index = self.root / "map"
        index.write_bytes(image)
        tools = self.root / "tools"
        tools.mkdir()
        reader = tools / "review-index.py"
        driver = tools / "review-contracts.py"
        for path in (reader, driver):
            shutil.copyfile(PROJECT / "scripts/review" / path.name, path)
        (self.root / driver.name).write_bytes(b"raise RuntimeError('wrong driver')\n")
        command = [sys.executable, "-IB", str(reader), "lookup", "--index", str(index),
                   "--sha256", hashlib.sha256(image).hexdigest(), "--commit", HEAD, "--tree", TREE,
                   "--baseline-sha256", hashlib.sha256(self.baseline.read_bytes()).hexdigest(),
                   "--", "f"]
        before = subprocess.run(
            command, cwd=self.root, capture_output=True, check=False, timeout=15,
        )
        self.assertEqual(before.returncode, 0, before.stderr)
        self.assertEqual(len(json.loads(before.stdout)["matches"]["f"]["declaration"]), 1)
        with reader.open("ab") as stream:
            stream.write(b"\n# Reader revision\n")
        after = subprocess.run(command, cwd=self.root, capture_output=True, check=False, timeout=15)
        self.assertEqual((after.returncode, after.stdout), (65, b""))
        self.assertIn(b"index context mismatch", after.stderr)
        resumed = subprocess.run(
            [sys.executable, "-IB", str(driver), "scan", "--details", "--baseline",
             str(self.baseline), "--baseline-sha256",
             hashlib.sha256(self.baseline.read_bytes()).hexdigest(), "--", source.name],
            cwd=self.root, capture_output=True, check=False, timeout=15,
        )
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        reused = json.loads(resumed.stdout)
        self.assertEqual((reused["parsed"], reused["reused"]), (0, 1))
        self.assertEqual(reused["files"], scan["files"])
        shutil.copyfile(PROJECT / "scripts/review" / reader.name, reader)
        with driver.open("ab") as stream:
            stream.write(b"\n# Collector revision\n")
        after = subprocess.run(command, cwd=self.root, capture_output=True, check=False, timeout=15)
        self.assertEqual((after.returncode, after.stdout), (65, b""))
        self.assertIn(b"index context mismatch", after.stderr)
        driver.write_bytes(b"# No collector interfaces\n")
        after = subprocess.run(command, cwd=self.root, capture_output=True, check=False, timeout=15)
        self.assertEqual((after.returncode, after.stdout), (1, b""))
        self.assertEqual(after.stderr, b"Error: cannot load the reviewed contract driver.\n")

    def dependency_case(self):
        """Bind two homonyms, a caller and an unrecorded unit to separate ordinals."""
        files = {
            "a.py": b"def f(): helper()\ndef sibling(): pass\ndef pending(): pass\n",
            "b.py": b"def f(): invoke()\n",
            "c.py": b"import b\ndef consumer(): b.f()\n",
            "helper.py": b"def helper(): return 1\n",
        }
        for name, content in files.items():
            (self.root / name).write_bytes(content)
        scan = self.scan(self.root, *files)
        self.baseline.write_bytes(json.dumps(scan).encode("ascii"))

        def note(name, ordinal, line, *dependencies):
            item = scan["files"][name]["records"]["declarations"][ordinal]
            self.assertEqual(item["span"][0], line)
            return {"id": name + str(ordinal), "file": name, "line": line,
                    "commit": HEAD, "tree": TREE, "unit": item["id"],
                    "sha256": hashlib.sha256(files[name]).hexdigest(),
                    "dependencies": {k: hashlib.sha256(files[k]).hexdigest() for k in dependencies}}

        notes = [note("a.py", 0, 1, "helper.py"), note("a.py", 1, 2),
                 note("b.py", 0, 1, "a.py"), note("c.py", 0, 2)]
        return scan, notes

    def compare_dependencies(self, current, notes, *, error=None):
        """Supply independently hashed baseline notes to the actual reader."""
        data = b"".join(json.dumps(item).encode("ascii") + b"\n" for item in notes)
        ledger = self.root / "deps.jsonl"
        ledger.write_bytes(data)
        options = ("--dependencies", str(ledger), hashlib.sha256(data).hexdigest(),
                   "--base-commit", HEAD, "--base-tree", TREE)
        return self.compare_receipts(current, options=options, error=error)

    def test_dependency_maps_reopen_changes_removals_and_mixed_edges(self):
        """An injected helper affects only its recorded caller and downstream dependencies."""
        scan, notes = self.dependency_case()
        clean = self.compare_dependencies(scan, notes)["declaration_impact"]
        self.assertEqual(clean["by_file"]["a.py"], {
            "same_recorded_inputs": [[0, 2]], "unmapped": [[2, 3]],
        })
        self.assertEqual(clean["semantic_credit"], "none")
        helper = self.root / "helper.py"
        helper.write_bytes(b"def helper(): return 2\n")
        for keep in (True, False):
            with self.subTest(dependency_present=keep):
                files = [k for k in scan["files"] if keep or k != helper.name]
                new = self.scan(self.root, *files)
                comparison = self.compare_dependencies(new, notes)
                self.assertEqual(set(comparison["changes"]), {"helper.py"})
                self.assertEqual(comparison["changes"]["helper.py"]["reopen"],
                                 ["source_sha256" if keep else "removed"])
                self.assertEqual(comparison["review"]["possible_static_importers"], [])
                report = comparison["declaration_impact"]
                self.assertEqual(report["by_file"], {
                    "a.py": {"reopen": [[0, 1]], "same_recorded_inputs": [[1, 2]],
                             "unmapped": [[2, 3]]},
                    "b.py": {"reopen": [[0, 1]]}, "c.py": {"reopen": [[0, 1]]},
                    "helper.py": {"retire_before": 1, "inspect_after": int(keep)},
                })
                self.assertEqual(report["possible_importers"], ["c.py"])
        (self.root / "c.py").write_bytes(b"import b\ndef renamed(): b.f()\n")
        changed = self.scan(self.root, *scan["files"])
        report = self.compare_dependencies(changed, notes)["declaration_impact"]
        self.assertEqual(report["possible_importers"], [])
        self.assertEqual(report["by_file"]["c.py"], {"retire_before": 1, "inspect_after": 1})

    def test_dependency_notes_reject_stale_or_ambiguous_evidence(self):
        """An invalid final unit must invalidate the entire result."""
        scan, notes = self.dependency_case()
        for fields, reason in (
                ({"unit": "unknown"}, b"dependency unit"),
                ({"owner": ""}, b"invalid note label"),
                ({"line": 2}, b"dependency unit"),
                ({"commit": BASE}, b"note source identity"),
                ({"dependencies": None}, b"dependency source identity"),
                ({"dependencies": {"helper.py": "0" * 64}}, b"dependency source identity"),
                ({"dependencies": {"absent": None}}, b"dependency source identity")):
            with self.subTest(fields=fields):
                self.compare_dependencies(scan, [*notes[1:], {**notes[0], **fields}], error=reason)
        self.compare_dependencies(scan, [*notes, {**notes[0], "id": "copy"}],
                                  error=b"duplicate dependency unit")

    def test_change_ranges_count_duplicates_and_keep_reordering_visible(self):
        """Replacements must not cancel an independent change of order."""
        reader = self.load_reader()
        for before, after, expected in (
                ([], [], {}),
                ([], ["a", "b"], {"before": [], "after": [[0, 2]]}),
                (["a"], [], {"before": [[0, 1]], "after": []}),
                (["a", "a"], ["a"], {"before": [[0, 1]], "after": []}),
                (["a", "b"], ["b", "a"], {"order_changed": True}),
                (["a", "b", "c"], ["b", "d", "a"],
                 {"before": [[2, 3]], "after": [[1, 2]], "order_changed": True}),
                (["a", "b", "c"], ["x", "b", "y"],
                 {"before": [[0, 1], [2, 3]], "after": [[0, 1], [2, 3]]}),
                (["a", "b", "a"], ["a", "b"],
                 {"before": [[0, 1]], "after": [], "order_changed": True}),
                ([{"a": 1, "b": 2}], [{"b": 2, "a": 1}], {}),
                ([{"literal": True}], [{"literal": 1}], {"before": [[0, 1]], "after": [[0, 1]]})):
            with self.subTest(before=before, after=after):
                self.assertEqual(reader.record_delta(before, after), expected)

    def test_lexical_partition_refuses_aliases_or_missing_ordinals_on_either_side(self):
        """Do not credit a matching total that has lost an occurrence."""
        reader = self.load_reader()
        for pair in ([1, 0], [0, 1], [False, 0], [0, 2]):
            with self.subTest(pair=pair), self.assertRaisesRegex(
                    reader.contracts.RegisterError, "^inconsistent lexical partition$"):
                reader.check_partition({"pairs": [pair], "open_before": [1], "open_after": [1]},
                                       ["a", "b"], ["a", "b"])
        with self.assertRaisesRegex(reader.contracts.RegisterError, "^inconsistent lexical partition$"):
            reader.check_partition({"pairs": [], "open_before": [], "open_after": []}, [], ["new"])
        reader.check_partition({"pairs": [[1, 0]], "open_before": [0], "open_after": []},
                               ["a", "b"], ["b"])

    def test_compare_checks_exact_changes_and_preserves_lexical_owners(self):
        """Pair by owner. An equal number of changed files is insufficient."""
        path = self.root / "a.py"
        path.write_bytes(b"class A:\n    def run(self): pass\n")
        other = "tests/nested/b.py"
        (self.root / other).parent.mkdir(parents=True)
        (self.root / other).write_bytes(b"def f(): return run()\n")
        before = self.scan(self.root, path.name, other)
        self.baseline.write_bytes(json.dumps(before).encode())
        path.write_bytes(b"class B:\n    def run(self): pass\n" + path.read_bytes())
        current = self.scan(self.root, path.name, other)
        plain = self.compare_receipts(current)
        self.assertNotIn("lexical", plain)
        (self.root / "review-evidence.py").write_bytes(b"raise RuntimeError('wrong helper')\n")
        options = ("--expect-changed", path.name, "--pair-sources", ".", ".")
        combined = self.compare_receipts(current, options=options)
        pairs = combined.pop("lexical")
        self.assertEqual(combined, plain)
        self.assertEqual(pairs["matcher_sha256"], hashlib.sha256(
            (PROJECT / "scripts/review/review-evidence.py").read_bytes()).hexdigest())
        self.assertEqual(pairs["declarations"], {"a.py": {
            "pairs": [[0, 2], [1, 3]], "open_before": [], "open_after": [0, 1]}})
        self.assertEqual(pairs["bash_sites"], {})
        for side, expected in (("before", 2), ("after", 4)):
            self.assertEqual(pairs["counts"][side], {
                ".": {"files": 1, "declarations": expected, "sites": 0, "exits": 0, "boundaries": 0},
                "tests": {"files": 1, "declarations": 1, "sites": 1, "exits": 1, "boundaries": 0},
            })
        for names in ((other,), ("a.py", "a.py"), ("a.py", other)):
            with self.subTest(names=names):
                self.compare_receipts(current, options=[f"--expect-changed={n}" for n in names],
                                      error=b"changed selection differs")
        link = self.root / "alias"
        link.symlink_to(self.root, target_is_directory=True)
        self.compare_receipts(current, options=("--pair-sources", "alias", "."),
                              error=b"physical comparison directories")

    def test_changes_reopen_even_when_spans_match_and_reject_conflicts(self):
        """An argument can change without altering a single syntax coordinate."""
        source = self.root / "case.py"
        source.write_bytes(b"f(1)\n")
        original = self.scan(self.root, source.name)
        self.baseline.write_bytes(json.dumps(original).encode("utf-8"))
        source.write_bytes(b"f(2)\n")
        updated = self.scan(self.root, source.name)
        report = self.compare_receipts(updated)
        self.assertEqual(report["changes"],
                         {"case.py": {"reopen": ["source_sha256"], "sections": {}}})
        self.assertEqual(report["identical_inputs"], 0)

        old = original["files"][source.name]
        updated = copy.deepcopy(original)
        row = updated["files"][source.name]
        row["collector_sha256"] = "0" * 64
        report = self.compare_receipts(updated)
        self.assertEqual(report["changes"],
                         {"case.py": {"reopen": ["collector_sha256"], "sections": {}}})

        source.write_bytes(b"f(20)\n")
        wider = self.scan(self.root, source.name)
        changed = wider["files"][source.name]
        changed["source_sha256"] = old["source_sha256"]
        payload = (source.name, "python", old["source_sha256"], changed["records"])
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
        changed["records_sha256"] = hashlib.sha256(encoded).hexdigest()
        self.compare_receipts(wider, error=b"conflicting scans for identical inputs")
        # A new collector can change records even when the source bytes are identical.
        changed["collector_sha256"] = row["collector_sha256"]
        self.assertEqual(self.compare_receipts(wider)["changes"], {
            source.name: {"reopen": ["collector_sha256"],
                          "sections": {"sites": {"before": [[0, 1]], "after": [[0, 1]]}}}})
        self.compare_receipts(updated, override="0" * 64, error=b"baseline digest mismatch")
        updated["files"]["z.py"] = {}
        self.compare_receipts(updated, error=b"invalid snapshot language")

    def compare_receipts(self, current, *, options=(), override=None, error=None):
        """Preserve both scan inputs until the disposable checkout is cleaned up."""
        after = self.root / "current.json"
        data = json.dumps(current).encode("utf-8")
        after.write_bytes(data)
        previous = self.baseline.read_bytes()
        before_digest = hashlib.sha256(previous).hexdigest()
        after_digest = hashlib.sha256(data).hexdigest()
        result = self.index_command(
            "changes", "--before", str(self.baseline), before_digest,
            "--after", str(after), override or after_digest,
            *options, error=error,
        )
        if error is not None:
            return None
        report = json.loads(result)
        self.assertEqual(report["before"], before_digest)
        self.assertEqual(report["after"], after_digest)
        self.assertEqual(report["files_before"], len(json.loads(previous)["files"]))
        self.assertEqual(report["files_after"], len(current["files"]))
        return report

    def test_two_source_trees_incremental_matches_full_and_reopens_dependencies(self):
        first = self.root / "first"
        second = self.root / "second"
        first.mkdir()
        (first / "helper.py").write_text("def helper(x=0): return x\n", encoding="utf-8")
        (first / "wrapper.py").write_text("from helper import helper\ndef wrap(): return helper()\n",
                                          encoding="utf-8")
        (first / "entry.py").write_text("from wrapper import wrap\nwrap()\n", encoding="utf-8")
        (first / "old.py").write_text("def retired(): pass\n", encoding="utf-8")
        files = ("entry.py", "helper.py", "wrapper.py", "old.py")
        first_run = self.scan(first, *files)
        self.assertEqual((first_run["parsed"], first_run["reused"]), (4, 0))
        self.baseline.write_text(json.dumps(first_run), encoding="utf-8")
        warm = self.scan(first, *files, baseline=True)
        self.assertEqual((warm["parsed"], warm["reused"], warm["files"]), (0, 4, first_run["files"]))

        shutil.copytree(first, second)
        (second / "helper.py").write_text("def helper(x=42):\n    if x: raise ValueError(x)\n    return x\n",
                                          encoding="utf-8")
        (second / "old.py").rename(second / "renamed.py")
        current = (*files[:3], "renamed.py")
        delta = self.scan(second, *current, baseline=True)
        cold = self.scan(second, *current)
        self.assertEqual(delta["files"], cold["files"])
        self.assertEqual((delta["parsed"], delta["reused"]), (2, 2))
        self.assertEqual(delta["review"], {"changed_or_reparsed": ["helper.py", "renamed.py"],
                                          "removed_from_selection": ["old.py"],
                                          "possible_static_importers": ["entry.py", "wrapper.py"],
                                          "other_dependency_effects": "open", "semantic_credit": "none"})
        self.assertEqual([x["kind"] for x in delta["files"]["helper.py"]["records"]["exits"]],
                         ["Raise", "Return"])
        self.assertEqual(delta["files"]["wrapper.py"]["records"]["sites"][0]["operands"], [])
        # A cold run has no prior review context. Recompute the transitive
        # importers from the two receipts, independently of its review field.
        report = self.compare_receipts(cold)
        self.assertEqual(report["evidence"], "syntax-delta-only")
        self.assertEqual(report["review"], delta["review"])
        self.assertEqual(report["identical_inputs"], 2)
        self.assertEqual(report["changes"]["old.py"]["reopen"], ["removed"])
        self.assertEqual(report["changes"]["renamed.py"]["reopen"], ["added"])
        exits = report["changes"]["helper.py"]["sections"]["exits"]
        self.assertEqual(exits, {"before": [[0, 1]], "after": [[0, 2]]})
        self.assertEqual(self.compare_receipts(warm)["changes"], {})
        reduced = self.scan(first, "entry.py", "wrapper.py", "old.py", baseline=True)
        report = self.compare_receipts(reduced)
        self.assertEqual(report["review"]["removed_from_selection"], ["helper.py"])
        self.assertEqual(report["review"]["possible_static_importers"], ["entry.py", "wrapper.py"])

    def test_reuse_rejects_bad_call_geometry_even_with_consistent_digests(self):
        """A syntactically valid range can belong to a different invocation."""
        (self.root / "sample.py").write_bytes(b"f(x,y)\ng(z)\n")
        scan = self.scan(self.root, "sample.py")
        for field, reason in (
                ("duplicate", b"duplicate syntax call span"),
                ("callee", b"callee outside syntax call"),
                ("order", b"invalid syntax operand order or range"),
                ("extent", b"invalid syntax operand order or range"),
                ("receiver", b"unexpected syntax receiver")):
            with self.subTest(field=field):
                damaged = copy.deepcopy(scan)
                row = damaged["files"]["sample.py"]
                first, second = row["records"]["sites"]
                if field == "duplicate":
                    row["records"]["sites"][1] = copy.deepcopy(first)
                elif field == "callee":
                    first["callee"] = second["callee"]
                elif field == "order":
                    first["operands"].reverse()
                elif field == "extent":
                    first["operands"][1]["span"] = second["operands"][0]["span"]
                else:
                    first["receiver"] = first["callee"]
                payload = ("sample.py", "python", row["source_sha256"], row["records"])
                encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
                row["records_sha256"] = hashlib.sha256(encoded).hexdigest()
                self.baseline.write_bytes(json.dumps(damaged).encode("utf-8"))
                self.scan(self.root, "sample.py", baseline=True, expected_error=reason)

    def test_refuses_summary_old_schema_and_incomplete_snapshots(self):
        (self.root / "empty.py").write_bytes(b"")
        full = self.scan(self.root, "empty.py")
        summary = self.scan(self.root, "empty.py", details=False)
        missing = copy.deepcopy(full)
        del missing["files"]["empty.py"]["records"]["sites"]
        wrong_count = copy.deepcopy(full)
        wrong_count["files"]["empty.py"]["counts"]["sites"] = False
        for value, error in ((summary, b"incompatible or incomplete"), ({"schema": 1}, b"incompatible"),
                             (missing, b"invalid syntax record count"), (wrong_count, b"invalid syntax record count")):
            with self.subTest(error=error, value=value):
                self.baseline.write_text(json.dumps(value), encoding="utf-8")
                self.scan(self.root, "empty.py", baseline=True, expected_error=error)
        old_collector = copy.deepcopy(full)
        old_collector["files"]["empty.py"]["collector_sha256"] = "0" * 64
        self.baseline.write_text(json.dumps(old_collector), encoding="utf-8")
        fresh = self.scan(self.root, "empty.py", baseline=True)
        self.assertEqual((fresh["reused"], fresh["parsed"], fresh["files"]), (0, 1, full["files"]))
        self.baseline.write_bytes(b'{"schema":2,"schema":2}')
        self.scan(self.root, "empty.py", baseline=True, expected_error=b"duplicate key")

    def test_sibling_import_from_directly_launched_script_is_a_candidate(self):
        package = self.root / "pkg"
        package.mkdir()
        (package / "entry.py").write_text("import helper\nhelper.run()\n", encoding="utf-8")
        (package / "helper.py").write_text("def run(): return 1\n", encoding="utf-8")
        paths = ("pkg/entry.py", "pkg/helper.py")
        self.baseline.write_text(json.dumps(self.scan(self.root, *paths)), encoding="utf-8")
        (package / "helper.py").write_text("def run(): return 2\n", encoding="utf-8")
        result = self.scan(self.root, *paths, baseline=True)
        self.assertEqual(result["review"]["possible_static_importers"], ["pkg/entry.py"])
        self.assertEqual((result["parsed"], result["reused"]), (1, 1))

    def test_refuses_missing_site_coordinates_despite_matching_counts(self):
        (self.root / "probe.py").write_text("f()\n", encoding="utf-8")
        snapshot = self.scan(self.root, "probe.py")
        row = snapshot["files"]["probe.py"]
        self.assertEqual(row["counts"]["sites"], 1)
        site = row["records"]["sites"][0]
        for damaged, reason in (({}, b"invalid syntax record span"),
                                ({**site, "operands": [{}]}, b"invalid syntax callee or operand span"),
                                ({**site, "executed": True}, b"unexpected syntax snapshot fields"),
                                ({**site, "callee": [1, 0, 1, 3]}, b"syntax records differ from the producer receipt"),
                                ({**site, "owner": []}, b"unknown syntax call owner")):
            with self.subTest(damage=reason):
                row["records"]["sites"][0] = damaged
                self.baseline.write_text(json.dumps(snapshot), encoding="utf-8")
                self.scan(self.root, "probe.py", baseline=True, expected_error=reason)

    def test_rust_parser_from_another_build_is_refused_before_scanning(self):
        crate = PROJECT / "scripts/dev-tools/review-rust"
        inputs = [(crate / name).read_bytes() for name in ("Cargo.toml", "Cargo.lock", "src/main.rs")]
        frame = b"".join(len(data).to_bytes(8, "big") + data for data in inputs)
        path = self.root / "source.rs"
        path.write_text("fn demo() {}\n", encoding="utf-8")
        parser = self.root / "parser"
        receipt = self.root / "frame"
        worker_code = self.root / "status"
        invoked = self.root / "visited"
        parser.write_text("#!/usr/bin/python3\nimport sys\nfrom pathlib import Path\n"
                          "assert sys.argv[1:] == ['--build-inputs']\n"
                          f"Path({str(invoked)!r}).write_bytes(b'checked')\n"
                          f"sys.stdout.buffer.write(Path({str(receipt)!r}).read_bytes())\n"
                          f"sys.exit(int(Path({str(worker_code)!r}).read_text()))\n", encoding="utf-8")
        parser.chmod(0o700)
        command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-contracts.py"), "scan",
                   "--rust-parser", str(parser), "--rust-parser-sha256",
                   hashlib.sha256(parser.read_bytes()).hexdigest(), "--", path.name]
        for data, status, error in ((frame[:-1], 0, b"incomplete Rust parser build receipt"),
                                    (frame + b"x", 0, b"Rust parser build inputs differ"),
                                    (b"old receipt", 0, b"Rust parser build inputs differ"),
                                    (frame, 23, b"incomplete Rust parser build receipt")):
            with self.subTest(error=error, size=len(data)):
                receipt.write_bytes(data)
                worker_code.write_text(str(status), encoding="ascii")
                invoked.unlink(missing_ok=True)
                result = subprocess.run(command, cwd=self.root, capture_output=True, timeout=15)
                self.assertEqual(invoked.read_bytes(), b"checked")
                self.assertEqual((result.returncode, result.stdout), (65, b""))
                self.assertIn(error, result.stderr)


class RustSyntaxTests(unittest.TestCase):
    def test_receipt_requires_fresh_source_complete_counts_and_worker_success(self):
        spec = importlib.util.spec_from_file_location("review_rust", PROJECT / "scripts/review/review-rust.py")
        if spec is None or spec.loader is None:
            self.fail("Rust syntax collector is unavailable")
        backend = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend)
        source = b"fn f(){}"
        header = "YT-RUST-SYNTAX\t1\t{nonce}\t{dev}\t{ino}\t8\n"
        row = "D\t-\tFunction\t0:8\t3:4\t4:6\n"
        end = "END\t{nonce}\t1\t0\t0\t0\n"
        complete = header + row + end
        cases = (
            ("valid", complete, 0, None),
            ("parameter-over-name", complete.replace("4:6", "3:4"), 0, "invalid Rust parameter order"),
            ("empty", "", 0, "Rust parser failed or produced an invalid report size"),
            ("stale", complete.replace("{nonce}", "old"), 0, "Rust syntax report source or request mismatch"),
            ("wrong-source", complete.replace("{ino}", "0"), 0, "Rust syntax report source or request mismatch"),
            ("old-format", "D\traw\n" + end, 0, "Rust syntax report source or request mismatch"),
            ("truncated", complete[:-1], 0, "incomplete or oversized Rust syntax report"),
            ("missing-trailer", header + row, 0, "incomplete Rust syntax report trailer"),
            ("missing-row", header + end, 0, "Rust syntax report count mismatch"),
            ("missing-fields", header + "D\n" + end, 0, "incomplete Rust syntax record"),
            ("invalid-range", complete.replace("0:8", "0:9"), 0, "invalid Rust source byte boundary"),
            ("wrong-parent", complete.replace("D\t-", "D\t0"), 0, "invalid Rust syntax owner"),
            ("status", complete, 65, "Rust parser failed or produced an invalid report size"),
            ("timeout", "", None, "Rust syntax collection timed out"),
        )
        with open(os.devnull, "rb") as parser:
            fd = parser.fileno()
            for case, template, status, reason in cases:
                with self.subTest(case=case):
                    def publish(argv, *, stdin, stdout, pass_fds, **options):
                        self.assertEqual((argv[0], pass_fds), (f"/proc/self/fd/{fd}", (fd,)))
                        self.assertEqual(stdin.read(), source)
                        info = os.fstat(stdin.fileno())
                        self.assertEqual(info.st_size, len(source))
                        if status is None:
                            raise subprocess.TimeoutExpired(["synthetic-private-diagnostic"], options["timeout"])
                        data = template.format(nonce=argv[1], dev=info.st_dev, ino=info.st_ino)
                        stdout.write(data.encode("ascii"))
                        return subprocess.CompletedProcess(argv, status)

                    with patch.object(backend.subprocess, "run", side_effect=publish) as invoked:
                        if reason is None:
                            result = backend.scan_rust(source, fd)
                            self.assertEqual([entry["name"] for entry in result["declarations"]], ["f"])
                            self.assertEqual(result["declarations"][0]["parameters"], "()")
                        else:
                            with self.assertRaises(ValueError) as caught:
                                backend.scan_rust(source, fd)
                            self.assertEqual(str(caught.exception), reason)
                    invoked.assert_called_once()
                    os.fstat(fd)

    def review_module(self, name):
        """Load the selected tracked reader for direct protocol checks."""
        spec = importlib.util.spec_from_file_location(name, PROJECT / "scripts/review" / (name + ".py"))
        if spec is None or spec.loader is None:
            self.fail("Cannot load the review tool")
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        return reader

    def test_rust_build_timeout_collects_silent_and_still_running_workers(self):
        reader = self.review_module("review-contracts")
        spawn = subprocess.Popen
        children = []

        def remember_child(*args, **kwargs):
            child = spawn(*args, **kwargs)
            children.append(child)
            return child

        # Expire only the reader's clock. Cover select first, then wait after a complete frame and EOF.
        for phase, ticks, publish in (("select", [0, 4.95], ""),
                                      ("wait", [0, 0, 0, 5], "os.write(1, bytes(8))\nos.close(1)\n")):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                parser = Path(directory) / "parser"
                parser.write_text("#!/usr/bin/python3 -IS\nimport os, time\n" + publish + "time.sleep(2)\n",
                                  encoding="ascii")
                parser.chmod(0o700)
                children.clear()
                with (parser.open("rb") as stream, patch.object(reader, "time") as clock,
                      patch.object(reader.subprocess, "Popen", side_effect=remember_child)):
                    clock.monotonic.side_effect = ticks
                    with self.assertRaisesRegex(reader.RegisterError, "^Rust build inspection timed out$"):
                        reader.verify_rust_build(stream.fileno(), [b""])
                    self.assertEqual(clock.monotonic.call_count, len(ticks))
                    child, = children
                    self.assertEqual(child.returncode, -9)
                    self.assertTrue(child.stdout.closed)
                    os.fstat(stream.fileno())

    def test_duplicate_rust_site_does_not_replace_a_call_with_the_same_start(self):
        backend = self.review_module("review-rust")
        source = b"f()()"
        outer = "C\t-\tCall\t0:5\t0:3\t-\t"
        inner = "C\t-\tCall\t0:3\t0:1\t-\t"
        with patch.object(backend, "read_report", return_value=[outer, inner]) as reader:
            sites = backend.scan_rust(source, -1)["sites"]
            self.assertEqual([s["span"] for s in sites], [[1, 0, 1, 5], [1, 0, 1, 3]])
            reader.assert_called_once_with(source, -1)
        with patch.object(backend, "read_report", return_value=[outer, outer]) as reader:
            with self.assertRaisesRegex(ValueError, "^duplicate Rust call span$"):
                backend.scan_rust(source, -1)
            reader.assert_called_once_with(source, -1)

    def test_receiver_must_precede_the_method_in_both_protocols(self):
        """Use x.f() with a real, overlapping or trailing receiver."""
        backend = self.review_module("review-rust")
        reader = self.review_module("review-contracts")
        for start in (0, 2, 3):
            with self.subTest(start=start):
                line = f"C\t-\tMethodCall\t0:5\t2:3\t{start}:{start + 1}\t"
                with patch.object(backend, "read_report", return_value=[line]) as report:
                    if start:
                        with self.assertRaisesRegex(ValueError, "invalid Rust receiver order"):
                            backend.scan_rust(b"x.f()", -1)
                    else:
                        call, = backend.scan_rust(b"x.f()", -1)["sites"]
                        self.assertEqual(call["receiver"], [1, 0, 1, 1])
                    report.assert_called_once_with(b"x.f()", -1)
                site = {"kind": "MethodCall", "span": [1, 0, 1, 5], "callee": [1, 2, 1, 3],
                        "receiver": [1, start, 1, start + 1], "operands": []}
                if start:
                    with self.assertRaisesRegex(
                            reader.RegisterError, "invalid syntax method receiver"):
                        reader.validate_call_ranges("rust", site)
                else:
                    reader.validate_call_ranges("rust", site)

    def test_rust_parameter_coordinates_include_delimiters_and_utf8_columns(self):
        reader = self.review_module("review-contracts")
        entry = dict(kind="Method", span=[1, 0, 3, 5], parameters="(\n    é: T)",
                     parameter_span=[1, 4, 2, 10])
        reader.validate_rust_parameters(entry)
        reader.validate_rust_parameters(dict(entry, kind="Closure", parameters="||", parameter_span=[1, 0, 1, 2]))
        for change in ({"parameter_span": None}, {"parameter_span": [1, 4, 2, 9]},
                       {"parameter_span": [3, 1, 4, 10]}, {"parameters": "f"},
                       {"kind": "Impl"}, {"kind": "Closure"}):
            with self.subTest(change=change), self.assertRaisesRegex(reader.RegisterError, "^invalid Rust parameter span$"):
                reader.validate_rust_parameters(entry | change)

    def test_rust_call_forms_survive_only_with_complete_protocol_fields(self):
        """A missing kind or receiver must not downgrade a cached method to a call."""
        reader = self.review_module("review-contracts")
        site = {"span": [1, 0, 1, 5], "callee": [1, 0, 1, 1], "operands": []}
        for fields in ({"receiver": None}, {"kind": "Unknown", "receiver": None},
                       {"kind": "Call"}, {"kind": "Macro", "receiver": None,
                                          "operands": [{"span": [1, 2, 1, 3]}]}):
            with self.subTest(fields=fields):
                with self.assertRaisesRegex(reader.RegisterError, "invalid Rust syntax call form"):
                    reader.validate_call_ranges("rust", site | fields)
        for kind in ("Call", "Macro"):
            reader.validate_call_ranges("rust", dict(site, kind=kind, receiver=None))

    def test_reviewed_rust_binary_reports_utf8_scopes_operands_and_boundaries(self):
        binary = os.environ.get("REVIEW_RUST_PARSER")
        digest = os.environ.get("REVIEW_RUST_PARSER_SHA256")
        if binary is None and digest is None:
            self.skipTest("REVIEW_RUST_PARSER and REVIEW_RUST_PARSER_SHA256 select the reviewed build")
        if not binary or not digest:
            self.fail("Rust parser path and reviewed digest must be supplied together")
        source = (
            "\ufeff#!/usr/bin/env rust-script\r\n"
            "#[cfg(unix)] mod companion;\r\n"
            "unsafe extern \"C\" { fn foreign(x: i32); pub safe fn safe_api(x: i32); }\r\n"
            "fn été(x: R) { let cb = |n: u32| -> Result<u32, E> { return café(n)?; };\r\n"
            "x.tâche(\r\n   1, 2); log!(hidden()); let _ = async { work().await }; }\r\n"
        ).encode("utf-8")
        with tempfile.TemporaryDirectory() as private:
            (Path(private) / "probe.rs").write_bytes(source)
            (Path(private) / "empty.rs").write_bytes(b"// No declarations.\n")
            # syn retains this incomplete declaration as opaque tokens.
            (Path(private) / "opaque.rs").write_bytes(b"impl A { fn absent(); }")
            command = [sys.executable, "-IB", str(PROJECT / "scripts/review/review-contracts.py"), "scan",
                       "--details", "--rust-parser", binary, "--rust-parser-sha256", digest,
                       "--", "probe.rs", "empty.rs", "opaque.rs"]
            result = subprocess.run(command, cwd=private, capture_output=True, timeout=30)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        files = json.loads(result.stdout)["files"]
        opaque = files["opaque.rs"]["records"]
        scope, = opaque["declarations"]
        self.assertEqual((scope["kind"], scope["name"]), ("Impl", "A"))
        self.assertEqual(opaque["boundaries"], [{"kind": "Verbatim", "span": [1, 9, 1, 21], "owner": scope["id"]}])
        self.assertEqual(files["empty.rs"]["counts"], {"declarations": 0, "sites": 0, "exits": 0, "boundaries": 0})
        self.assertEqual(files["probe.rs"]["source_sha256"], hashlib.sha256(source).hexdigest())
        records = files["probe.rs"]["records"]
        names = {row["name"]: row for row in records["declarations"]}
        self.assertEqual(len(records["declarations"]), len(names), "duplicate declaration name in the Rust fixture")
        self.assertCountEqual(names, ("été", "<closure>", "foreign", "safe_api", "<async>"))
        self.assertEqual(names["safe_api"]["kind"], "ForeignFunction")
        self.assertEqual(names["safe_api"]["parameters"], "(x: i32)")
        self.assertEqual(names["<closure>"]["parent"], names["été"]["id"])
        self.assertEqual(names["<closure>"]["parameters"], "|n: u32|")

        def token(span):
            line, col, end, stop = span
            self.assertEqual(line, end)
            return source.splitlines(keepends=True)[line - 1][col:stop].decode("utf-8")

        calls = {token(s["callee"]): s for s in records["sites"]}
        self.assertEqual(len(records["sites"]), len(calls), "duplicate callee in the Rust fixture")
        self.assertCountEqual(calls, ("café", "tâche", "log", "work"))
        self.assertEqual(calls["café"]["owner"], names["<closure>"]["id"])
        self.assertEqual(calls["work"]["owner"], names["<async>"]["id"])
        self.assertEqual(token(calls["tâche"]["receiver"]), "x")
        self.assertEqual([token(arg["span"]) for arg in calls["tâche"]["operands"]], ["1", "2"])
        self.assertEqual((calls["log"]["kind"], calls["log"]["operands"]), ("Macro", []))
        self.assertCountEqual([(e["owner"], e["kind"]) for e in records["exits"]],
                              [(names["<closure>"]["id"], "Return"), (names["<closure>"]["id"], "Try")])
        self.assertCountEqual([b["kind"] for b in records["boundaries"]],
                              ["ExternalModule", "Attribute", "ExternalImplementation",
                               "ExternalImplementation", "UnexpandedMacro"])


if __name__ == "__main__":
    unittest.main()
