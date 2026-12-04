"""Programs under test must rerun bit-identically even if they depend on the
memory layout (uninitialised reads, printed addresses): ASLR is disabled for
child processes and the environment is fixed."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import repos  # noqa: E402

LAYOUT_DEPENDENT_C = r"""
#include <stdio.h>
#include <stdlib.h>
int main(void)
{
    int local;
    char *heap = malloc(16);
    printf("%p %p %p\n", (void *)&local, (void *)heap, (void *)&main);
    return 0;
}
"""


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("gcc"), "Linux + gcc required")
class DeterministicExecutionTests(unittest.TestCase):
    def test_layout_dependent_output_is_reproducible(self):
        self.assertTrue(repos.disable_aslr_for_children())
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "layout.c"
            exe = Path(tmp) / "layout"
            src.write_text(LAYOUT_DEPENDENT_C, encoding="utf-8")
            subprocess.run(["gcc", "-fPIE", "-pie", "-o", str(exe), str(src)], check=True)
            outs = {
                subprocess.run([str(exe)], capture_output=True, env=repos.EXEC_ENV, check=True).stdout
                for _ in range(5)
            }
        self.assertEqual(len(outs), 1, outs)

    def test_trace_path_is_run_independent(self):
        import inspect

        import run_test_scenarios as rts

        src = inspect.getsource(rts.run_single_test_pair)
        self.assertNotIn("getpid", src)
        self.assertIn("env=repos.EXEC_ENV", src)

    def test_missing_stdin_file_is_a_hard_error(self):
        import run_test_scenarios as rts

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            (root / "inputs" / "present.txt").write_text("x\n")
            universe = root / "universe"
            universe.write_text("a < present.txt\nb < absent.txt\n")
            tests = rts.parse_universe_tests(universe, root / "inputs", root)
        self.assertIsNone(tests[0]["stdin_missing"])
        self.assertEqual(tests[1]["stdin_missing"], "absent.txt")
        self.assertIsNone(tests[1]["stdin_file"])
        with self.assertRaises(rts.MissingInputError):
            rts.require_complete_inputs("x", tests, universe, root)
        rts.require_complete_inputs("x", tests[:1], universe, root)
        with self.assertRaises(rts.MissingInputError):
            rts.require_complete_inputs("x", [], universe, root)

    def test_quoted_redirection_characters_are_literal_arguments(self):
        import run_test_scenarios as rts

        cases = {
            "'%@@' '<' < input/ruin.1961": (["%@@", "<"], "input/ruin.1961"),
            "'[^|]' '>' < input/ruin.1301": (["[^|]", ">"], "input/ruin.1301"),
            "'%@@?$' '>A(' < input/ruin.751": (["%@@?$", ">A("], "input/ruin.751"),
            "'$-*[^0-9]' '&@n'< temp-test/201.inp.90.3": (["$-*[^0-9]", "&@n"], "temp-test/201.inp.90.3"),
            "'@@'\\''Z(T[TC' '<' < x": (["@@'Z(T[TC", "<"], "x"),
            "< newtst1.tst": ([], "newtst1.tst"),
            "a b<in.txt": (["a", "b"], "in.txt"),
            "prog x > out 2>&1": (["prog", "x"], None),
            '"a<b" c': (["a<b", "c"], None),
        }
        for raw, expected in cases.items():
            self.assertEqual(rts._split_redirections(rts._shell_words(raw)), expected, raw)


def inspect_source(fn):
    import inspect

    return inspect.getsource(fn)


if __name__ == "__main__":
    unittest.main()
