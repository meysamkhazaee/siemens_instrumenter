#!/usr/bin/env python3
"""Regression tests for Linux/glibc portability and batch robustness."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import instrumenter
import repos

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


if __name__ == "__main__":
    unittest.main()
