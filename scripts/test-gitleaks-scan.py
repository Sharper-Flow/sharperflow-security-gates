#!/usr/bin/env python3
"""Exercise the real pinned scanner on disposable histories and wrapper failures."""

import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

import yaml


SCRIPT = Path(__file__).resolve().with_name("gitleaks-scan.sh")
IMAGE = "zricethezav/gitleaks:v8.30.0"


class GitleaksScanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gitleaks-test-")
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / "repo"
        self.repo.mkdir()
        self.env = os.environ | {
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            "GITLEAKS_IMAGE": IMAGE,
            "GITLEAKS_CONFIG": "",
            "MODE": "full",
            "BASE": "",
            "HEAD": "",
        }
        self.git("init", "-q", "-b", "main")
        self.root = self.commit("root", "base.txt")
        self.main = self.commit("main", "main.txt")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], env=self.env, text=True
        ).strip()

    def commit(self, message, name=None, content=None):
        if name:
            (self.repo / name).write_text(content or f"{message}\n")
            self.git("add", name)
        self.git("commit", "-qm", message, "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def scan(self, status, count=None, **env):
        result = subprocess.run(
            ["bash", str(SCRIPT)], cwd=self.repo, env=self.env | env,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
        )
        self.assertEqual(result.returncode, status, result.stdout)
        if count is not None:
            self.assertIn(f"{count} commits scanned", result.stdout, result.stdout)
            self.assertNotIn("::error::", result.stdout, result.stdout)
        return result.stdout

    def off_head_history(self):
        self.git("checkout", "-qb", "unmerged")
        self.commit("branch", "branch.txt")
        self.git("checkout", "-q", "main")
        self.git("checkout", "-qb", "tag-only")
        self.commit("tag", "tag.txt")
        self.git("tag", "kept")
        self.git("checkout", "-q", "main")
        self.git("branch", "-D", "tag-only")
        self.commit("empty")
        self.git("checkout", "-qb", "merged")
        self.commit("merged", "merged.txt")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "merged", "-m", "merge")

    def test_full_counts_branch_tag_merge_and_empty_history(self):
        self.off_head_history()
        self.scan(0, count=5)

    def test_packaged_checkout_does_not_change_gitleaks_population(self):
        nested = self.repo / ".sharperflow-security-gates"
        nested.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(nested)],
                       env=self.env, check=True)
        token = "ghp_" + "R9aLq3XzV7mK2pT8wN4yB6cD1fH5jS0uE3gA"
        (nested / "fixture.txt").write_text(f'token = "{token}"\n')
        subprocess.run(["git", "-C", str(nested), "add", "fixture.txt"],
                       env=self.env, check=True)
        subprocess.run(["git", "-C", str(nested), "commit", "-qm", "nested"],
                       env=self.env, check=True)
        self.scan(0, count=2)
        self.scan(0, count=1, MODE="diff", BASE=self.root, HEAD=self.main)

    def test_composite_runs_real_scripts_for_clean_secret_and_empty_diffs(self):
        action_path = SCRIPT.parent.parent / ".github" / "actions" / "gitleaks"
        action = yaml.safe_load((action_path / "action.yml").read_text())
        inputs = {name: spec.get("default", "") for name, spec in action["inputs"].items()}
        self.assertEqual(inputs["scan-mode"], "auto")
        outputs = {}

        def run_composite(merge_sha=None):
            outputs.clear()
            log = ""
            for step in action["runs"]["steps"]:
                self.assertEqual(step["working-directory"], "${{ github.workspace }}")
                output_file = Path(self.temp.name) / "action-output"
                output_file.write_text("")
                env = self.env | {
                    "GITHUB_ACTION_PATH": str(action_path),
                    "GITHUB_WORKSPACE": str(self.repo),
                    "GITHUB_OUTPUT": str(output_file),
                    "GITHUB_EVENT_NAME": "pull_request",
                }
                for key, value in step.get("env", {}).items():
                    expression = value.removeprefix("${{").removesuffix("}}").strip()
                    if expression == "github.sha":
                        env[key] = merge_sha or self.git("rev-parse", "HEAD")
                    elif expression.startswith("inputs."):
                        env[key] = str(inputs[expression.removeprefix("inputs.")])
                    else:
                        self.assertTrue(expression.startswith("steps.scan-range.outputs."))
                        env[key] = outputs[expression.removeprefix("steps.scan-range.outputs.")]
                result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]],
                                        cwd=self.repo, env=env, capture_output=True, text=True)
                if result.returncode:
                    return result.returncode, log + result.stdout + result.stderr
                log += result.stdout + result.stderr
                outputs.update(line.split("=", 1) for line in output_file.read_text().splitlines())
            return 0, log

        def merge_change(branch, content=None):
            self.git("checkout", "-qb", branch)
            self.commit(branch, f"{branch}.txt" if content is not None else None, content)
            self.git("checkout", "-q", "main")
            self.git("merge", "-q", "--no-ff", branch, "-m", f"merge {branch}")

        merge_change("clean", "clean\n")
        status, output = run_composite()
        self.assertEqual(status, 0, output)
        token = "ghp_" + "R9aLq3XzV7mK2pT8wN4yB6cD1fH5jS0uE3gA"
        merge_change("secret", f'token = "{token}"\n')
        status, output = run_composite()
        self.assertEqual(status, 1, output)
        self.assertIn("leaks found", output)
        self.assertNotIn(token, output)
        merge_change("empty")
        status, output = run_composite()
        self.assertEqual(status, 1, output)
        self.assertIn("has no scannable commits", output)
        # HEAD is a merge, but not this pull request's merge commit.
        status, output = run_composite(merge_sha=self.root)
        self.assertEqual(status, 1, output)
        self.assertIn("running a full scan", output)
        self.assertIn("leaks found", output)

    def resolve_merge_group(self, base, event_sha):
        """Run the composite's own range step for a merge_group event."""
        action_path = SCRIPT.parent.parent / ".github" / "actions" / "gitleaks"
        step = yaml.safe_load((action_path / "action.yml").read_text())["runs"]["steps"][0]
        values = {"${{ inputs.scan-mode }}": "auto", "${{ github.sha }}": event_sha}
        event = Path(self.temp.name) / "event.json"
        event.write_text(json.dumps({"merge_group": {"base_sha": base}}))
        output = Path(self.temp.name) / "range-output"
        output.write_text("")
        env = self.env | {key: values[value] for key, value in step["env"].items()} | {
            "GITHUB_ACTION_PATH": str(action_path),
            "GITHUB_EVENT_NAME": "merge_group",
            "GITHUB_EVENT_PATH": str(event),
            "GITHUB_OUTPUT": str(output),
        }
        subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]],
                       cwd=self.repo, env=env, check=True, capture_output=True)
        return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_merge_group_with_event_commit_checked_out_scans_diff(self):
        self.assertEqual(self.resolve_merge_group(self.root, self.main),
                         {"mode": "diff", "base": self.root, "head": self.main})

    def test_merge_group_with_unrelated_ref_checked_out_scans_full(self):
        self.git("checkout", "-qb", "unrelated", self.root)
        self.commit("unrelated", "unrelated.txt")
        self.assertEqual(self.resolve_merge_group(self.root, self.main),
                         {"mode": "full", "base": "", "head": ""})

    def test_shallow_checkout_fails_closed(self):
        shallow = Path(self.temp.name) / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{self.repo}", str(shallow)],
                       env=self.env, check=True)
        self.repo = shallow
        self.assertIn("needs full history", self.scan(1))
        head = self.git("rev-parse", "HEAD")
        self.assertIn("needs full history", self.scan(1, MODE="diff", BASE=head, HEAD=head))

    def assert_change_counts(self, full, diff=None):
        self.git("add", "-A")
        changed = self.commit("change")
        self.scan(0, count=2 + full)
        diff = full if diff is None else diff
        if diff:
            self.scan(0, count=diff, MODE="diff", BASE=self.main, HEAD=changed)
        else:
            self.assertIn("has no scannable commits", self.scan(
                1, MODE="diff", BASE=self.main, HEAD=changed,
            ))

    def test_deleted_file_has_no_fragment(self):
        self.git("rm", "main.txt")
        self.assert_change_counts(0)

    def test_pure_rename_has_no_fragment(self):
        self.git("mv", "main.txt", "renamed.txt")
        self.assert_change_counts(0)

    def test_added_empty_file_has_no_fragment(self):
        (self.repo / "empty.txt").touch()
        self.assert_change_counts(0)

    def test_binary_file_has_no_fragment(self):
        (self.repo / "binary.dat").write_bytes(b"\x00\x01\x02fixture\n")
        self.assert_change_counts(0)

    def test_modified_binary_file_has_no_fragment(self):
        binary = self.repo / "binary.dat"
        binary.write_bytes(b"\x00first\n")
        self.git("add", "-A")
        before = self.commit("binary")
        binary.write_bytes(b"\x00second\n")
        self.git("add", "-A")
        changed = self.commit("modified binary")
        self.scan(0, count=2)
        self.assertIn("has no scannable commits", self.scan(
            1, MODE="diff", BASE=before, HEAD=changed,
        ))

    def test_forced_text_binary_bytes_yield_text_fragment(self):
        self.commit("attributes", ".gitattributes", "*.dat diff\n")
        before = self.git("rev-parse", "HEAD")
        (self.repo / "binary.dat").write_bytes(b"\x00fixture\n")
        self.git("add", "-A")
        changed = self.commit("forced text")
        self.scan(0, count=4)
        self.scan(0, count=1, MODE="diff", BASE=before, HEAD=changed)

    def test_binary_archive_has_no_fragment_with_default_depth(self):
        with zipfile.ZipFile(self.repo / "fixture.zip", "w") as archive:
            archive.writestr("clean.txt", "fixture\n")
        self.assert_change_counts(0)

    def test_mode_only_change_has_no_fragment(self):
        (self.repo / "main.txt").chmod(0o755)
        self.assert_change_counts(0)

    def test_type_change_uses_full_filter_but_diff_yields_new_text(self):
        (self.repo / "main.txt").unlink()
        (self.repo / "main.txt").symlink_to("base.txt")
        self.assert_change_counts(0, diff=1)

    def test_symlink_to_empty_file_has_no_surviving_hunk(self):
        link = self.repo / "link"
        link.symlink_to("base.txt")
        self.git("add", "-A")
        before = self.commit("symlink")
        link.unlink()
        link.touch()
        self.git("add", "-A")
        changed = self.commit("empty regular file")
        self.scan(0, count=3)
        self.assertIn("has no scannable commits", self.scan(
            1, MODE="diff", BASE=before, HEAD=changed,
        ))

    def test_removal_only_surviving_file_still_yields_fragment(self):
        (self.repo / "main.txt").write_text("")
        self.assert_change_counts(1)

    def test_mixed_changes_count_commit_once(self):
        self.git("rm", "main.txt")
        self.git("mv", "base.txt", "renamed.txt")
        (self.repo / "empty.txt").touch()
        (self.repo / "binary.dat").write_bytes(b"\x00fixture\n")
        (self.repo / "first.txt").write_text("first\n")
        (self.repo / "second.txt").write_text("second\n")
        self.assert_change_counts(1)

    def test_rename_with_removals_and_quoted_path_yields_fragment(self):
        self.main = self.commit("lines", "lines.txt", "one\ntwo\nthree\nfour\n")
        self.git("mv", "lines.txt", "tab\tand\nnewline.txt")
        (self.repo / "tab\tand\nnewline.txt").write_text("one\ntwo\nthree\n")
        self.git("add", "-A")
        changed = self.commit("rename with removal")
        self.scan(0, count=4)
        self.scan(0, count=1, MODE="diff", BASE=self.main, HEAD=changed)

    def test_off_head_secret_fails_full_but_not_clean_diff(self):
        self.off_head_history()
        self.git("checkout", "-q", "unmerged")
        # Fabricated fixture, not a credential; assemble outside repository source.
        token = "ghp_" + "R9aLq3XzV7mK2pT8wN4yB6cD1fH5jS0uE3gA"
        self.commit("synthetic secret", "secret.txt", f'token = "{token}"\n')
        secret_head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        output = self.scan(1, count=6)
        self.assertIn("leaks found", output)
        self.assertNotIn(token, output)
        self.scan(0, count=1, MODE="diff", BASE=self.root, HEAD=self.main)
        self.scan(1, count=2, MODE="diff", BASE=self.main, HEAD=secret_head)

    def test_invalid_empty_and_missing_diff_ranges_fail_closed(self):
        for values, message in [
            ({"BASE": self.main, "HEAD": self.main}, "has no scannable commits"),
            ({"BASE": "missing-ref", "HEAD": self.main}, "does not resolve"),
            ({"BASE": self.main, "HEAD": "missing-ref"}, "does not resolve"),
            ({"BASE": "", "HEAD": self.main}, "requires BASE and HEAD"),
        ]:
            with self.subTest(values=values):
                self.assertIn(message, self.scan(1, MODE="diff", **values))
        self.assertIn("MODE must be", self.scan(1, MODE="bogus"))

    def test_config_path_is_resolved_in_caller(self):
        config = self.repo / "caller config.toml"
        config.write_text('[extend]\nuseDefault = true\n')
        self.scan(0, count=2, GITLEAKS_CONFIG=config.name)
        self.assertIn("does not exist", self.scan(1, GITLEAKS_CONFIG="absent.toml"))
        config.write_text("not valid TOML [")
        self.assertIn("could not read", self.scan(1, GITLEAKS_CONFIG=config.name))

    def fake_docker(self, body):
        bindir = Path(self.temp.name) / "bin"
        bindir.mkdir()
        docker = bindir / "docker"
        docker.write_text("#!/usr/bin/env bash\n" + body)
        docker.chmod(0o755)
        return str(bindir) + os.pathsep + self.env["PATH"]

    def test_count_mismatch_fails_closed_even_if_scanner_succeeds(self):
        path = self.fake_docker("printf '1 commits scanned.\\n'; exit 0\n")
        self.assertIn("failing closed", self.scan(1, PATH=path))

    def test_unreadable_count_fails_closed(self):
        path = self.fake_docker("printf 'scanner unavailable\\n'; exit 125\n")
        self.assertIn("could not read", self.scan(1, PATH=path))

    def test_scanner_failure_status_is_preserved_with_matching_count(self):
        path = self.fake_docker("printf '2 commits scanned.\\n'; exit 23\n")
        self.scan(23, count=2, PATH=path)

    def test_git_count_failure_stops_before_scanner(self):
        path = self.fake_docker("printf 'scanner must not run\\n'; exit 0\n")
        git = Path(self.temp.name) / "bin" / "git"
        git.write_text("#!/usr/bin/env bash\nprintf 'count unavailable\\n' >&2\nexit 23\n")
        git.chmod(0o755)
        output = self.scan(23, PATH=path)
        self.assertIn("count unavailable", output)
        self.assertNotIn("scanner must not run", output)


