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


if __name__ == "__main__":
    unittest.main()
