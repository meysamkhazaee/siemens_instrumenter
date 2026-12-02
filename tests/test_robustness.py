#!/usr/bin/env python3
"""Regression tests for Linux/glibc portability and batch robustness."""

import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import batch_instrument
import instrumenter
import repos
import run_test_scenarios

# K&R program defining its own getline(), like Siemens replace.c.
GETLINE_CLASH_C = """\
#include <stdio.h>
#define MAXSTR 100
getline(s, maxsize)
char *s;
int maxsize;
{
    char *result;
    result = fgets(s, maxsize, stdin);
    return (result != NULL);
}
main(argc, argv)
int argc;
char *argv[];
{
    char line[MAXSTR];
    while (getline(line, MAXSTR))
        fputs(line, stdout);
    return 0;
}
"""


class GetlineClashTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("clang"), "clang not installed")
    def test_clang_parse_falls_back_to_posix_2001(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "replace_like.c"
            src.write_text(GETLINE_CLASH_C, encoding="utf-8")
            compiler = instrumenter.find_compiler("c")
            ast, mode, legacy = instrumenter.run_clang_ast(src, "c", compiler, [])
            self.assertIsInstance(ast, dict)
            self.assertTrue(legacy)

    @unittest.skipUnless(shutil.which("gcc"), "gcc not installed")
    def test_gcc_compile_retries_with_posix_2001(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "replace_like.c"
            exe = Path(tmp) / "replace_like.exe"
            src.write_text(GETLINE_CLASH_C, encoding="utf-8")
            cmd = [repos.find_gcc(), "-std=gnu89", "-w", str(src), "-o", str(exe), "-lm"]
            result = repos.run_c_compile(cmd)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(exe.is_file())


def _make_empty_skeleton(root: Path, repo_id: str) -> None:
    for sub in ("source", "versions", "testplans", "outputs", "traces"):
        (root / repo_id / sub).mkdir(parents=True, exist_ok=True)


class EmptyRepoWarningTests(unittest.TestCase):
    def test_empty_requested_repo_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_empty_skeleton(root, "printtokens")
            targets = batch_instrument.discover_targets(root, ["printtokens"])
            self.assertEqual(targets, [])
            self.assertEqual(
                batch_instrument.find_empty_requested_repos(targets, ["printtokens"]),
                ["printtokens"],
            )

    def test_orig_only_counts_as_empty(self):
        targets = [{"repo": "tcas", "version": "orig"}, {"repo": "schedule", "version": "v1"}]
        self.assertEqual(
            batch_instrument.find_empty_requested_repos(targets, ["tcas", "schedule"]),
            ["tcas"],
        )

    def test_run_test_scenarios_exits_nonzero_for_missing_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "siemens").mkdir()
            (root / "input").mkdir()
            argv = [
                "run_test_scenarios.py", "--repo", "printtokens", "--version", "all",
                "--input-dir", str(root / "input"), "--siemens-dir", str(root / "siemens"),
                "--out-results", str(root / "results"),
            ]
            err = io.StringIO()
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(err):
                rc = run_test_scenarios.main()
            self.assertEqual(rc, 1)
            self.assertIn("[WARN] printtokens", err.getvalue())


class RepoSelectionTests(unittest.TestCase):
    CLASSIC = ["printtokens", "printtokens2", "replace", "schedule", "schedule2", "tcas", "totinfo"]

    def test_all_means_classic_siemens_only(self):
        selected, explicit = repos.expand_repo_selection("all")
        self.assertEqual(selected, self.CLASSIC)
        self.assertEqual(explicit, set())

    def test_default_is_all(self):
        self.assertEqual(repos.expand_repo_selection(None)[0], self.CLASSIC)

    def test_sir_and_everything(self):
        self.assertEqual(repos.expand_repo_selection("sir")[0], ["space", "gzip", "grep", "sed", "flex"])
        self.assertEqual(repos.expand_repo_selection(["everything"])[0], self.CLASSIC + ["space", "gzip", "grep", "sed", "flex"])

    def test_mixed_comma_and_list_tokens(self):
        selected, explicit = repos.expand_repo_selection(["tcas,space", "all"])
        self.assertEqual(selected[:2], ["tcas", "space"])
        self.assertEqual(len(selected), 8)
        self.assertEqual(explicit, {"tcas", "space"})

    def test_group_selection_skips_absent_inputs_with_zero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "siemens").mkdir()
            (root / "input").mkdir()
            argv = [
                "run_test_scenarios.py", "--repo", "all", "--version", "all",
                "--input-dir", str(root / "input"), "--siemens-dir", str(root / "siemens"),
                "--out-results", str(root / "results"),
            ]
            err = io.StringIO()
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(err):
                rc = run_test_scenarios.main()
            self.assertEqual(rc, 0)
            self.assertIn("[WARN] tcas", err.getvalue())
            self.assertNotIn("space", err.getvalue())


class SummaryMergeTests(unittest.TestCase):
    def test_instrumentation_summary_merges_across_invocations(self):
        first = batch_instrument.merge_instrumentation_summary(
            None,
            [{"repo": "tcas", "version": "v1", "success": True},
             {"repo": "tcas", "version": "orig", "success": True}],
            2.0, ["tcas"],
        )
        second = batch_instrument.merge_instrumentation_summary(
            first,
            [{"repo": "replace", "version": "v1", "success": False},
             {"repo": "tcas", "version": "v1", "success": True, "rerun": True}],
            1.5, ["replace", "tcas"],
        )
        keys = [(r["repo"], r["version"]) for r in second["results"]]
        self.assertEqual(sorted(keys), sorted([("replace", "v1"), ("tcas", "orig"), ("tcas", "v1")]))
        self.assertEqual(second["total"], 3)
        self.assertEqual(second["succeeded"], 2)
        self.assertEqual(second["failed"], 1)
        self.assertEqual(second["duration_sec"], 3.5)
        self.assertEqual(len(second["invocations"]), 2)
        tcas_v1 = next(r for r in second["results"] if r["repo"] == "tcas" and r["version"] == "v1")
        self.assertTrue(tcas_v1.get("rerun"))

    def test_execution_summary_records_merge_by_repo_version(self):
        merged = repos.merge_summary_records(
            [{"repo": "tcas", "version": "v2", "n_fail": 1}, {"repo": "tcas", "version": "v10"}],
            [{"repo": "tcas", "version": "v2", "n_fail": 5}, {"repo": "replace", "version": "v1"}],
        )
        self.assertEqual(
            [(r["repo"], r["version"]) for r in merged],
            [("replace", "v1"), ("tcas", "v2"), ("tcas", "v10")],
        )
        self.assertEqual(merged[1]["n_fail"], 5)

    def test_load_json_or_none_handles_missing_and_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            self.assertIsNone(repos.load_json_or_none(path))
            path.write_text("{not json", encoding="utf-8")
            self.assertIsNone(repos.load_json_or_none(path))


if __name__ == "__main__":
    unittest.main()