class ScanPathValidationTests(unittest.TestCase):
    def test_rejects_packaged_rules_targets_but_accepts_caller_targets(self):
        validator = SCRIPT.parent / "validate-scan-paths.sh"
        with tempfile.TemporaryDirectory(prefix="scan-paths-") as directory:
            workspace = Path(directory)
            (workspace / ".sharperflow-security-gates").mkdir()
            (workspace / "alias").symlink_to(workspace / ".sharperflow-security-gates")
            for target, expected in [(".", 0), ("src", 0),
                                     (".sharperflow-security-gates", 1),
                                     (".sharperflow-security-gates/configs", 1),
                                     ("alias/configs", 1)]:
                with self.subTest(target=target):
                    result = subprocess.run(["bash", str(validator), target], cwd=workspace,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, expected, result.stderr)


class GateFailurePropagationTests(unittest.TestCase):
    """Model GitHub's step status semantics against the shipped workflow YAML."""

    def run_gate(self, path, failed, pre_job_failed=False):
        workflow = yaml.safe_load(path.read_text())
        jobs = workflow["jobs"]
        self.assertEqual(list(jobs), ["scan"])
        self.assertNotIn("continue-on-error", jobs["scan"])
        self.assertNotIn("if", jobs["scan"])
        steps = jobs["scan"]["steps"]
        outcomes = {}
        failed_job = pre_job_failed
        for step in steps:
            self.assertNotIn("continue-on-error", step)
            condition = str(step.get("if", ""))
            condition = condition.removeprefix("${{").removesuffix("}}").strip()
            # GitHub implicitly applies success() to conditions without a status function.
            eligible = not failed_job or bool(re.search(r"\b(?:always|cancelled|failure|success)\(", condition))
            for part in condition.split(" && ") if condition else []:
                part = part.strip()
                if part == "!cancelled()":
                    value = True
                elif part == "inputs.run-trivy-fs":
                    value = True
                elif part == "inputs.sbom-format != ''":
                    value = False
                elif part == "steps.lockfile.outputs.exists == 'true'":
                    value = outcomes.get("lockfile") == "success"
                else:
                    match = re.fullmatch(r"steps\.([a-z-]+)\.outcome == 'success'", part)
                    self.assertIsNotNone(match, f"unsupported condition: {part}")
                    value = outcomes.get(match.group(1)) == "success"
                eligible = eligible and value
            step_id = step.get("id")
            outcome = "skipped" if not eligible else "failure" if step_id == failed else "success"
            if step_id:
                outcomes[step_id] = outcome
            failed_job |= outcome == "failure"
        return outcomes, failed_job

    def test_scanner_failures_leave_later_scanners_running_and_fail_job(self):
        root = SCRIPT.parent.parent
        for language in ("javascript", "python"):
            path = root / ".github" / "workflows" / f"{language}-security-gate.yml"
            scanners = ["gitleaks-scan", "osv-scan", "trivy-scan", "semgrep-scan"]
            if language == "python":
                scanners.append("bandit-scan")
            steps = yaml.safe_load(path.read_text())["jobs"]["scan"]["steps"]
            self.assertEqual([s.get("id") for s in steps if s.get("id") in scanners], scanners)
            for index, scanner in enumerate(scanners):
                with self.subTest(language=language, scanner=scanner):
                    outcomes, failed = self.run_gate(path, scanner)
                    self.assertTrue(failed, outcomes)
                    self.assertEqual(outcomes.get(scanner), "failure", outcomes)
                    for later in scanners[index + 1:]:
                        self.assertEqual(outcomes.get(later), "success", outcomes)

    def test_every_scanner_runs_on_success_and_after_an_image_pull_failure(self):
        root = SCRIPT.parent.parent / ".github" / "workflows"
        javascript = root / "javascript-security-gate.yml"
        # Only the JavaScript gate has a container action to pull before its steps.
        for path, pull_failed in [(javascript, False), (javascript, True),
                                  (root / "python-security-gate.yml", False)]:
            with self.subTest(path=path.name, pull_failed=pull_failed):
                outcomes, failed = self.run_gate(path, "none", pre_job_failed=pull_failed)
                self.assertEqual(failed, pull_failed)
                scanners = {key: value for key, value in outcomes.items() if key.endswith("-scan")}
                self.assertEqual(len(scanners), 4 if path == javascript else 5)
                self.assertEqual(set(scanners.values()), {"success"}, outcomes)

    def test_setup_failures_fail_job_without_stopping_other_scanners(self):
        root = SCRIPT.parent.parent / ".github" / "workflows"
        cases = {
            "javascript": {"scan-range": ["osv-scan", "trivy-scan", "semgrep-scan"],
                           "trivy-setup": ["semgrep-scan"],
                           "trivy-reserve": ["semgrep-scan"],
                           "python": ["gitleaks-scan", "osv-scan", "trivy-scan"]},
            "python": {"scan-range": ["osv-scan", "trivy-scan", "semgrep-scan", "bandit-scan"],
                       "osv-install": ["trivy-scan", "semgrep-scan", "bandit-scan"],
                       "trivy-reserve": ["semgrep-scan", "bandit-scan"],
                       "semgrep-range": ["bandit-scan"],
                       "python": ["gitleaks-scan", "osv-scan", "trivy-scan"]},
        }
        for language, failures in cases.items():
            path = root / f"{language}-security-gate.yml"
            for failure, scanners in failures.items():
                with self.subTest(language=language, setup=failure):
                    outcomes, failed = self.run_gate(path, failure)
                    self.assertTrue(failed, outcomes)
                    self.assertEqual(outcomes.get(failure), "failure", outcomes)
                    for scanner in scanners:
                        self.assertEqual(outcomes.get(scanner), "success", outcomes)

    def test_trivy_scratch_files_are_isolated_from_later_scanners(self):
        root = SCRIPT.parent.parent / ".github" / "workflows"
        for language in ("javascript", "python"):
            path = root / f"{language}-security-gate.yml"
            steps = yaml.safe_load(path.read_text())["jobs"]["scan"]["steps"]
            by_name = {step["name"]: step for step in steps}
            scan = by_name["Run Trivy filesystem scanner"]["with"]
            sbom = by_name["Generate SBOM"]["with"]
            upload = by_name["Upload SBOM artifact"]["with"]
            self.assertEqual(scan["skip-dirs"], ".sharperflow-security-gates")
            self.assertEqual(sbom["skip-dirs"], ".sharperflow-security-gates")
            self.assertEqual(scan["cache-dir"], "${{ runner.temp }}/trivy-cache")
            self.assertEqual(sbom["cache-dir"], scan["cache-dir"])
            self.assertTrue(sbom["output"].startswith("${{ runner.temp }}/"))
            self.assertEqual(upload["path"], sbom["output"])
            reserve = by_name["Reserve Trivy scratch paths"]["run"]
            cleanup = by_name["Remove Trivy scratch files"]["run"]
            with tempfile.TemporaryDirectory(prefix="trivy-paths-") as directory:
                workspace = Path(directory)
                for name in ("trivy_envs.txt", "trivyignores"):
                    file = workspace / name
                    file.write_text("caller data\n")
                    result = subprocess.run(["bash", "-e", "-c", reserve], cwd=workspace)
                    self.assertNotEqual(result.returncode, 0, name)
                    self.assertEqual(file.read_text(), "caller data\n")
                    file.unlink()
                result = subprocess.run(["bash", "-e", "-c", reserve], cwd=workspace)
                self.assertEqual(result.returncode, 0)
                for name in ("trivy_envs.txt", "trivyignores"):
                    (workspace / name).write_text("scanner output\n")
                result = subprocess.run(["bash", "-e", "-c", cleanup], cwd=workspace)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(list(workspace.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
