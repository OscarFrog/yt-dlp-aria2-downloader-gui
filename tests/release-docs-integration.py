# SPDX-License-Identifier: MIT
"""Replay the release-docs publisher with inert fixtures and a local GitHub API.

Project: yt-dlp-aria2-downloader-gui
Repository path: tests/release-docs-integration.py

This source-only qualification executes the actual fixed workflow shell and
Python, never a remote service or a workflow dispatch. It is intentionally
non-executable; invoke it with python3.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock


PROJECT = Path(__file__).resolve().parents[1]
SOURCE_PATHS = (
    "CHANGELOG.md", "README.fr.md", "README.md", "src/download-video.sh",
    "src/install-fedora.sh", "packaging/rpm/yt-dlp-aria2-downloader-gui.spec", "test-static.sh",
)
PATHS = ("README.fr.md", "README.md", "test-static.sh")
MAIN, TARGET, RELEASE, TREE = (letter * 40 for letter in "abcd")
ZERO = "0" * 40
RELEASE_VERSION = "100.0.0"
BRANCH = "automation/release-docs-v" + RELEASE_VERSION
DATE = "2026-09-12"
REASON = "Synchronize published release documentation."
UPLOAD_CHECK = "Validate data-only documentation candidate for upload"
VERIFY_PATCH = "Revalidate and reproduce candidate patch"


def workflow_step(name):
    """Read the actual literal run block without a YAML parsing dependency."""
    lines = (PROJECT / ".github/workflows/release-docs.yml").read_text(encoding="utf-8").splitlines()
    marker = "      - name: " + name
    matches = [index for index, line in enumerate(lines) if line == marker]
    if len(matches) != 1:
        raise AssertionError("expected exactly one workflow step: " + name)
    block = iter(lines[matches[0] + 1:])
    for line in block:
        if line == "        run: |":
            break
        if line.strip() and not line.lstrip().startswith("#") and not line.startswith("        "):
            raise AssertionError("step has no literal shell block: " + name)
    else:
        raise AssertionError("step has no literal shell block: " + name)
    result = []
    for line in block:
        if not line.strip() and not line.startswith("          "):
            result.append("")
            continue
        if not line.startswith("          "):
            break
        result.append(line[10:])
    if not any(line.strip() and not line.lstrip().startswith("#") for line in result):
        raise AssertionError("empty workflow shell block: " + name)
    return "\n".join(result) + "\n"


def observed_step(name):
    """Report a failing shell line and status without expanding its command or arguments."""
    return r"""trap 'printf "workflow-refusal %d %d\n" "$LINENO" "$?" >&2' ERR""" + "\n" + workflow_step(name)


FAKE_GH = r'''#!/usr/bin/env python3
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

root = Path(os.environ["REPLAY_ROOT"])
state_path = root / "api-state.json"
state = json.loads(state_path.read_text())
args = sys.argv[1:]

def save():
    state_path.write_text(json.dumps(state))

def require(condition):
    # The API fixture is also an oracle and must survive PYTHONOPTIMIZE.
    if not condition:
        raise AssertionError("invalid simulated API request")

def emit(value):
    text = json.dumps(value)
    if "--jq" in args:
        query = args[args.index("--jq") + 1]
        result = subprocess.run(["jq", "-r", query], input=text, text=True, capture_output=True, check=True)
        print(result.stdout, end="")
    else:
        print(text)

if args[:2] == ["release", "verify"]:
    sys.exit(0)
if args[:2] == ["release", "view"]:
    fedora = 44 if state["scenario"] == "wrong-release-rpm" else 45
    arch = "noarch" if state["scenario"] == "wrong-release-arch" else "x86_64"
    asset = {"name": f"yt-dlp-aria2-downloader-gui-100.0.0-1.fc{fedora}.{arch}.rpm", "size": 1024}
    assets = [asset]
    if state["scenario"] != "missing-release-zip":
        assets.append({"name": "yt-dlp-aria2-downloader-gui-100.0.0.zip", "size": 1024})
    emit({"isImmutable": True, "assets": assets})
    sys.exit(0)
path = next(arg for arg in args if arg.startswith("repos/"))
route = path.split("/", 3)[3]
method = args[args.index("--method") + 1] if "--method" in args else "GET"
if method != "GET":
    payload = json.loads(Path(args[args.index("--input") + 1]).read_text())
    state["writes"].append([method, route, payload])
    save()
    if route == "git/blobs":
        data = base64.b64decode(payload["content"], validate=True)
        require(payload["encoding"] == "base64")
        emit({"sha": hashlib.sha1(data).hexdigest()})
    elif route == "git/trees":
        require(payload["base_tree"] == "d" * 40)
        require(len(payload["tree"]) == 3)
        emit({"sha": "1" * 40})
    elif route == "git/commits":
        require(payload["parents"] == [state["base_sha"]])
        emit({"sha": "2" * 40})
    else:
        require(route in ("git/refs", "git/refs/heads/" + state["branch"]))
        if method == "PATCH":
            require(isinstance(payload, dict) and payload.keys() == {"sha", "force"} and payload["sha"] == "2" * 40)
            if payload["force"] is not False:
                raise AssertionError("invalid simulated API request: force must be JSON false")
        else:
            require(payload == {"ref": "refs/heads/" + state["branch"], "sha": "2" * 40})
        if state["scenario"] == "ref-race":
            sys.exit(1)
        state["target_sha"] = "2" * 40
        save()
        emit({"object": {"sha": "3" * 40 if state["scenario"] == "ambiguous" else "2" * 40}})
elif route == "git/ref/heads/main":
    state["main_reads"] += 1
    save()
    sha = "e" * 40 if state["scenario"] == "main-race" and state["main_reads"] >= 3 else "a" * 40
    emit({"object": {"sha": sha}})
elif route == "git/matching-refs/heads/" + state["branch"]:
    refs = [] if state["target_sha"] == "0" * 40 else [{"ref": "refs/heads/" + state["branch"], "object": {"sha": state["target_sha"]}}]
    emit(refs)
elif route == "git/ref/heads/" + state["branch"]:
    emit({"object": {"sha": state["target_sha"]}})
elif route == "git/matching-refs/tags/v":
    tags = [{"ref": "refs/tags/v100.0.0", "object": {"sha": "c" * 40}},
            {"ref": "refs/tags/v102.4.5", "object": {"sha": "f" * 40}}]
    emit([tags] if "--slurp" in args else tags)
elif route == "commits/v100.0.0":
    emit({"sha": "c" * 40})
elif route.startswith("compare/"):
    emit({"merge_base_commit": {"sha": route[8:].split("...")[0]}})
elif route.startswith("contents/"):
    relative, revision = route[9:].split("?ref=")
    require(revision in ("a" * 40, state["base_sha"]))
    sys.stdout.buffer.write((root / "base" / relative).read_bytes())
elif route == "git/commits/" + state["base_sha"]:
    emit(json.loads((root / "commit.json").read_text()))
elif route == "git/trees/" + "d" * 40 + "?recursive=true":
    emit(json.loads((root / "tree.json").read_text()))
else:
    raise AssertionError("unexpected simulated GitHub API route")
'''


class WorkflowSelectionTests(unittest.TestCase):
    def test_only_the_named_step_supplies_the_replayed_block(self):
        target = "      - name: Target\n"
        other = "      - name: Next\n        run: |\n          echo other\n"
        wanted = target + "        if: always()\n        run: |\n          echo first\n  \n          echo second\n"
        action = target + "        uses: local/fixture\n"
        with tempfile.TemporaryDirectory() as directory:
            workflow = Path(directory) / ".github/workflows/release-docs.yml"
            workflow.parent.mkdir(parents=True)
            with mock.patch(f"{__name__}.PROJECT", Path(directory)):
                workflow.write_text(wanted + other)
                self.assertEqual(workflow_step("Target"), "echo first\n\necho second\n")
                for label, source, reason in (
                    ("absent", other, "exactly one"),
                    ("duplicate", wanted + wanted, "exactly one"),
                    ("next step", action + other, "no literal shell block"),
                    ("next job", action + "  next-job:\n    steps:\n" + other, "no literal shell block"),
                    ("final step", action, "no literal shell block"),
                    ("blank", target + "        run: |\n          \n" + other, "empty workflow shell block"),
                    ("comments", target + "        run: |\n          # no command\n" + other, "empty workflow shell block"),
                ):
                    with self.subTest(case=label):
                        workflow.write_text(source)
                        with self.assertRaisesRegex(AssertionError, reason):
                            workflow_step("Target")


@unittest.skipUnless(shutil.which("git") and shutil.which("jq"), "Git and jq are required for workflow replay")
class ReleaseDocsReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_temporary = tempfile.TemporaryDirectory(prefix="release-docs-seed-")
        cls.addClassCleanup(cls.seed_temporary.cleanup)
        cls.seed = Path(cls.seed_temporary.name)
        cls.populate_seed(cls.seed)

    @classmethod
    def populate_seed(cls, root):
        # Only inert input bytes are shared within this run. API counters,
        # manifests, mutations and Git repositories belong to each test copy.
        base = root / "base"
        handoff = root / "runtime/release-docs-verified"
        for relative in SOURCE_PATHS:
            destination = base / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(PROJECT / relative, destination)
        cls.command("prepare-source-version.py", "--root", base, "--floor-version", "100.0.0", "--date", DATE, "--reason", REASON)
        # The executable static fixture exceeds typical single-argument limits.
        with (base / "test-static.sh").open("a") as stream:
            stream.write("\n# " + "fixture" * 40000 + "\n")
        handoff.mkdir(parents=True)
        for relative in PATHS:
            shutil.copy2(base / relative, handoff / relative)
        cls.command("update-published-version.py", RELEASE_VERSION, "--root", handoff)
        (root / "bin").mkdir()
        gh = root / "bin/gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o700)
        (root / "publisher.sh").write_text(workflow_step("Revalidate release and publish allowlisted branch"))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="release-docs-replay-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        shutil.copytree(self.seed, self.root, dirs_exist_ok=True)
        self.base = self.root / "base"
        self.handoff = self.root / "runtime/release-docs-verified"
        self.script = self.root / "publisher.sh"
        self.git_environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.git_environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    @staticmethod
    def command(script, *arguments):
        return subprocess.run(
            ["python3", "-B", str(PROJECT / "scripts/release" / script), *map(str, arguments)],
            capture_output=True, text=True, timeout=15, check=True,
        )

    def git(self, *arguments, cwd=None):
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *map(str, arguments)],
                              cwd=cwd or self.base, env=self.git_environment,
                              capture_output=True, text=True, timeout=15, check=True)

    def initialize_git_source(self):
        (self.base / "scripts/release").mkdir(parents=True)
        for name in ("check-push-version.py", "release/prepare-source-version.py", "release/update-published-version.py"):
            shutil.copy2(PROJECT / "scripts" / name, self.base / "scripts" / name)
        remote = self.root / "remote.git"
        self.git("init", "--bare", remote, cwd=self.root)
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", "Fixture")
        self.git("tag", "--no-sign", "v" + RELEASE_VERSION)
        self.git("remote", "add", "origin", remote)
        self.git("push", "origin", "main", "refs/tags/v" + RELEASE_VERSION)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def run_preparation(self, sha):
        script = self.root / "prepare.sh"
        script.write_text(workflow_step("Prepare allowlisted documentation patch"))
        (self.root / "prepare-runtime").mkdir(mode=0o700, exist_ok=True)
        environment = dict(self.git_environment, RELEASE_TAG="v" + RELEASE_VERSION, RELEASE_SHA=sha,
                           RUNNER_TEMP=str(self.root / "prepare-runtime"),
                           GITHUB_OUTPUT=str(self.root / "prepare-output"))
        return subprocess.run(["bash", str(script)], cwd=self.base, env=environment,
                              capture_output=True, text=True, timeout=20)

    def run_upload_check(self, runtime, context, handoff_id):
        return subprocess.run(
            ["bash", "-c", observed_step(UPLOAD_CHECK)],
            cwd=self.base, env=dict(self.git_environment, RUNNER_TEMP=str(runtime),
                                    VERSION_CONTEXT=context, HANDOFF_ID=handoff_id),
            capture_output=True, text=True, timeout=10,
        )

    def run_verifier(self, context, suffix):
        checkout = self.root / ("verify-" + suffix)
        self.git("clone", "--no-hardlinks", self.root / "remote.git", checkout, cwd=self.root)
        self.git("checkout", "--detach", context["base_sha"], cwd=checkout)
        fake_bin = self.root / ("verify-bin-" + suffix)
        fake_bin.mkdir()
        gh = fake_bin / "gh"
        gh.write_text("#!/bin/bash\nset -eu\ncase \"$1 $2\" in\n"
                      "'release view') printf '%s\\n' true ;;\n"
                      "'release verify') exit 0 ;;\n*) exit 99 ;;\nesac\n")
        gh.chmod(0o700)
        script = self.root / "verify.sh"
        script.write_text(observed_step(VERIFY_PATCH), encoding="utf-8")
        environment = dict(self.git_environment, RELEASE_TAG="v" + RELEASE_VERSION,
                           RELEASE_SHA=context["release_sha"], RELEASE_VERSION=RELEASE_VERSION,
                           VERSION_CONTEXT=(self.root / "prepare-runtime/release-docs-candidate/release-docs-metadata.json").read_text().strip(),
                           GITHUB_REPOSITORY="fixture/repository",
                           PATH=str(fake_bin) + os.pathsep + os.environ["PATH"],
                           RUNNER_TEMP=str(self.root / "prepare-runtime"))
        return subprocess.run(["bash", str(script)], cwd=checkout, env=environment,
                              capture_output=True, text=True, timeout=20)

    def assert_step_succeeded(self, result):
        self.assertEqual(result.returncode, 0, "valid workflow fixture refused")
        self.assertFalse("workflow-refusal " in result.stderr, "workflow reported a refusal on success")

    def assert_refused_at(self, result, step, guard):
        source = observed_step(step).splitlines()
        matches = [number for number, line in enumerate(source, 1) if guard in line]
        self.assertEqual(len(matches), 1, (step, guard))
        self.assertEqual(result.returncode, 1, "workflow refusal status")
        diagnostics = result.stderr.splitlines()
        # A foreign diagnostic can contain private operands. Keep its text out of unittest failures.
        self.assertTrue(diagnostics[:1] == [f"workflow-refusal {matches[0]} 1"], "first workflow refusal")
        # A refusal inside the upload subshell propagates once to its parent.
        propagation = []
        if step == UPLOAD_CHECK:
            opening = source.index("(") + 1
            closing = source.index(")") + 1
            if opening < matches[0] < closing:
                propagation.append(f"workflow-refusal {closing} 1")
        self.assertTrue(diagnostics[1:] == propagation, "workflow refusal propagation")

    def manifest(self, root, output, paths):
        (root / output).write_text("".join(
            f"{hashlib.sha256((root / path).read_bytes()).hexdigest()}  {path}\n" for path in paths
        ))

    def prepare(self, followup=False, scenario="normal"):
        target = TARGET if followup else ZERO
        base = TARGET if followup else MAIN
        refs = {"refs/heads/main": MAIN, "refs/tags/v100.0.0": RELEASE, "refs/tags/v102.4.5": "f" * 40}
        if followup:
            refs["refs/heads/" + BRANCH] = target
        catalog = b"".join(sorted(f"{oid}\t{ref}\n".encode() for ref, oid in refs.items()))
        self.context = {
            "schema_version": 1, "remote": "origin", "branch": BRANCH, "main_sha": MAIN,
            "target_sha": target, "base_sha": base, "current_version": "100.0.1",
            "refs_sha256": hashlib.sha256(catalog).hexdigest(),
            "release_tag": "v" + RELEASE_VERSION, "release_sha": RELEASE, "release_version": RELEASE_VERSION,
        }
        (self.handoff / "release-docs-metadata.json").write_text(json.dumps(self.context) + "\n")
        self.manifest(self.base, "base.sha256", PATHS)
        shutil.copyfile(self.base / "base.sha256", self.handoff / "release-docs-base-tree.sha256")
        self.rehash()
        (self.root / "commit.json").write_text(json.dumps({
            "sha": base, "tree": {"sha": TREE}, "committer": {"date": DATE + "T08:09:10Z"},
        }))
        (self.root / "tree.json").write_text(json.dumps({
            "sha": TREE, "truncated": False, "tree": [{
                "path": path, "type": "blob", "mode": "100755" if path in
                ("src/download-video.sh", "src/install-fedora.sh", "test-static.sh") else "100644",
            } for path in PATHS],
        }))
        (self.root / "api-state.json").write_text(json.dumps({
            "branch": BRANCH, "base_sha": base, "target_sha": target, "scenario": scenario,
            "main_reads": 0, "writes": [],
        }))

    def rehash(self):
        self.manifest(self.handoff, "release-docs-tested-tree.sha256", PATHS)
        self.manifest(self.handoff, "release-docs-handoff.sha256", (*PATHS,
            "release-docs-base-tree.sha256", "release-docs-tested-tree.sha256", "release-docs-metadata.json"))

    def run_publisher(self):
        environment = dict(self.git_environment, PATH=str(self.root / "bin") + os.pathsep + os.environ["PATH"],
                           REPLAY_ROOT=str(self.root), RUNNER_TEMP=str(self.root / "runtime"),
                           GITHUB_REPOSITORY="fixture/repository", GITHUB_STEP_SUMMARY=str(self.root / "summary"),
                           RELEASE_VERSION=RELEASE_VERSION, RELEASE_TAG="v" + RELEASE_VERSION,
                           RELEASE_SHA=RELEASE, VERSION_CONTEXT=json.dumps(self.context))
        result = subprocess.run(["bash", str(self.script)], env=environment, cwd=self.root,
                                capture_output=True, text=True, timeout=30)
        state = json.loads((self.root / "api-state.json").read_text())
        return result, state

    def test_creation_preserves_verified_large_bytes_and_modes(self):
        self.prepare()
        expected = {name: hashlib.sha256((self.handoff / name).read_bytes()).hexdigest() for name in PATHS}
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(state["writes"][-1][0:2], ["POST", "git/refs"])
        blobs = [entry for entry in state["writes"] if entry[1] == "git/blobs"]
        self.assertEqual(len(blobs), 3)
        self.assertGreater(max(len(entry[2]["content"]) for entry in blobs), 262144)
        transferred = {}
        for _, _, payload in blobs:
            self.assertEqual(payload["encoding"], "base64")
            data = base64.b64decode(payload["content"], validate=True)
            # The simulated API returns SHA-1 of the raw fixture bytes as its blob ID.
            transferred[hashlib.sha1(data).hexdigest()] = hashlib.sha256(data).hexdigest()
        entries = next(entry[2]["tree"] for entry in state["writes"] if entry[1] == "git/trees")
        self.assertCountEqual([entry["path"] for entry in entries], PATHS)
        for entry in entries:
            name = entry["path"]
            with self.subTest(path=name):
                self.assertEqual(entry["type"], "blob")
                self.assertEqual(entry["mode"], "100755" if name == "test-static.sh" else "100644")
                self.assertIn(entry["sha"], transferred, "Tree references a blob that was not transferred")
                self.assertEqual(transferred[entry["sha"]], expected[name],
                                 "Transferred blob differs from the verified file")

    def test_fixture_copies_do_not_share_mutable_inodes_or_state(self):
        expected = {"publisher.sh", "bin/gh",
                    *("base/" + path for path in SOURCE_PATHS),
                    *("runtime/release-docs-verified/" + path for path in PATHS)}
        self.assertEqual({path.relative_to(self.seed).as_posix()
                          for path in self.seed.rglob("*") if path.is_file()}, expected)
        before = {}
        sibling = self.root / "sibling"
        shutil.copytree(self.seed, sibling)
        for relative in expected:
            original = self.seed / relative
            copied = self.root / relative
            other = sibling / relative
            self.assertFalse(original.is_symlink())
            before[relative] = original.read_bytes()
            self.assertEqual(copied.read_bytes(), before[relative])
            self.assertEqual(copied.stat().st_mode, original.stat().st_mode)
            self.assertEqual(len({(path.stat().st_dev, path.stat().st_ino)
                                  for path in (original, copied, other)}), 3)
        (self.base / "src/download-video.sh").write_text("mutated private source\n")
        self.prepare()
        self.assertFalse((sibling / "api-state.json").exists())
        self.assertFalse((self.seed / "api-state.json").exists())
        for relative, contents in before.items():
            self.assertEqual((self.seed / relative).read_bytes(), contents)
            self.assertEqual((sibling / relative).read_bytes(), contents)

    def test_api_oracle_rejects_forced_ref_updates_under_optimization(self):
        for level, force in (("1", True), ("1", 0), ("2", True), ("2", 0)):
            with self.subTest(optimization=level, force=force):
                self.prepare()
                payload = self.root / "unsafe-ref-update.json"
                payload.write_text(json.dumps({"sha": "2" * 40, "force": force}))
                result = subprocess.run(
                    [str(self.root / "bin/gh"), "api", "repos/fixture/repository/git/refs/heads/" + BRANCH,
                     "--method", "PATCH", "--input", str(payload)],
                    env=dict(os.environ, PYTHONOPTIMIZE=level, REPLAY_ROOT=str(self.root)),
                    capture_output=True, text=True, timeout=10,
                )
                self.assertNotEqual(result.returncode, 0, "optimized API oracle accepted a forced update")
                self.assertTrue(result.stderr.rstrip().endswith(
                    "AssertionError: invalid simulated API request: force must be JSON false"), "wrong fixture refusal")
                state = json.loads((self.root / "api-state.json").read_text())
                self.assertEqual(state["target_sha"], ZERO)

    def test_seed_creation_failure_releases_its_temporary_directory(self):
        roots = []

        class BrokenSeed(ReleaseDocsReplay):
            @classmethod
            def populate_seed(cls, root):
                roots.append(root)
                (root / "partial").write_text("incomplete fixture")
                raise RuntimeError("fixture preparation failed")

        with self.assertRaisesRegex(RuntimeError, "fixture preparation failed"):
            BrokenSeed.setUpClass()
        # unittest invokes class cleanups even when setUpClass fails.
        BrokenSeed.doClassCleanups()
        self.assertEqual(len(roots), 1)
        self.assertFalse(roots[0].exists())

    def test_followup_is_fast_forward_without_a_source_bump(self):
        self.prepare(followup=True)
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(state["writes"][-1], ["PATCH", "git/refs/heads/" + BRANCH,
                                               {"sha": "2" * 40, "force": False}])
        self.assertIs(state["writes"][-1][2]["force"], False)

    def test_changed_main_refuses_source_publication(self):
        self.prepare(scenario="main-race")
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertFalse(any(entry[1].startswith("git/refs") for entry in state["writes"]))

    def test_ref_race_and_ambiguous_response_are_not_success(self):
        for scenario in ("ref-race", "ambiguous"):
            with self.subTest(scenario=scenario):
                self.prepare(followup=True, scenario=scenario)
                result, state = self.run_publisher()
                ref_writes = [entry for entry in state["writes"] if entry[1].startswith("git/refs")]
                self.assertEqual(ref_writes, [["PATCH", "git/refs/heads/" + BRANCH,
                                               {"sha": "2" * 40, "force": False}]])
                self.assertIs(ref_writes[0][2]["force"], False)
                self.assertEqual(state["target_sha"], TARGET if scenario == "ref-race" else "2" * 40)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("Prepared exact", result.stdout)

    def test_release_platform_links_match_the_immutable_rpm_before_any_write(self):
        for scenario in ("wrong-release-rpm", "wrong-release-arch"):
            with self.subTest(scenario=scenario):
                self.prepare(scenario=scenario)
                result, state = self.run_publisher()
                self.assertEqual(result.returncode, 65, result.stderr)
                self.assertIn("immutable release does not contain the expected Fedora RPM", result.stderr)
                self.assertEqual(state["writes"], [])

    def test_release_missing_the_linked_zip_is_rejected_before_any_write(self):
        self.prepare(scenario="missing-release-zip")
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertIn("immutable release does not contain the expected source ZIP", result.stderr)
        self.assertEqual(state["writes"], [])

    def test_rehashed_french_fedora_link_cannot_substitute_a_different_build(self):
        self.prepare()
        asset = f"yt-dlp-aria2-downloader-gui-{RELEASE_VERSION}-1.fc45.x86_64.rpm"
        url = f"https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/download/v{RELEASE_VERSION}/{asset}"
        for name in ("README.md", "README.fr.md"):
            data = (self.handoff / name).read_text(encoding="utf-8")
            self.assertEqual(data.splitlines().count(f"| Fedora 45 | [RPM]({url}) |"), 1)
            self.assertEqual(data.count(asset), 1)
        french = self.handoff / "README.fr.md"
        valid = french.read_text(encoding="utf-8")
        french.write_text(valid.replace(asset, asset.replace(".fc45.", ".fc44."), 1), encoding="utf-8")
        self.rehash()
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertIn("candidate changed bytes", result.stderr)
        self.assertEqual(state["writes"], [])

    def test_rehashed_candidate_code_change_is_rejected_before_any_write(self):
        self.prepare()
        with (self.handoff / "test-static.sh").open("a") as stream:
            stream.write("\nprintf 'unreviewed candidate code'\n")
        self.rehash()
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertIn("candidate changed bytes beyond the exact transformation", result.stderr)
        self.assertEqual(state["writes"], [])

    def test_extra_nested_directory_is_rejected(self):
        self.prepare()
        original = self.handoff / "packaging"
        saved = self.root / "foreign-packaging"
        saved.mkdir()
        (saved / "untouched").write_text("foreign fixture")
        original.symlink_to(saved, target_is_directory=True)
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertIn("handoff contains a substituted directory", result.stderr)
        self.assertEqual(state["writes"], [])
        self.assertEqual((saved / "untouched").read_text(), "foreign fixture")

    def test_source_version_metadata_mismatch_is_rejected(self):
        self.prepare()
        self.context["current_version"] = "102.4.6"
        (self.handoff / "release-docs-metadata.json").write_text(json.dumps(self.context))
        self.rehash()
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertIn("main source version differs", result.stderr)
        self.assertEqual(state["writes"], [])

    def test_rehashed_artificial_source_bump_is_rejected(self):
        self.prepare()
        static = self.handoff / "test-static.sh"
        static.write_text(static.read_text().replace(
            "readonly EXPECTED_VERSION='100.0.1'", "readonly EXPECTED_VERSION='100.0.2'"))
        self.rehash()
        result, state = self.run_publisher()
        self.assertEqual(result.returncode, 65, result.stderr)
        self.assertIn("candidate changed bytes beyond the exact transformation", result.stderr)
        self.assertEqual(state["writes"], [])

    def test_preparation_noop_preserves_source_version_and_creates_no_handoff(self):
        self.command("update-published-version.py", RELEASE_VERSION, "--root", self.base)
        sha = self.initialize_git_source()
        before = (self.base / "src/download-video.sh").read_bytes()
        result = self.run_preparation(sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.base / "src/download-video.sh").read_bytes(), before)
        self.assertEqual(self.git("diff", "--name-only").stdout, "")
        self.assertIn("update=false\n", (self.root / "prepare-output").read_text())
        self.assertFalse((self.root / "prepare-runtime/release-docs-candidate").exists())
        workflow = (PROJECT / ".github/workflows/release-docs.yml").read_text()
        gate = "if: steps.prepare.outputs.update == 'true'"
        validation = "Validate data-only documentation candidate for upload"
        transfer = "Upload data-only documentation candidate"
        for step in (validation, transfer):
            self.assertIn(f"      - name: {step}\n        {gate}\n", workflow)
        preparation = workflow.split("\n  verify-release-docs:")[0]
        self.assertLess(preparation.index(validation), preparation.index(transfer))
        self.assertNotIn("continue-on-error", preparation)
        upload = preparation.split("      - name: " + transfer + "\n")[1]
        self.assertEqual([line.strip() for line in upload.splitlines() if line.lstrip().startswith("path:")],
                         ["path: ${{ runner.temp }}/release-docs-candidate/"])

    def test_preparation_stops_when_differences_cannot_be_read(self):
        sha = self.initialize_git_source()
        fake_bin = self.root / "diff-bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text('#!/bin/bash\n[[ $1 != diff ]] || exit 128\nexec "${REAL_GIT}" "$@"\n')
        fake_git.chmod(0o700)
        self.git_environment.update(
            REAL_GIT=shutil.which("git"),
            PATH=str(fake_bin) + os.pathsep + os.environ["PATH"])
        result = self.run_preparation(sha)
        self.assertEqual(result.returncode, 128, result.stderr)
        self.assertNotIn("update=", (self.root / "prepare-output").read_text())

    def test_candidate_upload_refuses_incomplete_substituted_and_unsafe_inputs(self):
        self.initialize_git_source()
        with (self.base / "README.md").open("a") as readme:
            readme.write("\nUpdated fixture documentation.\n")
        patch = self.git("diff", "--binary", "--", *PATHS).stdout.encode()
        context = '{"release_version":"100.0.0"}'
        entries = "${#entries[@]}"
        regular_file = "-f ${file}"
        manifest_bytes = "cmp -s -- - release-docs-handoff.sha256"
        for case, guard in (
            ("complete", None), ("patch-only", entries), ("missing-patch", entries),
            ("missing-metadata", entries), ("missing-manifest", entries),
            ("short-manifest", manifest_bytes), ("corrupt-manifest", manifest_bytes),
            ("extra-hidden", entries), ("extra-newline", entries), ("symlink", regular_file),
            ("hardlink", regular_file), ("fifo", regular_file),
            ("wrong-context", "cmp -s -- - release-docs-metadata.json"),
            ("rehashed-patch", "git diff --binary"), ("different-directory", "${HANDOFF_ID:?}"),
            ("symlink-directory", "-d ${handoff_dir}"),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=self.root) as tmp:
                runtime = Path(tmp)
                directory = runtime / "release-docs-candidate"
                directory.mkdir(mode=0o700)
                identity = directory.stat()
                payload = directory / "release-docs.patch"
                metadata = directory / "release-docs-metadata.json"
                manifest = directory / "release-docs-handoff.sha256"
                payload.write_bytes(patch)
                metadata.write_text(context + "\n")
                self.manifest(directory, manifest.name, (payload.name, metadata.name))
                if case in ("missing-manifest", "patch-only"):
                    manifest.unlink()
                if case in ("missing-metadata", "patch-only"):
                    metadata.unlink()
                if case == "missing-patch":
                    payload.unlink()
                if case == "short-manifest":
                    self.manifest(directory, manifest.name, (payload.name,))
                elif case == "corrupt-manifest":
                    manifest.write_text("0" * 64 + manifest.read_text()[64:])
                elif case in ("extra-hidden", "extra-newline"):
                    (directory / (".private" if case == "extra-hidden" else "\n")).touch()
                elif case in ("symlink", "hardlink", "fifo"):
                    other = payload.rename(runtime / "original-patch")
                    if case == "symlink":
                        payload.symlink_to(other)
                    elif case == "hardlink":
                        os.link(other, payload)
                    else:
                        os.mkfifo(payload)
                elif case in ("wrong-context", "rehashed-patch"):
                    if case == "wrong-context":
                        metadata.write_text('{"release_version":"100.0.1"}\n')
                    else:
                        payload.write_bytes(patch + b"\n")
                    self.manifest(directory, manifest.name, (payload.name, metadata.name))
                elif case in ("different-directory", "symlink-directory"):
                    old = directory.rename(runtime / "original-directory")
                    if case == "different-directory":
                        shutil.copytree(old, directory)
                    else:
                        directory.symlink_to(old, target_is_directory=True)
                result = self.run_upload_check(runtime, context, f"{identity.st_dev}:{identity.st_ino}")
                if guard is None:
                    self.assert_step_succeeded(result)
                else:
                    self.assert_refused_at(result, UPLOAD_CHECK, guard)

    def test_preparation_uses_target_descendant_without_source_bump(self):
        # This fixture qualifies preparation and object binding. Its static
        # command is deliberately inert; it does not claim full-tree validation.
        static = self.base / "test-static.sh"
        static.write_text(static.read_text().replace("#!/usr/bin/env bash\n", "#!/usr/bin/env bash\nexit 0\n", 1))
        release_sha = self.initialize_git_source()
        self.git("checkout", "-b", BRANCH)
        self.command("prepare-source-version.py", "--root", self.base, "--floor-version", "103.0.0", "--date", DATE, "--reason", REASON)
        self.git("add", ".")
        self.git("commit", "--no-gpg-sign", "-m", "Existing automation source")
        target_sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("push", "origin", BRANCH)
        self.git("checkout", "main")
        result = self.run_preparation(release_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        candidate = self.root / "prepare-runtime/release-docs-candidate"
        context = json.loads((candidate / "release-docs-metadata.json").read_text())
        self.assertEqual(context["base_sha"], target_sha)
        self.assertEqual(context["target_sha"], target_sha)
        self.assertEqual(context["current_version"], "100.0.1")
        self.assertNotIn("next_version", context)
        self.assertNotIn("floor_version", context)
        self.assertEqual(set(self.git("diff", "--name-only").stdout.splitlines()), set(PATHS))
        declarations = re.findall(r"^readonly VERSION=[\"']([0-9.]+)[\"']$",
                                  (self.base / "src/download-video.sh").read_text(), re.M)
        self.assertEqual(declarations, ["103.0.1"])
        self.assertIn("update=true\n", (self.root / "prepare-output").read_text())
        for path in set(SOURCE_PATHS) - set(PATHS):
            self.assertEqual((self.base / path).read_bytes(),
                             self.git("show", target_sha + ":" + path).stdout.encode())
        outputs = dict(line.split("=", 1) for line in (self.root / "prepare-output").read_text().splitlines())
        admitted = self.run_upload_check(candidate.parent, outputs["context"], outputs["handoff_id"])
        self.assert_step_succeeded(admitted)
        verified = self.run_verifier(context, "valid")
        self.assert_step_succeeded(verified)
        # Digests alone do not authenticate an allowed path's contents: the
        # fresh verifier must reject even a rehashed, allowlisted code edit.
        patch = candidate / "release-docs.patch"
        before = patch.read_bytes()
        tampered = before.replace(
            b"+readonly EXPECTED_PUBLISHED_VERSION='100.0.0'",
            b"+readonly EXPECTED_PUBLISHED_VERSION='100.0.0'; exit 0")
        self.assertNotEqual(before, tampered)
        patch.write_bytes(tampered)
        self.manifest(candidate, "release-docs-handoff.sha256",
                      ("release-docs.patch", "release-docs-metadata.json"))
        rejected = self.run_verifier(context, "tampered")
        self.assert_refused_at(rejected, VERIFY_PATCH, 'cmp -s -- "${expected_patch}"')

    def test_successive_publications_keep_frozen_download_links_resolvable(self):
        prefix = "https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/"
        archives = {}
        assets = {}
        for version in (RELEASE_VERSION, "100.0.1"):
            self.command("update-published-version.py", version, "--root", self.base)
            assets["v" + version] = {
                f"yt-dlp-aria2-downloader-gui-{version}-1.fc45.x86_64.rpm",
                f"yt-dlp-aria2-downloader-gui-{version}.zip",
            }
            for name in ("README.md", "README.fr.md"):
                archives[version, name] = (self.base / name).read_text()
            before = {name: (self.base / name).read_bytes() for name in PATHS}
            self.command("update-published-version.py", version, "--root", self.base)
            self.assertEqual(before, {name: (self.base / name).read_bytes() for name in PATHS})
        for (version, name), frozen in archives.items():
            with self.subTest(version=version, name=name):
                self.assertIn(prefix + "latest)", frozen)
                links = re.findall(r"\[(?:RPM|ZIP)\]\(([^)]+)\)", frozen)
                self.assertCountEqual(links, [prefix + f"download/v{version}/{asset}"
                                              for asset in assets["v" + version]])

    def test_published_update_accepts_older_release_but_refuses_future_or_downgrade(self):
        self.command("update-published-version.py", RELEASE_VERSION, "--root", self.base)
        before = {path: (self.base / path).read_bytes() for path in PATHS}
        for rejected, expected in (
            ("100.0.2", "Error: release version exceeds the checked-out development contract: requested 100.0.2, found 100.0.1"),
            ("99.9.9", "Error: published release updates must increase monotonically: 100.0.0 -> 99.9.9"),
        ):
            with self.subTest(version=rejected):
                result = subprocess.run([
                    "python3", "-B", str(PROJECT / "scripts/release/update-published-version.py"),
                    rejected, "--root", str(self.base),
                ], capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 65, result.stderr)
                self.assertTrue(result.stderr.splitlines()[-1:] == [expected], "unexpected published-version refusal")
                self.assertEqual({path: (self.base / path).read_bytes() for path in PATHS}, before)


if __name__ == "__main__":
    unittest.main()
