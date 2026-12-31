# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: tests/shfmt-version-handoff-integration.py.

Replay the actual shfmt workflow's unchanged-version/handoff shell on local Git
fixtures. Network, upstream assets and Docker are controlled stubs: these tests
validate data boundaries and leases, not candidate execution or real GitHub CI.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/shfmt-update.yml"
VERSION_PATHS = (
    "src/download-video.sh", "src/install-fedora.sh", "test-static.sh", "README.md", "README.fr.md",
    "CHANGELOG.md", "packaging/rpm/yt-dlp-aria2-downloader-gui.spec",
)
SHELL_PATHS = VERSION_PATHS[:3]
PIN_PATH = "scripts/dev-tools/shfmt-pin.env"
CURRENT_PIN = next(line.split("=", 1)[1] for line in (ROOT / PIN_PATH).read_text().splitlines()
                   if line.startswith("SHFMT_VERSION="))
PIN_PARTS = CURRENT_PIN.split(".")
UPSTREAM = ".".join((*PIN_PARTS[:2], str(int(PIN_PARTS[2]) + 1)))
PAYLOAD = b"fixture upstream formatter asset; never executed\n"
ASSET_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def step(name):
    """Extract one literal run block; fail if the workflow changes its structure."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    matches = [index for index, line in enumerate(lines) if line == "      - name: " + name]
    if len(matches) != 1:
        raise AssertionError("expected exactly one workflow step: " + name)
    start = matches[0] + 1
    while start < len(lines) and lines[start] != "        run: |":
        if lines[start].startswith("      - "):
            raise AssertionError("step has no literal shell block: " + name)
        start += 1
    result = []
    for line in lines[start + 1:]:
        if line and not line.startswith("          "):
            break
        result.append(line[10:] if line else "")
    if not result:
        raise AssertionError("empty workflow shell block: " + name)
    return "\n".join(result) + "\n"


@unittest.skipUnless(shutil.which("git"), "Git is unavailable; workflow Git handoff qualification skipped")
class ShfmtVersionHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(
            ["bash", "./scripts/dev-tools/ensure-shfmt.sh"], cwd=ROOT,
            text=True, capture_output=True, timeout=90, check=True,
        )
        cls.formatter = result.stdout.strip()
        if not Path(cls.formatter).is_file():
            raise AssertionError("trusted formatter is unavailable")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shfmt-handoff-test-")
        self.addCleanup(self.temporary.cleanup)
        self.base_dir = Path(self.temporary.name)
        self.seed = self.base_dir / "source"
        self.seed.mkdir()
        self.remote = self.base_dir / "remote.git"
        self.runtime = self.base_dir / "runtime"
        self.runtime.mkdir()
        self.bin = self.base_dir / "bin"
        self.bin.mkdir()
        self.home = self.base_dir / "home"
        self.home.mkdir()
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(LC_ALL="C", HOME=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1",
                        GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_DATE="2026-09-12T00:00:00Z",
                        GIT_COMMITTER_DATE="2026-09-12T00:00:00Z", GH_TOKEN="fictitious-test-token",
                        GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1", SHFMT_VERSION=UPSTREAM,
                        RUNNER_TEMP=str(self.runtime), GITHUB_OUTPUT=str(self.runtime / "output"),
                        GITHUB_STEP_SUMMARY=str(self.runtime / "summary"),
                        MOCK_TOOL_LOG=str(self.runtime / "tools.log"), MOCK_UPSTREAM=UPSTREAM,
                        MOCK_ASSET_SHA=ASSET_SHA, MOCK_ASSET_PAYLOAD=PAYLOAD.decode("ascii"))
        self.env["PATH"] = str(self.bin) + os.pathsep + os.environ["PATH"]
        for relative in (*VERSION_PATHS, PIN_PATH, "scripts/dev-tools/ensure-shfmt.sh", "scripts/check-push-version.py",
                         "scripts/release/update-published-version.py"):
            path = self.seed / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, path)
        inventory = self.seed / "tests/lib/project-files.sh"
        inventory.parent.mkdir(parents=True)
        inventory.write_text("PRODUCTION_SHELL_FILES=(\n" + "\n".join(SHELL_PATHS) +
                             "\n)\nPACKAGING_SHELL_FILES=(\n)\nTEST_SHELL_FILES=(\n)\n"
                             "DEVELOPMENT_SHELL_FILES=(\n)\n", encoding="utf-8")
        prior = self.runtime / "shfmt-prior"
        prior.mkdir()
        shutil.copy2(self.formatter, prior / "shfmt")
        self.install_stubs()
        self.git(self.seed, "init", "--initial-branch=main")
        self.git(self.seed, "config", "user.name", "Test")
        self.git(self.seed, "config", "user.email", "test@example.invalid")
        self.git(self.seed, "add", ".")
        self.git(self.seed, "-c", "core.hooksPath=/dev/null", "commit", "-m", "Fixture base")
        self.git(self.base_dir, "init", "--bare", "--initial-branch=main", str(self.remote))
        self.git(self.seed, "remote", "add", "origin", str(self.remote))
        self.git(self.seed, "push", "origin", "main")
        self.base_sha = self.git(self.seed, "rev-parse", "HEAD").stdout.strip()
        self.env.update(EXPECTED_BASE_SHA=self.base_sha, GITHUB_SHA=self.base_sha)

    def install_stubs(self):
        code = "#!" + sys.executable + "\n" + textwrap.dedent('''
            import os
            from pathlib import Path
            import sys
            name = Path(sys.argv[0]).name
            args = sys.argv[1:]
            with open(os.environ["MOCK_TOOL_LOG"], "a", encoding="utf-8") as log:
                log.write(name + " " + " ".join(args) + "\\n")
            if name == "gh":
                if args[:2] == ["auth", "setup-git"]:
                    raise SystemExit(0)
                endpoint = args[1]
                failure_suffix = os.environ.get("MOCK_GH_FAILURE_SUFFIX")
                if failure_suffix and endpoint.endswith(failure_suffix):
                    print("controlled API failure", file=sys.stderr)
                    raise SystemExit(42)
                if endpoint.endswith("/releases/latest"):
                    print("v" + os.environ["MOCK_UPSTREAM"])
                elif "/git/ref/tags/" in endpoint:
                    print(os.environ.get("MOCK_TAG_TYPE", "tag") + "\\t" +
                          os.environ.get("MOCK_TAG_SHA", "1" * 40))
                elif "/git/tags/" in endpoint:
                    print("v" + os.environ["MOCK_UPSTREAM"] + "\\tcommit\\t" +
                          os.environ.get("MOCK_TAG_VERIFIED", "true") + "\\t" +
                          os.environ.get("MOCK_TAG_REASON", "valid"))
                elif "/releases/tags/" in endpoint:
                    print("sha256:" + os.environ["MOCK_ASSET_SHA"])
                else:
                    raise SystemExit("unexpected gh endpoint")
            elif name == "curl":
                Path(args[args.index("--output") + 1]).write_text(os.environ["MOCK_ASSET_PAYLOAD"])
            elif name == "docker":
                if args[0] == "run" and os.environ.get("MOCK_DOCKER_FAIL"):
                    raise SystemExit(70)
            else:
                raise SystemExit("unexpected stub")
        ''')
        for name in ("gh", "curl", "docker"):
            path = self.bin / name
            path.write_text(code, encoding="utf-8")
            path.chmod(0o755)

    def git(self, cwd, *args, check=True):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, text=True,
                              capture_output=True, timeout=20, check=check)

    def clone(self, name):
        path = self.base_dir / name
        self.git(self.base_dir, "clone", str(self.remote), str(path))
        self.git(path, "config", "user.name", "Test")
        self.git(path, "config", "user.email", "test@example.invalid")
        return path

    def run_step(self, name, cwd, success=True):
        env = dict(self.env, GITHUB_WORKSPACE=str(cwd))
        result = subprocess.run(["bash", "-c", step(name)], cwd=cwd, env=env,
                                text=True, capture_output=True, timeout=35)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, "invalid handoff was accepted")
        return result

    def prepare(self):
        self.run_step("Verify unchanged source version before candidate execution", self.seed)
        outputs = dict(line.split("=", 1) for line in (self.runtime / "output").read_text().splitlines())
        self.env.update(PROJECT_VERSION=outputs["project_version"],
                        EXPECTED_BRANCH_SHA=outputs["previous_branch_sha"],
                        REF_CATALOG_SHA=outputs["ref_catalog_sha"])
        (self.seed / PIN_PATH).write_text(
            "# Managed by .github/workflows/shfmt-update.yml.\n"
            "# Do not change a checksum without changing/reviewing the corresponding asset.\n"
            f"SHFMT_VERSION={UPSTREAM}\nSHFMT_LINUX_AMD64_SHA256={ASSET_SHA}\n", encoding="utf-8")
        subprocess.run([self.formatter, "-w", "-i", "4", "-ci", "-bn", "--", *SHELL_PATHS],
                       cwd=self.seed, check=True, capture_output=True, timeout=20)

    def candidate_handoff(self):
        self.run_step("Build data-only shfmt handoff", self.seed)
        shutil.copytree(self.runtime / "shfmt-update-handoff", self.runtime / "shfmt-candidate-handoff")

    def verify(self, success=True):
        self.candidate_handoff()
        verifier = self.clone("verifier")
        return self.run_step("Verify unchanged source version, formatter semantics and upstream provenance",
                             verifier, success=success)

    def publish_checkout(self, *, refusal=None):
        handoff = self.runtime / "shfmt-update-handoff"
        shutil.rmtree(handoff)
        shutil.copytree(self.runtime / "shfmt-verified-handoff", handoff)
        publisher = self.clone("publisher")
        result = self.run_step("Verify base and apply allowlisted patch", publisher, success=refusal is None)
        if refusal is not None:
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn(f"Error: {refusal}", result.stderr.splitlines())
        return publisher

    def test_prior_resolver_build_receives_only_immutable_x86_64_inputs(self):
        name = "Resolve the prior formatter from the immutable Fedora base"
        # Leave dirty working copies: the build must consume immutable Git objects.
        inputs = ("shfmt-pin.env", "ensure-shfmt.sh")
        files = {item: self.git(self.seed, "show", "HEAD:scripts/dev-tools/" + item).stdout for item in inputs}
        for item in inputs:
            (self.seed / "scripts/dev-tools" / item).write_text("untrusted workspace bytes")
        shim = self.bin / "docker"
        shim.write_text("#!/usr/bin/env bash\nset -euo pipefail\n"
                        '[[ $1 == build && $2 == --output && $3 == "type=local,dest=${RUNNER_TEMP}/shfmt-prior" && $# == 4 ]]\n'
                        'cp -a -- "$4" "${RUNNER_TEMP}/observed-context"\n')
        # The fixture normally provides the already resolved prior formatter.
        shutil.rmtree(self.runtime / "shfmt-prior")
        self.run_step(name, self.seed)
        observed = self.runtime / "observed-context"
        self.assertEqual({p.name for p in observed.iterdir()}, {*inputs, "Dockerfile"})
        for item in inputs:
            self.assertEqual((observed / item).read_text(), files[item])
        recipe = (observed / "Dockerfile").read_text()
        self.assertIn("FROM registry.fedoraproject.org/fedora:45@sha256:89fe812033e4b10bb8b05bd573fce914e7a11c2337772ede441c9382f874717b AS prior", recipe)
        self.assertIn("RUN prior=$(bash /resolver/ensure-shfmt.sh)", recipe)
        self.assertIn("COPY --from=prior /prior-shfmt /shfmt", recipe)

    def test_unchanged_published_version_handoff_and_actual_local_branch_push(self):
        originals = {path: (self.seed / path).read_bytes() for path in VERSION_PATHS}
        source = originals["src/download-video.sh"].decode("utf-8")
        version = next(line.split("=", 1)[1].strip("\"'") for line in source.splitlines()
                       if line.startswith("readonly VERSION="))
        self.git(self.seed, "tag", "v" + version)
        self.git(self.seed, "push", "origin", "refs/tags/v" + version)
        self.prepare()
        self.assertEqual(self.env["PROJECT_VERSION"], version)
        self.verify()
        publisher = self.publish_checkout()
        for path, original in originals.items():
            self.assertEqual((publisher / path).read_bytes(), original, path)
        self.run_step("Create or update reviewed shfmt branch", publisher)
        target = self.git(self.seed, "ls-remote", "--heads", "origin", f"refs/heads/automation/shfmt-v{UPSTREAM}")
        self.assertIn(self.git(publisher, "rev-parse", "HEAD").stdout.strip(), target.stdout)
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin", "refs/heads/main").stdout.split()[0],
                         self.base_sha)

    def assert_diff_failures_stop_publication(self, publisher):
        self.env.update(TEST_REAL_GIT=shutil.which("git"), TEST_PIN_PATH=PIN_PATH)
        wrapper = self.bin / "git"
        wrapper.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ $* == "$TEST_DIFF" ]]; then\n'
            '    [[ $2 != --name-only ]] || echo "$TEST_PIN_PATH"\n'
            '    echo "controlled diff failure" >&2\n'
            '    exit 128\n'
            'fi\n'
            'case " $* " in *" commit "*|*" push "*) exit 99;; esac\n'
            'exec "$TEST_REAL_GIT" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
        for name, command in (("partial", "diff --name-only --no-renames"), ("index", "diff --cached --quiet")):
            with self.subTest(command=command):
                checkout = self.base_dir / name
                shutil.copytree(publisher, checkout)
                self.env["TEST_DIFF"] = command
                result = self.run_step("Create or update reviewed shfmt branch", checkout, success=False)
                self.assertEqual(result.returncode, 128, result.stderr)
                self.assertIn("controlled diff failure", result.stderr.splitlines())
                self.assertEqual(self.git(checkout, "rev-parse", "HEAD").stdout.strip(), self.base_sha)
        wrapper.unlink()

    def test_publication_commits_every_validated_path(self):
        self.prepare()
        reformatted = next(path for path in SHELL_PATHS if path.endswith("install-fedora.sh"))
        source = self.seed / reformatted
        text = source.read_text(encoding="utf-8")
        self.assertEqual(text.count("\numask 022\n"), 1)
        source.write_text(text.replace("\numask 022\n", "\numask  022\n"), encoding="utf-8")
        self.verify()
        publisher = self.publish_checkout()
        self.assert_diff_failures_stop_publication(publisher)
        self.run_step("Create or update reviewed shfmt branch", publisher)
        committed = self.git(publisher, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout
        self.assertEqual(committed.splitlines(), sorted((PIN_PATH, reformatted)))
        self.assertEqual(self.git(publisher, "status", "--short").stdout, "")

    def test_candidate_runtime_change_is_rejected_before_mock_docker(self):
        self.prepare()
        with (self.seed / "src/download-video.sh").open("a") as output:
            output.write("\nprintf 'unauthorized runtime change'\n")
        result = self.verify(success=False)
        self.assertIn("canonical shell semantics/content", result.stderr)
        self.assertFalse((self.runtime / "tools.log").exists())

    def test_candidate_readme_extra_change_is_rejected(self):
        self.prepare()
        with (self.seed / "README.md").open("a") as output:
            output.write("\nUnapproved prose.\n")
        self.assertIn("outside the trusted allowlist", self.verify(success=False).stderr)

    def test_candidate_rpm_version_change_is_rejected(self):
        self.prepare()
        path = self.seed / VERSION_PATHS[-1]
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("- " + self.env["PROJECT_VERSION"] + "-1\n",
                                     "- 999.0.0-1\n", 1), encoding="utf-8")
        self.assertIn("outside the trusted allowlist", self.verify(success=False).stderr)

    def test_candidate_source_version_change_is_rejected(self):
        self.prepare()
        path = self.seed / "src/download-video.sh"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(self.env["PROJECT_VERSION"], "999.0.0", 1), encoding="utf-8")
        self.assertIn("canonical shell semantics/content", self.verify(success=False).stderr)
        self.assertFalse((self.runtime / "tools.log").exists())

    def test_dirty_verifier_checkout_cannot_redefine_the_base(self):
        self.prepare()
        self.candidate_handoff()
        verifier = self.clone("verifier")
        with (verifier / "src/download-video.sh").open("a") as output:
            output.write("\nprintf 'unapproved baseline change'\n")
        trace = self.runtime / "dirty-verifier-git-events"
        self.env["GIT_TRACE2_EVENT"] = str(trace)
        result = self.run_step("Verify unchanged source version, formatter semantics and upstream provenance",
                               verifier, success=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(trace.is_file(), "the verifier never ran Git")
        events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        starts = [event for event in events if event["event"] == "start"]
        self.assertTrue(starts, "the verifier did not record any Git invocation")
        self.assertEqual(starts[-1]["argv"][1:], ["diff", "--quiet"])
        session = starts[-1]["sid"]
        self.assertEqual([event["code"] for event in events
                          if event["event"] == "exit" and event["sid"] == session], [1])
        self.assertFalse((self.runtime / "tools.log").exists())

    def test_failed_isolated_validation_produces_no_verified_patch(self):
        self.prepare()
        self.env["MOCK_DOCKER_FAIL"] = "1"
        self.assertEqual(self.verify(success=False).returncode, 70)
        self.assertFalse((self.runtime / "shfmt-verified-handoff/shfmt-update.patch").exists())

    def test_publisher_rejects_missing_manifest_entry(self):
        self.prepare()
        self.verify()
        manifest = self.runtime / "shfmt-verified-handoff/shfmt-tested-tree.sha256"
        manifest.write_text("\n".join(manifest.read_text().splitlines()[1:]) + "\n", encoding="utf-8")
        self.publish_checkout(refusal="tested-tree manifest does not cover every allowed path")

    def test_publisher_rejects_wrong_project_version(self):
        self.prepare()
        self.verify()
        self.env["PROJECT_VERSION"] = "999.0.0"
        self.publish_checkout(refusal="project version differs from the immutable base")

    def test_publisher_rejects_changed_bytes_with_unchanged_version_and_complete_manifest(self):
        self.prepare()
        self.verify()
        path = self.seed / "src/download-video.sh"
        with path.open("a") as output:
            output.write("\nprintf 'unverified runtime change'\n")
        handoff = self.runtime / "shfmt-verified-handoff"
        # Rehash the patch, but retain the complete manifest of the bytes that
        # actually passed verification. Neither inventory nor version rejects it.
        manifest = (handoff / "shfmt-tested-tree.sha256").read_bytes()
        patch = self.git(self.seed, "diff", "--binary").stdout.encode("utf-8")
        (handoff / "shfmt-update.patch").write_bytes(patch)
        (handoff / "shfmt-update.patch.sha256").write_text(
            hashlib.sha256(patch).hexdigest() + "  shfmt-update.patch\n", encoding="utf-8")
        publication_input = self.runtime / "shfmt-update-handoff"
        shutil.rmtree(publication_input)
        shutil.copytree(handoff, publication_input)
        publisher = self.clone("publisher")
        result = self.run_step("Verify base and apply allowlisted patch", publisher, success=False)
        self.assertIn("shfmt-update.patch: OK", result.stdout)
        self.assertIn("src/download-video.sh: FAILED", result.stdout)
        self.assertIn("computed checksum did NOT match", result.stderr)
        self.assertEqual((handoff / "shfmt-tested-tree.sha256").read_bytes(), manifest)
        self.assertEqual(self.git(publisher, "rev-parse", "HEAD").stdout.strip(), self.base_sha)
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin",
                                 f"refs/heads/automation/shfmt-v{UPSTREAM}").stdout, "")

    def test_publisher_rejects_version_change_even_with_matching_tested_digests(self):
        self.prepare()
        self.verify()
        path = self.seed / "src/download-video.sh"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(self.env["PROJECT_VERSION"], "999.0.0", 1), encoding="utf-8")
        handoff = self.runtime / "shfmt-verified-handoff"
        patch = self.git(self.seed, "diff", "--binary").stdout.encode("utf-8")
        (handoff / "shfmt-update.patch").write_bytes(patch)
        (handoff / "shfmt-update.patch.sha256").write_text(
            hashlib.sha256(patch).hexdigest() + "  shfmt-update.patch\n", encoding="utf-8")
        (handoff / "shfmt-tested-tree.sha256").write_text("".join(
            hashlib.sha256((self.seed / path).read_bytes()).hexdigest() + "  " + path + "\n"
            for path in (PIN_PATH, *SHELL_PATHS)), encoding="utf-8")
        self.publish_checkout(refusal="candidate source-version declarations disagree")

    def test_changed_remote_catalogue_is_rejected_before_push(self):
        self.prepare()
        self.verify()
        publisher = self.publish_checkout()
        self.git(self.seed, "tag", "v999.0.0")
        self.git(self.seed, "push", "origin", "refs/tags/v999.0.0")
        result = self.run_step("Create or update reviewed shfmt branch", publisher, success=False)
        self.assertEqual(result.returncode, 75)
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin",
                                 f"refs/heads/automation/shfmt-v{UPSTREAM}").stdout, "")

    def test_branch_created_before_preparation_is_preserved(self):
        branch = f"refs/heads/automation/shfmt-v{UPSTREAM}"
        self.git(self.seed, "push", "origin", f"HEAD:{branch}")
        result = self.run_step("Verify unchanged source version before candidate execution",
                               self.seed, success=False)
        self.assertIn("stale or invalid", result.stderr)
        self.assertEqual(self.git(self.seed, "diff", "--name-only").stdout, "")
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin", branch).stdout.split()[0],
                         self.base_sha)

    def test_branch_created_after_last_catalogue_read_is_preserved_by_real_lease(self):
        self.prepare()
        self.verify()
        publisher = self.publish_checkout()
        real_git = shutil.which("git")
        self.env.update(TEST_REAL_GIT=real_git, TEST_BARE_REMOTE=str(self.remote),
                        TEST_RACING_BRANCH=f"refs/heads/automation/shfmt-v{UPSTREAM}")
        wrapper = self.bin / "git"
        wrapper.write_text("#!" + sys.executable + "\n" + textwrap.dedent('''
            import os
            import subprocess
            import sys
            real = os.environ["TEST_REAL_GIT"]
            if sys.argv[1] == "push":
                subprocess.run([real, "--git-dir", os.environ["TEST_BARE_REMOTE"], "update-ref",
                                os.environ["TEST_RACING_BRANCH"], os.environ["EXPECTED_BASE_SHA"]], check=True)
            os.execv(real, [real, *sys.argv[1:]])
        '''), encoding="utf-8")
        wrapper.chmod(0o755)
        result = self.run_step("Create or update reviewed shfmt branch", publisher, success=False)
        self.assertIn("stale info", result.stderr)
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin",
                                 self.env["TEST_RACING_BRANCH"]).stdout.split()[0], self.base_sha)

    def test_current_upstream_pin_is_noop(self):
        current = next(line.split("=", 1)[1] for line in (self.seed / PIN_PATH).read_text().splitlines()
                       if line.startswith("SHFMT_VERSION="))
        self.env["MOCK_UPSTREAM"] = current
        self.run_step("Detect latest stable shfmt release", self.seed)
        self.assertEqual((self.runtime / "output").read_text(), "update=false\n")
        self.assertEqual(self.git(self.seed, "diff", "--name-only").stdout, "")

    def test_unrelated_numeric_release_tag_does_not_bump_automation(self):
        self.git(self.seed, "tag", "v999.2.8")
        self.git(self.seed, "push", "origin", "refs/tags/v999.2.8")
        self.prepare()
        self.assertNotEqual(self.env["PROJECT_VERSION"], "999.2.9")
        self.assertEqual(self.git(self.seed, "diff", "--name-only").stdout.splitlines(), [PIN_PATH])
        self.verify()
        self.publish_checkout()

    def test_existing_same_base_candidate_is_noop_without_another_commit(self):
        self.prepare()
        self.git(self.seed, "add", ".")
        self.git(self.seed, "-c", "core.hooksPath=/dev/null", "commit", "-m", "Existing candidate")
        branch = f"automation/shfmt-v{UPSTREAM}"
        self.git(self.seed, "push", "origin", f"HEAD:refs/heads/{branch}")
        before = self.git(self.seed, "ls-remote", "--heads", "origin", f"refs/heads/{branch}").stdout
        checkout = self.clone("detect")
        (self.runtime / "output").write_text("")
        result = self.run_step("Detect latest stable shfmt release", checkout)
        self.assertIn("review it without another push", result.stdout)
        self.assertEqual((self.runtime / "output").read_text(), "update=false\n")
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin", f"refs/heads/{branch}").stdout,
                         before)

    def test_existing_divergent_branch_is_preserved(self):
        self.prepare()
        self.git(self.seed, "add", ".")
        self.git(self.seed, "-c", "core.hooksPath=/dev/null", "commit", "-m", "Existing candidate")
        self.git(self.seed, "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-m", "Human work")
        branch = f"automation/shfmt-v{UPSTREAM}"
        self.git(self.seed, "push", "origin", f"HEAD:refs/heads/{branch}")
        before = self.git(self.seed, "ls-remote", "--heads", "origin", f"refs/heads/{branch}").stdout
        checkout = self.clone("detect")
        result = self.run_step("Detect latest stable shfmt release", checkout, success=False)
        self.assertIn("preserve and review", result.stderr)
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin", f"refs/heads/{branch}").stdout,
                         before)

    def test_absent_candidate_detects_update_without_mutating_the_checkout(self):
        result = self.run_step("Detect latest stable shfmt release", self.seed)
        self.assertIn("Latest shfmt:", result.stdout)
        self.assertEqual((self.runtime / "output").read_text(),
                         f"update=true\nlatest={UPSTREAM}\n")
        self.assertEqual(self.git(self.seed, "diff", "--name-only").stdout, "")
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin",
                                 f"refs/heads/automation/shfmt-v{UPSTREAM}").stdout, "")
        self.assertNotIn("docker ", (self.runtime / "tools.log").read_text())

    def test_older_upstream_is_noop_without_a_downgrade(self):
        self.env["MOCK_UPSTREAM"] = "0.0.1"
        result = self.run_step("Detect latest stable shfmt release", self.seed)
        self.assertIn("refusing downgrade", result.stdout)
        self.assertEqual((self.runtime / "output").read_text(), "update=false\n")
        self.assertEqual(self.git(self.seed, "diff", "--name-only").stdout, "")

    def test_invalid_current_pin_cannot_become_a_noop(self):
        self.env["MOCK_UPSTREAM"] = CURRENT_PIN
        pin = self.seed / PIN_PATH
        original = pin.read_text(encoding="utf-8")
        current = f"SHFMT_VERSION={CURRENT_PIN}"
        for entry in ("", "SHFMT_VERSION", "SHFMT_VERSION=", "SHFMT_VERSION=invalid",
                      current + "=", current + "=extra", current + "\nSHFMT_VERSION",
                      current + "\nSHFMT_VERSION=", current + "\n" + current):
            with self.subTest(entry=entry):
                pin.write_text(original.replace(current, entry, 1), encoding="utf-8")
                result = self.run_step("Detect latest stable shfmt release", self.seed, success=False)
                self.assertEqual(result.returncode, 65)
                self.assertIn("invalid current shfmt pin", result.stderr)
                self.assertFalse((self.runtime / "output").exists())

    def test_api_failure_cannot_become_a_current_pin_noop(self):
        self.env["MOCK_UPSTREAM"] = CURRENT_PIN
        for suffix in ("/releases/latest", f"/git/ref/tags/v{CURRENT_PIN}",
                       "/git/tags/" + "1" * 40):
            with self.subTest(endpoint=suffix):
                self.env["MOCK_GH_FAILURE_SUFFIX"] = suffix
                result = self.run_step("Detect latest stable shfmt release", self.seed, success=False)
                self.assertEqual(result.returncode, 42)
                self.assertIn("controlled API failure", result.stderr)
                self.assertFalse((self.runtime / "output").exists())
        self.assertEqual(self.git(self.seed, "diff", "--name-only").stdout, "")

    def test_malformed_upstream_release_tag_is_rejected(self):
        for upstream in ("", "not-a-version", "3.14.1\n3.14.2"):
            with self.subTest(upstream=upstream):
                self.env["MOCK_UPSTREAM"] = upstream
                result = self.run_step("Detect latest stable shfmt release", self.seed, success=False)
                self.assertEqual(result.returncode, 65)
                self.assertIn("unexpected upstream shfmt release tag", result.stderr)
                self.assertFalse((self.runtime / "output").exists())

    def test_invalid_tag_identity_is_rejected_even_when_the_pin_is_current(self):
        self.env["MOCK_UPSTREAM"] = CURRENT_PIN
        variants = ({"MOCK_TAG_TYPE": "commit"}, {"MOCK_TAG_SHA": "not-an-object"},
                    {"MOCK_TAG_VERIFIED": "false"}, {"MOCK_TAG_REASON": "unknown_key"})
        for variant in variants:
            with self.subTest(variant=variant):
                self.env.update(variant)
                result = self.run_step("Detect latest stable shfmt release", self.seed, success=False)
                self.assertEqual(result.returncode, 65)
                self.assertFalse((self.runtime / "output").exists())
                for key in variant:
                    self.env.pop(key)

    def test_malformed_asset_digest_is_rejected_before_download(self):
        original = (self.seed / PIN_PATH).read_bytes()
        self.env["MOCK_ASSET_SHA"] = "not-a-digest"
        result = self.run_step("Update pin and checksums", self.seed, success=False)
        self.assertEqual(result.returncode, 65)
        self.assertIn("missing or invalid GitHub release digest", result.stderr)
        self.assertNotIn("curl ", (self.runtime / "tools.log").read_text())
        self.assertEqual((self.seed / PIN_PATH).read_bytes(), original)
        self.assertFalse((self.runtime / "shfmt-candidate-binary").exists())

    def test_download_checksum_mismatch_preserves_the_pin(self):
        original = (self.seed / PIN_PATH).read_bytes()
        self.env["MOCK_ASSET_PAYLOAD"] = "different formatter bytes\n"
        result = self.run_step("Update pin and checksums", self.seed, success=False)
        self.assertEqual(result.returncode, 65)
        self.assertIn("downloaded shfmt digest mismatch", result.stderr)
        self.assertEqual((self.seed / PIN_PATH).read_bytes(), original)
        self.assertFalse((self.runtime / "shfmt-candidate-binary").exists())
        self.assertNotIn("docker ", (self.runtime / "tools.log").read_text())

    def test_verifier_independently_rejects_a_changed_upstream_digest(self):
        self.prepare()
        self.env["MOCK_ASSET_SHA"] = "0" * 64
        result = self.verify(success=False)
        self.assertEqual(result.returncode, 65)
        self.assertIn("candidate pin does not match GitHub release digest", result.stderr)
        self.assertNotIn("docker ", (self.runtime / "tools.log").read_text())
        self.assertFalse((self.runtime / "shfmt-verified-handoff/shfmt-update.patch").exists())

    def test_current_pin_noop_preserves_an_existing_historical_branch(self):
        branch = f"refs/heads/automation/shfmt-v{CURRENT_PIN}"
        self.git(self.seed, "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-m", "Historical base")
        self.git(self.seed, "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-m", "Historical work")
        self.git(self.seed, "push", "origin", f"HEAD:{branch}")
        before = self.git(self.seed, "ls-remote", "--heads", "origin", branch).stdout
        checkout = self.clone("detect")
        self.env["MOCK_UPSTREAM"] = CURRENT_PIN
        self.run_step("Detect latest stable shfmt release", checkout)
        self.assertEqual((self.runtime / "output").read_text(), "update=false\n")
        self.assertEqual(self.git(checkout, "diff", "--name-only").stdout, "")
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin", branch).stdout, before)

    def test_same_base_foreign_work_is_preserved_for_review_without_republication(self):
        self.prepare()
        with (self.seed / "README.md").open("a") as output:
            output.write("\nPreserved human documentation change.\n")
        self.git(self.seed, "add", ".")
        self.git(self.seed, "-c", "core.hooksPath=/dev/null", "commit", "-m", "Candidate with human prose")
        branch = f"refs/heads/automation/shfmt-v{UPSTREAM}"
        self.git(self.seed, "push", "origin", f"HEAD:{branch}")
        before = self.git(self.seed, "ls-remote", "--heads", "origin", branch).stdout
        checkout = self.clone("detect")
        (self.runtime / "output").write_text("")
        result = self.run_step("Detect latest stable shfmt release", checkout)
        self.assertIn("review it without another push", result.stdout)
        self.assertEqual((self.runtime / "output").read_text(), "update=false\n")
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin", branch).stdout, before)
        self.assertNotIn("docker ", (self.runtime / "tools.log").read_text())
        self.assertFalse((self.runtime / "shfmt-verified-handoff").exists())

    def advance_remote_main(self):
        mover = self.clone("main-mover")
        self.git(mover, "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-m", "Concurrent main work")
        self.git(mover, "push", "origin", "HEAD:refs/heads/main")
        return self.git(mover, "rev-parse", "HEAD").stdout.strip()

    def test_main_change_before_preparation_is_rejected(self):
        advanced = self.advance_remote_main()
        result = self.run_step("Verify unchanged source version before candidate execution",
                               self.seed, success=False)
        self.assertIn("stale or invalid shfmt source-version baseline", result.stderr)
        self.assertEqual(self.git(self.seed, "diff", "--name-only").stdout, "")
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin",
                                 "refs/heads/main").stdout.split()[0], advanced)

    def test_main_change_before_verification_is_rejected(self):
        self.prepare()
        self.candidate_handoff()
        verifier = self.clone("verifier")
        self.advance_remote_main()
        result = self.run_step("Verify unchanged source version, formatter semantics and upstream provenance",
                               verifier, success=False)
        self.assertEqual(result.returncode, 75)
        self.assertIn("refusing stale shfmt candidate", result.stderr)
        self.assertFalse((self.runtime / "tools.log").exists())
        self.assertFalse((self.runtime / "shfmt-verified-handoff").exists())

    def test_main_change_before_publisher_application_is_rejected(self):
        self.prepare()
        self.verify()
        handoff = self.runtime / "shfmt-update-handoff"
        shutil.rmtree(handoff)
        shutil.copytree(self.runtime / "shfmt-verified-handoff", handoff)
        publisher = self.clone("publisher")
        self.advance_remote_main()
        result = self.run_step("Verify base and apply allowlisted patch", publisher, success=False)
        self.assertEqual(result.returncode, 75)
        self.assertIn("refusing stale shfmt handoff", result.stderr)
        self.assertEqual(self.git(publisher, "diff", "--name-only").stdout, "")
        self.assertEqual(self.git(self.seed, "ls-remote", "--heads", "origin",
                                 f"refs/heads/automation/shfmt-v{UPSTREAM}").stdout, "")


if __name__ == "__main__":
    unittest.main()
