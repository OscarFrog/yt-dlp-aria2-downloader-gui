# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: tests/push-version-integration.py.

Exercise the real pre-push hook against isolated, local bare Git repositories.
No GitHub push, user repository mutation or production credential is needed.
"""

import importlib.util
import errno
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("push_version", PROJECT / "scripts/check-push-version.py")
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)
PREPARE_SPEC = importlib.util.spec_from_file_location(
    "prepare_version", PROJECT / "scripts/release/prepare-source-version.py"
)
PREPARE = importlib.util.module_from_spec(PREPARE_SPEC)
PREPARE_SPEC.loader.exec_module(PREPARE)


def write_version_sources(root, version, published="2.3.11"):
    """Write small source carriers and the exact maintained publication shapes."""
    (root / "src").mkdir(exist_ok=True)
    (root / "src/download-video.sh").write_text(
        f'#!/usr/bin/env bash\nreadonly VERSION="{version}"\n', encoding="utf-8"
    )
    (root / "src/install-fedora.sh").write_text(f"readonly APP_VERSION='{version}'\n")
    (root / "test-static.sh").write_text(
        f"readonly EXPECTED_VERSION='{version}'\n"
        f"readonly EXPECTED_PUBLISHED_VERSION='{published}'\n"
    )
    (root / "CHANGELOG.md").write_text(f"# Changelog\n\n## {version} - Unreleased\n")
    markers = {
        "README.md": f"The current development version is **{version}**.\n",
        "README.fr.md": f"La version de développement actuelle est la **{version}**.\n",
    }
    fedora, arch = CHECK.PUBLISHED.published_platform(published)
    for name, marker in markers.items():
        text = marker + f"gh workflow run release.yml --ref v{version} -f tag=v{version}\n"
        for template, count in CHECK.PUBLISHED.README_REFERENCE_TEMPLATES[Path(name)]:
            text += (template.format(version=published, fedora=fedora, arch=arch) + "\n") * count
        (root / name).write_text(text, encoding="utf-8")
    spec = root / PREPARE.RPM_PATH
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text(f"Name: fixture\n%changelog\n* Sat Sep 12 2026 Fixture - {version}-1\n- Previous.\n")


@unittest.skipUnless(shutil.which("git"), "Git is required for the local push-hook qualification")
class PushVersionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="push-version-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.remote = self.root / "remote é.git"
        self.repo = self.root / "checkout with spaces"
        self.repo.mkdir()
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
            GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
            GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
            GIT_TERMINAL_PROMPT="0",
        )
        self.git("init", "--bare", "--initial-branch=main", str(self.remote))
        self.git("init", "--initial-branch=main")
        self.git("remote", "add", "origin", str(self.remote))
        (self.repo / "scripts/release").mkdir(parents=True)
        (self.repo / ".githooks").mkdir()
        shutil.copy2(PROJECT / "scripts/check-push-version.py", self.repo / "scripts/check-push-version.py")
        shutil.copy2(PROJECT / "scripts/release/update-published-version.py", self.repo / "scripts/release/update-published-version.py")
        shutil.copy2(PROJECT / ".githooks/pre-push", self.repo / ".githooks/pre-push")
        self.commit("2.3.12", "baseline")
        self.git("push", "origin", "main")
        self.git("config", "core.hooksPath", ".githooks")
        self.git("switch", "-c", "feature")

    def git(self, *arguments, expected=0, cwd=None):
        result = subprocess.run(
            ["git", *arguments], cwd=cwd or self.repo, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
        )
        if expected is not None:
            self.assertEqual(result.returncode, expected, result.stderr.decode(errors="replace"))
        return result

    def commit(self, version, marker, published="2.3.11"):
        write_version_sources(self.repo, version, published)
        (self.repo / "change.txt").write_text(marker, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", marker)
        return self.git("rev-parse", "HEAD").stdout.decode().strip()

    def check(self, *arguments, expected=0, data=None):
        result = subprocess.run(
            [sys.executable, "-B", "scripts/check-push-version.py", *arguments],
            cwd=self.repo, env=self.env, input=data,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25,
        )
        self.assertEqual(result.returncode, expected, result.stderr.decode(errors="replace"))
        return result

    def remote_ref(self, ref="refs/heads/feature"):
        return self.git("ls-remote", "--refs", "origin", ref).stdout

    def test_two_new_commits_push_with_the_same_published_version(self):
        self.git("tag", "v2.3.12", "main")
        self.git("push", "origin", "v2.3.12")
        for marker in ("first source change", "second source change"):
            with self.subTest(marker=marker):
                accepted = self.commit("2.3.12", marker, published="2.3.12")
                self.check("check")
                self.git("push", "origin", "feature")
                self.assertIn(accepted.encode(), self.remote_ref())
        self.git("push", "origin", "feature")  # A genuine no-op still works.

    def test_followup_to_the_same_pr_branch_needs_no_new_version(self):
        self.commit("2.3.13", "prepared release candidate")
        self.git("push", "origin", "feature")
        updated = self.commit("2.3.13", "correction on the same PR")
        self.check("check")
        self.git("push", "origin", "feature")
        self.assertIn(updated.encode(), self.remote_ref())
        self.git("push", "origin", "--delete", "feature")
        self.assertEqual(self.remote_ref(), b"")

    def test_live_numeric_tags_inform_release_planning_not_push_admissibility(self):
        self.git("tag", "v2.3.9")
        self.git("push", "origin", "v2.3.9")
        self.commit("2.3.13", "numeric ordering")
        self.check("check")
        # Add a tag directly to the disposable bare fixture: local tags stay stale.
        self.git("tag", "v2.3.20", "main", cwd=self.remote)
        self.check("check")
        self.git("push", "origin", "feature")
        plan = json.loads(self.check("next-version", "--branch", "feature").stdout)
        self.assertEqual(plan["floor_version"], "2.3.20")
        self.assertEqual(plan["next_version"], "2.3.21")

    def test_next_version_binds_live_main_target_and_tags_to_one_catalog(self):
        initial = json.loads(self.check("next-version", "--branch", "feature").stdout)
        self.assertEqual(initial["target_sha"], "0" * 40)
        self.assertEqual(initial["next_version"], "2.3.12")
        self.commit("2.3.15", "existing target")
        target = self.git("rev-parse", "HEAD").stdout.strip().decode()
        self.git("push", "origin", "feature")
        self.git("tag", "v2.3.20", "main", cwd=self.remote)
        self.git("tag", "v2.3.9", "main", cwd=self.remote)
        metadata = json.loads(self.check("next-version", "--branch", "feature").stdout)
        catalog = self.git("ls-remote", "--refs", "origin", "refs/heads/main",
                           "refs/heads/feature", "refs/tags/v*").stdout
        self.assertEqual(metadata["schema_version"], 1)
        self.assertEqual(metadata["target_sha"], target)
        self.assertEqual(metadata["floor_version"], "2.3.20")
        self.assertEqual(metadata["next_version"], "2.3.21")
        self.assertEqual(metadata["refs_sha256"], hashlib.sha256(
            b"".join(sorted(catalog.splitlines(keepends=True)))
        ).hexdigest())
        self.assertEqual(metadata["main_sha"], self.git("rev-parse", "main").stdout.strip().decode())

    def test_automation_context_preserves_version_and_binds_live_identities(self):
        self.commit("9.9.9", "unrelated high version on target")
        target = self.git("rev-parse", "HEAD").stdout.strip().decode()
        self.git("push", "origin", "feature")
        self.git("tag", "v2.3.11", "main", cwd=self.remote)
        context = json.loads(self.check("source-context", "--branch", "feature").stdout)
        self.assertEqual(context["current_version"], "2.3.12")
        self.assertEqual(context["target_sha"], target)
        self.assertNotIn("floor_version", context)
        self.assertNotIn("next_version", context)
        plan = json.loads(self.check("next-version", "--branch", "feature").stdout)
        self.assertEqual(plan["floor_version"], "2.3.11")
        self.assertEqual(plan["next_version"], "2.3.12")
        self.assertEqual(plan["refs_sha256"], context["refs_sha256"])

    def test_pre_migration_main_is_readable_but_not_a_current_push_candidate(self):
        other = self.root / "historical checkout"
        self.git("clone", str(self.remote), str(other))
        write_version_sources(other, "2.3.13")
        for name in ("download-video.sh", "install-fedora.sh"):
            (other / "src" / name).rename(other / name)
        self.git("add", ".", cwd=other)
        self.git("commit", "--no-gpg-sign", "-m", "root layout", cwd=other)
        self.git("push", "origin", "main", cwd=other)
        self.git("fetch", "origin")
        context = json.loads(self.check("source-context", "--branch", "feature").stdout)
        self.assertEqual(context["current_version"], "2.3.13")
        result = self.git("push", "origin", "origin/main:refs/heads/feature", expected=1)
        self.assertIn(b"Committed src/download-video.sh must be a regular file", result.stderr)
        self.assertEqual(self.remote_ref(), b"")

    def test_mixed_main_layout_is_ambiguous_even_with_a_valid_engine(self):
        other = self.root / "mixed checkout"
        self.git("clone", str(self.remote), str(other))
        (other / "download-video.sh").write_text('readonly VERSION="2.3.11"\n')
        engine = other / CHECK.ENGINE_PATH
        for case in ("two regular engines", "symbolic engine"):
            with self.subTest(case=case):
                if case == "symbolic engine":
                    engine.unlink()
                    engine.symlink_to("../download-video.sh")
                self.git("add", ".", cwd=other)
                self.git("commit", "--no-gpg-sign", "-m", case, cwd=other)
                self.git("push", "origin", "main", cwd=other)
                self.git("fetch", "origin")
                result = self.check("source-context", "--branch", "feature", expected=65)
                self.assertIn(b"Ambiguous engine layout", result.stderr)

    def test_ordinary_push_needs_no_remote_version_objects_but_context_does(self):
        other = self.root / "other checkout"
        self.git("clone", str(self.remote), str(other))
        (other / "src/download-video.sh").write_text('readonly VERSION="2.3.13"\n')
        self.git("add", ".", cwd=other)
        self.git("commit", "--no-gpg-sign", "-m", "remote advance", cwd=other)
        self.git("push", "origin", "main", cwd=other)
        self.commit("2.3.12", "same version, new source")
        self.check("check")
        self.git("push", "origin", "feature")
        self.check("source-context", "--branch", "feature", expected=65)
        self.git("fetch", "origin")
        self.check("source-context", "--branch", "feature")

    def test_batch_rejection_prevents_even_valid_branch_publication(self):
        self.commit("2.3.13", "valid branch")
        self.git("switch", "-c", "invalid", "main")
        self.commit("2.3.12", "invalid branch")
        (self.repo / "src/install-fedora.sh").write_text("readonly APP_VERSION='2.3.11'\n")
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", "incoherent source")
        self.git("push", "origin", "feature", "invalid", expected=1)
        self.assertEqual(self.remote_ref(), b"")
        self.assertEqual(self.remote_ref("refs/heads/invalid"), b"")

    def test_engine_only_bump_is_rejected_before_remote_lookup_or_push(self):
        self.commit("2.3.12", "coherent baseline")
        (self.repo / "src/download-video.sh").write_text('readonly VERSION="2.3.13"\n')
        result = self.check("check", "--remote", "not-configured", expected=65)
        self.assertIn(b"test-static.sh development version", result.stderr)
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", "engine-only bump")
        result = self.git("push", "origin", "feature", expected=1)
        self.assertIn(b"test-static.sh development version", result.stderr)
        self.assertEqual(self.remote_ref(), b"")

    def test_committed_incoherence_cannot_be_hidden_by_worktree_repairs(self):
        self.commit("2.3.13", "candidate")
        (self.repo / "src/install-fedora.sh").write_text("readonly APP_VERSION='2.3.12'\n")
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", "stale bootstrap")
        write_version_sources(self.repo, "2.3.13")
        self.check("check")
        result = self.git("push", "origin", "feature", expected=1)
        self.assertIn(b"install-fedora.sh APP_VERSION", result.stderr)
        self.assertEqual(self.remote_ref(), b"")

    def test_committed_symlink_carrier_is_rejected(self):
        self.commit("2.3.13", "candidate")
        bootstrap = self.repo / "src/install-fedora.sh"
        bootstrap.unlink()
        bootstrap.symlink_to("readonly APP_VERSION='2.3.13'\n")
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", "symbolic bootstrap")
        result = self.git("push", "origin", "feature", expected=1)
        self.assertIn(b"Committed src/install-fedora.sh must be a regular file", result.stderr)
        self.assertEqual(self.remote_ref(), b"")

    def test_local_replace_refs_cannot_disguise_the_pushed_commit(self):
        self.commit("2.3.12", "source before corruption")
        (self.repo / "src/install-fedora.sh").write_text("readonly APP_VERSION='2.3.11'\n")
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", "incoherent source")
        invalid = self.git("rev-parse", "HEAD").stdout.strip().decode()
        replacement = self.commit("2.3.12", "coherent replacement")
        self.git("replace", invalid, replacement)
        result = self.git("push", "origin", f"{invalid}:refs/heads/feature", expected=1)
        self.assertIn(b"install-fedora.sh APP_VERSION", result.stderr)
        self.assertEqual(self.remote_ref(), b"")

    def test_version_source_is_data_and_cannot_run_commands(self):
        self.commit("$(touch SHOULD_NOT_EXIST)", "invalid version")
        self.git("push", "origin", "feature", expected=1)
        self.assertFalse((self.repo / "SHOULD_NOT_EXIST").exists())
        self.commit("2.3.13", "valid literal")
        with (self.repo / "src/download-video.sh").open("a") as output:
            output.write('readonly VERSION="9.9.9"\n')
        self.check("check", expected=65)

    def test_split_push_urls_and_remote_errors_do_not_leak_urls(self):
        self.commit("2.3.13", "candidate")
        sentinel = str(self.root / "DO_NOT_LEAK_REMOTE_SECRET")
        self.git("config", "remote.origin.pushurl", sentinel)
        result = self.check("check", expected=65)
        self.assertNotIn(b"DO_NOT_LEAK", result.stderr)
        self.git("config", "--unset", "remote.origin.pushurl")
        self.git("remote", "set-url", "origin", sentinel)
        result = self.check("check", expected=65)
        self.assertNotIn(b"DO_NOT_LEAK", result.stderr)

    def test_malformed_hook_input_and_tag_only_operations(self):
        self.check("hook", "origin", expected=65, data=b"malformed metadata\n")
        zero = b"0" * 40
        oid = self.git("rev-parse", "HEAD").stdout.strip()
        # No remote query is needed for deletions, tag-only or no-op operations.
        self.check("hook", "missing", data=b"(delete) " + zero + b" refs/heads/old " + oid + b"\n")
        self.check("hook", "missing", data=b"refs/tags/v2.3.12 " + oid + b" refs/tags/v2.3.12 " + zero + b"\n")
        self.check("hook", "missing", data=b"")

    def test_remote_ref_change_during_check_is_rejected(self):
        oid = self.git("rev-parse", "HEAD").stdout.strip().decode()
        previous = os.getcwd()
        try:
            os.chdir(self.repo)
            advertised = {"refs/heads/main": oid, "refs/heads/feature": "a" * 40}
            with patch.object(CHECK, "remote_catalog", autospec=True, return_value=(advertised, (2, 3, 12))) as catalog:
                with self.assertRaisesRegex(CHECK.CheckError, "changed during"):
                    CHECK.check_hook("origin", f"refs/heads/feature {oid} refs/heads/feature {'0' * 40}\n".encode())
                catalog.assert_called_once_with("origin", {"refs/heads/feature"})
        finally:
            os.chdir(previous)


@unittest.skipUnless(shutil.which("git"), "Git is required for push attestation fixtures")
class PushAttestationTests(unittest.TestCase):
    branch = "fix/function-contracts"
    repository = "OscarFrog/yt-dlp-aria2-downloader-gui"
    canonical = f"https://github.com/{repository}.git"
    sentinel = "private-fixture-marker"
    other = f"https://{sentinel}.invalid/repository.git"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="attest-push-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "checkout with spaces"
        self.repo.mkdir()
        home = self.root / "home"
        home.mkdir(mode=0o700)
        self.env = {
            "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
            "TMPDIR": str(self.root), "PATH": os.defpath, "LC_ALL": "C",
        }
        self.git("init", "--initial-branch=" + self.branch)
        self.git("config", "--local", "user.name", "Fixture")
        self.git("config", "--local", "user.email", "fixture@example.invalid")
        self.git("config", "--local", "core.hooksPath", ".githooks")
        self.git("remote", "add", "origin", self.canonical)
        self.hook = self.repo / ".githooks/pre-push"
        self.helper = self.repo / "scripts/git-inspect.sh"
        files = (".githooks/pre-push", "scripts/git-inspect.sh", "scripts/check-push-version.py",
                 "scripts/release/update-published-version.py")
        for name in files:
            destination = self.repo / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(PROJECT / name, destination)
        self.git("add", "--", *files)
        self.git("commit", "--no-gpg-sign", "-m", "Fixture")

    def git(self, *args):
        try:
            result = subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, timeout=15)
        except subprocess.TimeoutExpired as error:
            raise subprocess.TimeoutExpired("fixture Git command", error.timeout) from None
        self.assertEqual(result.returncode, 0, "Fixture Git command failed")
        return result.stdout

    def attest(self, *extra, action="attest-push", cwd=None, environment=None):
        try:
            return subprocess.run(
                [str(self.helper), action, *extra], cwd=cwd or self.repo,
                env=self.env if environment is None else environment, capture_output=True, timeout=15,
            )
        except subprocess.TimeoutExpired as error:
            raise subprocess.TimeoutExpired("fixture push attestation", error.timeout) from None

    def assert_receipt(self, *, action="attest-push", branch=None):
        result = self.attest(action=action)
        self.assertEqual(result.returncode, 0, "Push attestation did not produce a receipt")
        self.assertTrue(result.stderr == b"", "Successful push attestation wrote to stderr")
        receipt = json.loads(result.stdout)
        self.assertIs(type(receipt["schema_version"]), int)
        expected = {
            "schema_version": 1, "checkout": str(self.repo), "branch": self.branch if branch is None else branch,
            "repository": self.repository,
            "remote": "origin", "transport": "https",
            "commit": self.git("rev-parse", "HEAD").decode().strip(),
            "tree": self.git("rev-parse", "HEAD^{tree}").decode().strip(),
            "hook_sha256": hashlib.sha256((PROJECT / ".githooks/pre-push").read_bytes()).hexdigest(),
        }
        self.assertTrue(receipt == expected, "Unexpected push attestation receipt values")

    def assert_refusal(self, *extra, action="attest-push", cwd=None, environment=None, reason=b"Error:", status=65):
        result = self.attest(*extra, action=action, cwd=cwd, environment=environment)
        self.assertEqual(result.returncode, status)
        self.assertTrue(result.stdout == b"", "Refused push attestation wrote to stdout")
        self.assertTrue(result.stderr.startswith(reason), "Unexpected push attestation refusal category")
        self.assertTrue(self.sentinel.encode() not in result.stderr, "Private marker in push attestation refusal")

    def test_receipt_binds_current_checkout_branch_commit_tree_and_hook(self):
        self.assert_receipt()

    def test_checkout_branch_and_argument_boundary(self):
        self.assert_receipt()
        self.assert_refusal(self.sentinel, reason=b"Usage:", status=2)
        self.assert_refusal(cwd=self.repo / "scripts")
        self.git("switch", "-c", self.sentinel)
        self.assert_refusal()
        self.git("switch", "--detach")
        self.assert_refusal()

    def test_missing_metadata_cannot_issue_a_receipt(self):
        self.assert_receipt()
        (self.repo / ".git").rename(self.root / "fixture-metadata")
        self.assert_refusal()

    def test_audit_action_requires_its_own_branch_destination_and_hook(self):
        self.assert_audit_route("attest-test-audit", "audit/tests-apres-fusion",
                                "attest-production-audit", "audit/fonctions-production")

    def test_production_action_requires_its_own_branch_destination_and_hook(self):
        self.assert_audit_route("attest-production-audit", "audit/fonctions-production",
                                "attest-test-audit", "audit/tests-apres-fusion")

    def test_contract_action_requires_its_own_branch_destination_and_hook(self):
        self.assert_audit_route("attest-production-contracts", "audit/contrats-production",
                                "attest-production-audit", "audit/fonctions-production")

    def assert_audit_route(self, action, branch, sibling_action, sibling_branch):
        mismatch = b"Error: Candidate checkout or branch does not match the assigned push.\n"
        for other in (self.branch, "fix/test-oracle-verdicts", "main", sibling_branch):
            with self.subTest(branch=other):
                if other != self.branch:
                    self.git("switch", "-c", other)
                self.assert_refusal(action=action, reason=mismatch)
        self.git("switch", "-c", branch)
        self.assert_receipt(action=action, branch=branch)
        for other_action in ("attest-push", "attest-test-oracles", sibling_action):
            self.assert_refusal(action=other_action, reason=mismatch)
        self.assert_refusal(self.sentinel, action=action, reason=b"Usage:", status=2)
        self.git("remote", "set-url", "origin", self.other)
        self.assert_refusal(action=action, reason=b"Error: A unique canonical GitHub HTTPS destination is required.\n")
        self.git("remote", "set-url", "origin", self.canonical)
        self.hook.chmod(0o600)
        self.assert_refusal(action=action, reason=b"Error: The unique executable tracked pre-push hook must be active.\n")

    def test_oracle_action_requires_its_fixed_branch(self):
        action = "attest-test-oracles"
        branch = "fix/test-oracle-verdicts"
        mismatch = b"Error: Candidate checkout or branch does not match the assigned push.\n"
        self.assert_refusal(action=action, reason=mismatch)
        self.git("switch", "-c", branch)
        self.assert_receipt(action=action, branch=branch)
        self.assert_refusal(reason=mismatch)
        self.assert_refusal(self.sentinel, action=action, reason=b"Usage:", status=2)
        self.assert_refusal(action=action, cwd=self.repo / "scripts",
                            reason=b"Error: push attestation requires the candidate checkout root.\n")
        for other in ("main", self.sentinel):
            with self.subTest(branch=other):
                self.git("switch", "-c", other)
                self.assert_refusal(action=action, reason=mismatch)
        self.git("switch", "--detach")
        self.assert_refusal(action=action, reason=b"Error: Git could not read version-check metadata.")

    def test_oracle_action_checks_the_destination_and_tracked_hook(self):
        action = "attest-test-oracles"
        branch = "fix/test-oracle-verdicts"
        self.git("switch", "-c", branch)
        self.assert_receipt(action=action, branch=branch)
        self.git("remote", "set-url", "origin", self.other)
        self.assert_refusal(action=action, reason=b"Error: A unique canonical GitHub HTTPS destination is required.\n")
        self.git("remote", "set-url", "origin", self.canonical)
        self.hook.write_bytes(self.hook.read_bytes() + b"\n# changed in fixture\n")
        self.assert_refusal(action=action, reason=b"Error: The installed hook does not match its tracked contents.\n")

    def test_fetch_and_push_must_identify_one_canonical_destination(self):
        self.assert_receipt()
        destinations = (
            ("owner", f"https://github.com/{self.sentinel}/yt-dlp-aria2-downloader-gui.git"),
            ("repository", f"https://github.com/OscarFrog/{self.sentinel}.git"),
            ("host", f"https://{self.sentinel}.invalid/{self.repository}.git"),
            ("userinfo", f"https://{self.sentinel}@github.com/{self.repository}.git"),
        )
        for category, url in destinations:
            with self.subTest(category=category):
                self.git("remote", "set-url", "origin", url)
                self.assert_refusal(reason=b"Error: A unique canonical GitHub HTTPS destination is required.")
        self.git("remote", "set-url", "origin", self.canonical)
        self.git("config", "--add", "remote.origin.url", self.canonical)
        self.assert_refusal()
        self.git("config", "--replace-all", "remote.origin.url", self.canonical)
        self.git("config", "remote.origin.pushurl", self.other)
        self.assert_refusal()
        self.git("config", "remote.origin.pushurl", self.canonical)
        self.git("config", "--add", "remote.origin.pushurl", self.other)
        self.assert_refusal()
        self.git("config", "--unset-all", "remote.origin.pushurl")
        self.assert_receipt()
        self.git("remote", "rename", "origin", self.sentinel)
        self.assert_refusal()

    def test_effective_destination_includes_private_global_and_local_config(self):
        self.assert_receipt()
        for scope in ("--global", "--local"):
            for rule in ("insteadOf", "pushInsteadOf"):
                with self.subTest(scope=scope, rule=rule):
                    key = f"url.{self.other}.{rule}"
                    self.git("config", scope, key, self.canonical)
                    # get-url expands the rule locally and opens no transport.
                    options = ("--push",) if rule == "pushInsteadOf" else ()
                    effective = self.git("remote", "get-url", *options, "origin").decode().strip()
                    self.assertTrue(effective == self.other, "Unexpected effective Git destination")
                    self.assert_refusal()
                    self.git("config", scope, "--unset", key)
        self.assert_receipt()

    def test_injected_config_is_not_silently_discarded(self):
        self.assert_receipt()
        environment = dict(self.env, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="remote.origin.pushurl",
                           GIT_CONFIG_VALUE_0=self.other)
        self.assert_refusal(environment=environment)

    def test_hook_file_identity_presence_kind_and_permissions(self):
        self.assert_receipt()
        original = self.root / "original hook"
        shutil.copy2(self.hook, original)
        self.hook.write_bytes(original.read_bytes() + b"\n# changed in fixture\n")
        self.assert_refusal()
        self.hook.unlink()
        self.assert_refusal()
        self.hook.symlink_to(original)
        self.assert_refusal()
        self.hook.unlink()
        shutil.copy2(original, self.hook)
        directory = self.hook.parent
        saved = self.root / "original hook directory"
        directory.rename(saved)
        directory.symlink_to(saved, target_is_directory=True)
        self.assert_refusal()
        directory.unlink()
        saved.rename(directory)
        self.hook.chmod(0o644)
        self.assert_refusal()
        self.hook.chmod(0o755)
        self.assert_receipt()
        # Keep the working copy executable while committing a non-executable blob entry.
        self.git("update-index", "--chmod=-x", "--", ".githooks/pre-push")
        self.git("commit", "--no-gpg-sign", "-m", "Fixture tree mode")
        self.assertTrue(self.git("ls-tree", "HEAD", "--", ".githooks/pre-push").startswith(b"100644 "))
        self.assertTrue(os.access(self.hook, os.X_OK))
        self.assert_refusal()

    def test_hook_path_must_select_the_tracked_directory(self):
        self.assert_receipt()
        self.git("config", "core.hooksPath", self.sentinel)
        self.assert_refusal()

    def test_tracked_hook_event_must_be_enabled(self):
        self.assert_receipt()
        self.git("config", "--global", "hook.pre-push.enabled", "false")
        self.assertEqual(self.git("config", "--get", "--type=bool", "hook.pre-push.enabled"), b"false\n")
        self.assert_refusal(reason=b"Error: The pre-push hook event must be enabled.")

    def test_additional_configured_pre_push_hook_is_refused(self):
        self.assert_receipt()
        self.git("config", f"hook.{self.sentinel}.event", "pre-push")
        self.git("config", f"hook.{self.sentinel}.command", str(self.root / self.sentinel))
        self.assert_refusal()


class GitLifecycleTests(unittest.TestCase):
    def test_git_timeout_stops_and_reaps_the_actual_child(self):
        original_popen = subprocess.Popen
        children = []

        def reap_fixture(child):
            # Run after the verdict. A stale Popen returncode must not prevent collection.
            try:
                waited, status = os.waitpid(child.pid, os.WNOHANG)
            except ChildProcessError:
                return
            if not waited:
                descriptor = os.pidfd_open(child.pid)
                try:
                    signal.pidfd_send_signal(descriptor, signal.SIGKILL)
                    self.assertTrue(select.select([descriptor], [], [], 5)[0], "fixture child did not exit")
                    _, status = os.waitpid(child.pid, 0)
                finally:
                    os.close(descriptor)
            child.returncode = os.waitstatus_to_exitcode(status)

        def sleeping_git(arguments, **kwargs):
            self.assertEqual(arguments, ["git", "version"])
            self.assertEqual((kwargs["stdin"], kwargs["stdout"], kwargs["stderr"]),
                             (subprocess.DEVNULL, subprocess.PIPE, subprocess.PIPE))
            self.assertIs(kwargs["start_new_session"], True)
            child = original_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            self.addCleanup(child.stderr.close)
            self.addCleanup(child.stdout.close)
            self.addCleanup(reap_fixture, child)
            children.append(child)
            return child

        with patch.object(CHECK.subprocess, "Popen", side_effect=sleeping_git), patch.object(CHECK, "GIT_TIMEOUT", 0.05):
            with self.assertRaises(subprocess.TimeoutExpired) as expired:
                CHECK.git("version")
        self.assertEqual(expired.exception.timeout, 0.05)
        self.assertEqual(len(children), 1)
        child = children[0]
        self.assertEqual(child.returncode, -signal.SIGKILL)
        # Inspect the parent's wait state without reaping a child on its behalf.
        with self.assertRaises(ChildProcessError):
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        self.assertTrue(child.stdout.closed)
        self.assertTrue(child.stderr.closed)


class OfflineCoherenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="version-coherence-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        write_version_sources(self.root, "2.3.13")

    def test_published_version_fields_must_be_convertible(self):
        helper = PROJECT / "scripts/release/update-published-version.py"
        command = [sys.executable, "-IB", "-X", "int_max_str_digits=640", str(helper),
                   "--root", str(self.root), "--check"]
        ordinary = subprocess.run([*command, "2.3.11"], capture_output=True, timeout=5)
        self.assertEqual(ordinary.returncode, 0, ordinary.stderr)
        for part in range(3):
            with self.subTest(part=part):
                fields = ["2", "3", "11"]
                fields[part] = "8" * 641
                refused = subprocess.run([*command, ".".join(fields)], capture_output=True, timeout=5)
                self.assertEqual(refused.returncode, 65, refused.stderr)
                self.assertEqual(refused.stdout, b"")
                self.assertEqual(refused.stderr, b"Error: version field exceeds Python's decimal conversion limit.\n")

    def test_coherent_source_archive_needs_no_git_or_network(self):
        with patch.object(CHECK, "git", side_effect=AssertionError("Git must not run")):
            self.assertEqual(CHECK.worktree_version(self.root), (2, 3, 13))
        environment = os.environ.copy()
        environment["PATH"] = str(self.root / "no-commands")
        result = subprocess.run(
            [sys.executable, "-B", str(PROJECT / "scripts/check-push-version.py"),
             "coherence", "--root", str(self.root)],
            env=environment, capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_source_carrier_is_checked(self):
        for name in ("src/download-video.sh", "src/install-fedora.sh", "test-static.sh",
                     "README.md", "README.fr.md", "CHANGELOG.md", PREPARE.RPM_PATH):
            with self.subTest(carrier=name):
                write_version_sources(self.root, "2.3.13")
                path = self.root / name
                path.write_text(path.read_text().replace("2.3.13", "2.3.12"))
                with self.assertRaises(CHECK.CheckError):
                    CHECK.worktree_version(self.root)

    def test_published_metadata_stays_distinct_and_coherent(self):
        readme = self.root / "README.fr.md"
        readme.write_text(readme.read_text().replace("2.3.11", "2.3.12"))
        with self.assertRaisesRegex(CHECK.CheckError, "published references"):
            CHECK.worktree_version(self.root)
        write_version_sources(self.root, "2.3.13")
        with readme.open("a") as output:
            output.write("yt-dlp-aria2-downloader-gui-2.3.13.zip\n")
        with self.assertRaisesRegex(CHECK.CheckError, "unpublished"):
            CHECK.worktree_version(self.root)

    def test_published_rpm_distribution_and_unpublished_references(self):
        for name in ("README.md", "README.fr.md"):
            for published, fedora, wrong, arch, wrong_arch in (
                ("2.4.5", 44, 45, "noarch", "x86_64"), ("2.4.6", 45, 44, "x86_64", "noarch"),
            ):
                with self.subTest(name=name, published=published):
                    write_version_sources(self.root, "2.4.7", published)
                    path = self.root / name
                    valid = path.read_text(encoding="utf-8")
                    asset = f"yt-dlp-aria2-downloader-gui-{published}-1.fc{fedora}.{arch}.rpm"
                    url = f"https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/download/v{published}/{asset}"
                    row = f"| Fedora {fedora} | [RPM]({url}) |"
                    self.assertEqual(valid.splitlines().count(row), 1)
                    self.assertEqual(valid.count(asset), 1)
                    for before, after in (
                        (f"-1.fc{fedora}.{arch}.rpm", f"-1.fc{wrong}.{arch}.rpm"),
                        (f".{arch}.rpm", f".{wrong_arch}.rpm"),
                        (f"| Fedora {fedora} | [RPM]", f"| Fedora {wrong} | [RPM]"),
                        (url, url.replace(f"/download/v{published}/", "/download/v0/")),
                    ):
                        self.assertIn(before, valid)
                        path.write_text(valid.replace(before, after, 1), encoding="utf-8")
                        with self.assertRaisesRegex(CHECK.CheckError, "published references"):
                            CHECK.worktree_version(self.root)
                    for suffix in ("fc44.noarch", "fc45.x86_64"):
                        path.write_text(valid + f"yt-dlp-aria2-downloader-gui-2.4.7-1.{suffix}.rpm\n",
                                        encoding="utf-8")
                        with self.assertRaisesRegex(CHECK.CheckError, "unpublished"):
                            CHECK.worktree_version(self.root)

    def test_conflicting_development_announcements_are_rejected(self):
        announcements = {
            "README.md": "The current development version is **2.3.12**.\n",
            "README.fr.md": "La version de développement actuelle est la **2.3.12**.\n",
        }
        for name, previous in announcements.items():
            with self.subTest(carrier=name):
                write_version_sources(self.root, "2.3.13")
                path = self.root / name
                path.write_text(previous + path.read_text())
                with self.assertRaisesRegex(CHECK.CheckError, "exactly once"):
                    CHECK.worktree_version(self.root)

    def test_current_changelog_entry_must_be_first_and_unique(self):
        path = self.root / "CHANGELOG.md"
        for inserted_version in ("2.3.14", "2.3.13"):
            with self.subTest(heading=inserted_version):
                write_version_sources(self.root, "2.3.13")
                path.write_text(path.read_text().replace(
                    "# Changelog\n", f"# Changelog\n\n## {inserted_version} - Unreleased\n", 1
                ))
                with self.assertRaisesRegex(CHECK.CheckError, "begin with one unique"):
                    CHECK.worktree_version(self.root)

    def test_release_examples_require_both_exact_version_arguments(self):
        path = self.root / "README.md"
        for before, after in (("--ref v2.3.13", "--ref v2.3.12"),
                              ("-f tag=v2.3.13", "-f tag=v2.3.130")):
            with self.subTest(argument=before):
                write_version_sources(self.root, "2.3.13")
                path.write_text(path.read_text().replace(before, after))
                with self.assertRaisesRegex(CHECK.CheckError, "manual release"):
                    CHECK.worktree_version(self.root)

    def test_rpm_changelog_must_begin_with_one_current_entry(self):
        path = self.root / PREPARE.RPM_PATH
        for additional in ("* Sat Sep 12 2026 Fixture - 2.3.14-1\n",
                           "* Sat Sep 12 2026 Fixture - 2.3.13-1\n",
                           "* malformed leading entry\n"):
            with self.subTest(entry=additional):
                write_version_sources(self.root, "2.3.13")
                path.write_text(path.read_text().replace("%changelog\n", "%changelog\n" + additional))
                with self.assertRaisesRegex(CHECK.CheckError, "RPM changelog"):
                    CHECK.worktree_version(self.root)

    def test_duplicate_constants_and_symlink_are_rejected(self):
        static = self.root / "test-static.sh"
        with static.open("a") as output:
            output.write("readonly EXPECTED_VERSION='2.3.13'\n")
        with self.assertRaisesRegex(CHECK.CheckError, "exactly one"):
            CHECK.worktree_version(self.root)
        write_version_sources(self.root, "2.3.13")
        static.rename(self.root / "other-static")
        static.symlink_to("other-static")
        with self.assertRaisesRegex(CHECK.CheckError, "regular file"):
            CHECK.worktree_version(self.root)


class SourceVersionPreparationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="source-version-é-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        write_version_sources(self.root, "2.3.13")
        (self.root / "src/download-video.sh").chmod(0o755)

    def snapshot(self):
        return {path: (self.root / path).read_bytes() for path in PREPARE.SOURCE_PATHS}

    def prepare(self, floor="2.3.20", reason="Prepare the next release.", date="2026-09-02", target=None):
        return PREPARE.prepare_source_version(self.root, floor, reason, date, target)

    def test_offline_preparation_changes_seven_surfaces_preserving_publication_and_modes(self):
        before = self.snapshot()
        environment = os.environ.copy()
        environment["PATH"] = str(self.root / "no-commands")
        result = subprocess.run(
            [sys.executable, "-B", str(PROJECT / "scripts/release/prepare-source-version.py"),
             "--root", str(self.root), "--floor-version", "2.3.20", "--date", "2026-09-02",
             "--reason", "Prepare the next release."],
            env=environment, capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "old_version": "2.3.13", "new_version": "2.3.21", "date": "2026-09-02",
            "reason": "Prepare the next release.",
        })
        self.assertEqual(CHECK.worktree_version(self.root), (2, 3, 21))
        after = self.snapshot()
        self.assertEqual({path for path in before if before[path] != after[path]}, set(PREPARE.SOURCE_PATHS))
        CHECK.PUBLISHED.check_published_version(self.root, "2.3.11")
        self.assertIn(b"* Wed Sep 02 2026 OscarFrog", after[PREPARE.RPM_PATH])
        self.assertTrue(after["CHANGELOG.md"].endswith(before["CHANGELOG.md"].removeprefix(b"# Changelog\n\n")))
        self.assertEqual((self.root / "src/download-video.sh").stat().st_mode & 0o777, 0o755)
        self.assertFalse(list(self.root.rglob(".*")))

    def test_staging_preserves_sync_error_if_temporary_unlink_fails(self):
        published = PREPARE.CHECK.PUBLISHED
        target = self.root / "README.md"
        original = target.read_bytes()
        primary = OSError("fixture fsync refused")
        secondary = OSError("fixture unlink refused")
        with patch.object(published.os, "fsync", side_effect=primary) as sync:
            with patch.object(Path, "unlink", autospec=True, side_effect=secondary) as unlink:
                with self.assertRaisesRegex(published.VersionUpdateError, "unable to stage README.md") as failure:
                    published.stage_text(target, "fixture replacement")
        self.assertIs(failure.exception.__cause__, primary)
        sync.assert_called_once()
        unlink.assert_called_once()
        temporary = unlink.call_args.args[0]
        self.assertEqual(temporary.parent, target.parent)
        self.assertNotEqual(temporary, target)
        self.assertEqual(temporary.read_text(), "fixture replacement")
        self.assertEqual(target.read_bytes(), original)
        self.assertTrue(any("fixture unlink refused" in note for note in primary.__notes__))
        temporary.unlink()

    def test_staging_attempts_close_and_unlink_after_write_or_close_error(self):
        published = PREPARE.CHECK.PUBLISHED
        target = self.root / "README.md"
        original = target.read_bytes()
        for sync_failed in (True, False):
            with self.subTest(sync_failed=sync_failed):
                primary = KeyboardInterrupt("fixture interrupted")
                close_error = OSError("fixture close refused")
                stream = tempfile.NamedTemporaryFile(mode="w", dir=self.root, delete=False)
                path = Path(stream.name)
                real_close = stream.close
                def close_owned():
                    real_close()
                    raise close_error
                with (patch.object(published.tempfile, "NamedTemporaryFile", return_value=stream),
                      patch.object(stream, "close", side_effect=close_owned) as close,
                      patch.object(published.os, "fsync", side_effect=primary if sync_failed else None) as sync):
                    if sync_failed:
                        with self.assertRaises(KeyboardInterrupt) as failure:
                            published.stage_text(target, "replacement")
                        self.assertIs(failure.exception, primary)
                        self.assertTrue(any("fixture close refused" in note for note in primary.__notes__))
                    else:
                        with self.assertRaises(published.VersionUpdateError) as error:
                            published.stage_text(target, "replacement")
                        self.assertIs(error.exception.__cause__, close_error)
                close.assert_called_once()
                sync.assert_called_once()
                self.assertTrue(stream.closed)
                self.assertFalse(path.exists())
                self.assertEqual(target.read_bytes(), original)

    def test_unpublished_target_is_retained_and_results_are_deterministic(self):
        originals = PREPARE.read_sources(self.root)
        first = PREPARE.prepare_texts(originals, "2.3.12", "Prepare accumulated corrections.", "2026-09-12")
        second = PREPARE.prepare_texts(originals, "2.3.12", "Prepare accumulated corrections.", "2026-09-12")
        self.assertEqual(first, second)
        self.assertEqual(first[1]["new_version"], "2.3.13")
        self.assertEqual(first[0], originals)

    def test_repeated_explicit_release_preparation_is_a_noop_without_writes(self):
        self.prepare(target="2.4.0")
        before = self.snapshot()
        with patch.object(PREPARE.CHECK.PUBLISHED, "stage_text", side_effect=AssertionError("no write expected")):
            result = self.prepare(target="2.4.0")
        self.assertEqual(result["new_version"], "2.4.0")
        self.assertEqual(self.snapshot(), before)

    def test_release_preparation_promotes_accumulated_unreleased_notes_once(self):
        reason = "Prepare the next release."
        for maintenance, existing_reason in ((False, False), (True, False), (True, True)):
            with self.subTest(maintenance=maintenance, existing_reason=existing_reason):
                write_version_sources(self.root, "2.3.13")
                changelog = self.root / "CHANGELOG.md"
                history = changelog.read_text().removeprefix("# Changelog\n\n")
                notes = "\n### Features\n\n- Accumulated feature.\n\n"
                if maintenance:
                    notes += "### Maintenance\n\n"
                notes += "- Accumulated correction.\n\n"
                if existing_reason:
                    notes += f"- {reason}\n\n"
                changelog.write_text("# Changelog\n\n## Unreleased\n" + notes + history)
                self.prepare(target="2.4.0", reason=reason)
                prepared = changelog.read_text()
                self.assertTrue(prepared.startswith("# Changelog\n\n## 2.4.0 - Unreleased\n"))
                self.assertTrue(prepared.endswith(history))
                self.assertNotIn("\n## Unreleased\n", prepared)
                promoted = prepared.removesuffix(history)
                self.assertEqual(promoted.count("### Maintenance\n"), 1)
                for entry in ("Accumulated feature.", "Accumulated correction.", reason):
                    self.assertEqual(promoted.count(f"- {entry}\n"), 1)
                snapshot = self.snapshot()
                with patch.object(PREPARE.CHECK.PUBLISHED, "stage_text", side_effect=AssertionError("no write expected")):
                    self.prepare(target="2.4.0", reason=reason)
                self.assertEqual(self.snapshot(), snapshot)

    def test_release_target_cannot_reuse_a_tag_or_lower_the_prepared_version(self):
        before = self.snapshot()
        for arguments, expected in (
            ({"target": "2.3.20"}, "must exceed the verified release-tag floor"),
            ({"target": "2.3.19"}, "must exceed the verified release-tag floor"),
            ({"floor": "2.3.11", "target": "2.3.12"}, "must not lower the current source version"),
        ):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(PREPARE.CHECK.CheckError, expected):
                self.prepare(**arguments)
            self.assertEqual(self.snapshot(), before)

    def test_invalid_reason_date_floor_or_source_causes_no_mutation(self):
        before = self.snapshot()
        for arguments, expected in (
            ({"reason": "bad\nreason"}, "source-version reason"),
            ({"reason": "%post"}, "source-version reason"),
            ({"date": "2026-02-30"}, "valid calendar date"),
            ({"date": "2026-9-02"}, "date must use YYYY-MM-DD"),
            ({"floor": "2.3.999999999"}, "bounded numeric MAJOR[.]MINOR[.]PATCH"),
        ):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(PREPARE.CHECK.CheckError, expected):
                self.prepare(**arguments)
            self.assertEqual(self.snapshot(), before)
        (self.root / "README.md").write_text("unexpected source")
        invalid = self.snapshot()
        with self.assertRaisesRegex(PREPARE.CHECK.CheckError, r"README[.]md must describe development version"):
            self.prepare()
        self.assertEqual(self.snapshot(), invalid)

    def test_symlink_carrier_or_parent_is_rejected_without_writing_elsewhere(self):
        source = self.root / "src/install-fedora.sh"
        other = source.with_name("other-file")
        source.rename(other)
        source.symlink_to(other.name)
        with self.assertRaisesRegex(PREPARE.CHECK.CheckError, "regular file"):
            self.prepare()
        self.assertEqual(other.read_text(), "readonly APP_VERSION='2.3.13'\n")
        source.unlink()
        other.rename(source)
        packaging = self.root / "packaging"
        packaging.rename(self.root / "other-packaging")
        packaging.symlink_to("other-packaging", target_is_directory=True)
        with self.assertRaisesRegex(PREPARE.CHECK.CheckError, "real directories"):
            self.prepare()

    def test_staging_disk_full_preserves_all_originals_and_cleans_temporaries(self):
        before = self.snapshot()
        real_stage = PREPARE.CHECK.PUBLISHED.stage_text
        failure = OSError(errno.ENOSPC, "synthetic full disk")
        calls = 0

        def stage(path, text):
            nonlocal calls
            calls += 1
            if calls == 5:
                raise failure
            return real_stage(path, text)

        with patch.object(PREPARE.CHECK.PUBLISHED, "stage_text", side_effect=stage):
            with self.assertRaises(OSError) as caught:
                self.prepare()
        self.assertEqual(calls, 5, "staging did not reach its configured failure")
        self.assertIs(caught.exception, failure)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(list(self.root.rglob(".*")))

    def test_partial_publication_and_interrupt_restore_all_originals(self):
        for failure in (OSError(errno.EIO, "synthetic write failure"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                before = self.snapshot()
                real_replace = os.replace
                destinations = []
                changed_before_failure = set()

                def replace(source, destination):
                    destinations.append(destination)
                    if len(destinations) == 3:
                        changed_before_failure.update(self.root / path for path, data in self.snapshot().items()
                                                      if data != before[path])
                        raise failure
                    return real_replace(source, destination)

                with patch.object(PREPARE.os, "replace", side_effect=replace):
                    with self.assertRaises(type(failure)) as caught:
                        self.prepare()
                self.assertGreaterEqual(len(destinations), 3, "publication did not reach its configured failure")
                self.assertIs(caught.exception, failure)
                self.assertEqual(len(set(destinations[:3])), 3)
                self.assertEqual(changed_before_failure, set(destinations[:2]))
                self.assertCountEqual(destinations[3:], destinations[:2])
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(list(self.root.rglob(".*")))

    def test_source_replaced_during_staging_is_preserved(self):
        real_stage = PREPARE.CHECK.PUBLISHED.stage_text
        calls = 0

        def stage(path, text):
            nonlocal calls
            staged = real_stage(path, text)
            calls += 1
            if calls == 14:
                (self.root / "src/install-fedora.sh").write_text("foreign writer\n")
            return staged

        with patch.object(PREPARE.CHECK.PUBLISHED, "stage_text", side_effect=stage):
            with self.assertRaisesRegex(PREPARE.CHECK.CheckError, "changed while"):
                self.prepare()
        self.assertEqual((self.root / "src/install-fedora.sh").read_text(), "foreign writer\n")
        self.assertEqual(CHECK.extract_version((self.root / "src/download-video.sh").read_bytes()), (2, 3, 13))
        self.assertFalse(list(self.root.rglob(".*")))


if __name__ == "__main__":
    unittest.main()
