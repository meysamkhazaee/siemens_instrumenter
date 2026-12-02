"""Placement of after-statement markers (IfMerge / loop Exit / SwitchExit).

Up to v1.3.0 these markers were emitted *inside* the braces generated around
an unbraced body, so the IfMerge after ``if (c) return x;`` was dead code and
the Exit of an unbraced loop fired on every iteration. They must run exactly
when control reaches the statement after the if / loop / switch.

Each test instruments a small C program, compiles and runs it, and checks the
trace (marker kinds in execution order) and that stdout is unchanged.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import instrumenter  # noqa: E402

HAVE_TOOLS = shutil.which("clang") is not None and shutil.which("gcc") is not None


def _instrument(src: str, workdir: Path):
    """Return (instrumented C text, points) for ``src``."""
    path = workdir / "prog.c"
    path.write_text(src, encoding="utf-8")
    ast, _mode, legacy_c = instrumenter.run_clang_ast(path, "c", shutil.which("clang"), [])
    data = path.read_bytes()
    points = instrumenter.collect_points(ast, path, data, legacy_c)
    points = instrumenter.remove_physical_duplicates(points)
    body = instrumenter.instrument_source(data, points).decode("utf-8")
    return instrumenter.make_c_runtime() + body, points


def _build(text: str, workdir: Path, name: str) -> Path:
    src = workdir / f"{name}.c"
    exe = workdir / name
    src.write_text(text, encoding="utf-8")
    subprocess.run(["gcc", "-std=gnu99", "-w", "-o", str(exe), str(src)], check=True)
    return exe


def run_program(src: str, args=()):
    """Run original and instrumented program; return (stdout_orig, stdout_instr, kinds, points)."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        instr_text, points = _instrument(src, work)
        orig = _build(src, work, "orig")
        instr = _build(instr_text, work, "instr")
        out_o = subprocess.run([str(orig), *args], capture_output=True, text=True)
        trace = work / "trace.txt"
        out_i = subprocess.run([str(instr), "--p-output", str(trace), *args], capture_output=True, text=True)
        by_marker = {p.marker: p for p in points}
        raw = trace.read_text().strip().strip(",")
        kinds = [by_marker[int(tok[1:])].kind for tok in raw.split(",") if tok]
        return (out_o.stdout, out_o.returncode), (out_i.stdout, out_i.returncode), kinds, points, instr_text


@unittest.skipUnless(HAVE_TOOLS, "clang and gcc are required")
class MarkerPlacementTests(unittest.TestCase):
    def check(self, src, args=()):
        orig, instr, kinds, points, text = run_program(src, args)
        self.assertEqual(orig, instr, "instrumented program must behave like the original")
        return kinds, points, text

    def test_unbraced_if_return_merge_is_reachable(self):
        src = (
            "#include <stdio.h>\n"
            "int f(int a)\n{\n    if (a > 0) return 1;\n    printf(\"neg\\n\");\n    return 0;\n}\n"
            "int main(int argc, char **argv)\n{\n    f(argc - 1);\n    f(argc - 2);\n    return 0;\n}\n"
        )
        kinds, points, text = self.check(src, ["x"])
        # f(1): then-branch returns, no merge. f(0): merge executes.
        self.assertEqual(kinds.count("IfThen"), 1)
        self.assertEqual(kinds.count("IfMerge"), 1)
        merge = next(p for p in points if p.kind == "IfMerge")
        # The merge marker follows the generated closing brace.
        idx = text.index(f"__P_TRACE({merge.marker});")
        self.assertEqual(text[:idx].rstrip()[-1], "}")

    def test_unbraced_loop_exit_fires_once(self):
        src = (
            "#include <stdio.h>\n"
            "int main(int argc, char **argv)\n{\n    int i, s = 0;\n"
            "    for (i = 0; i < 5; i++)\n        s += i;\n"
            "    while (s > 3)\n        s -= 3;\n"
            "    do\n        s++;\n    while (s < 4);\n"
            "    printf(\"%d\\n\", s);\n    return 0;\n}\n"
        )
        kinds, _, _ = self.check(src)
        self.assertEqual(kinds.count("ForStmtBody"), 5)
        self.assertEqual(kinds.count("ForStmtExit"), 1)
        self.assertEqual(kinds.count("WhileStmtExit"), 1)
        self.assertEqual(kinds.count("DoStmtExit"), 1)
        # Exit comes after the last body execution.
        self.assertLess(max(i for i, k in enumerate(kinds) if k == "ForStmtBody"), kinds.index("ForStmtExit"))

    def test_zero_iteration_loop_exit(self):
        src = (
            "#include <stdio.h>\n"
            "int main(int argc, char **argv)\n{\n    int i, s = 0;\n"
            "    for (i = 0; i < argc - 1; i++)\n        s += i;\n"
            "    printf(\"%d\\n\", s);\n    return 0;\n}\n"
        )
        kinds, _, _ = self.check(src)
        self.assertEqual(kinds.count("ForStmtBody"), 0)
        self.assertEqual(kinds.count("ForStmtExit"), 1)

    def test_nested_unbraced_bodies(self):
        src = (
            "#include <stdio.h>\n"
            "int main(int argc, char **argv)\n{\n    int i, j, s = 0;\n"
            "    if (argc > 0)\n        for (i = 0; i < 3; i++)\n            for (j = 0; j < 2; j++)\n                s += j;\n"
            "    printf(\"%d\\n\", s);\n"
            "    if (argc > 5)\n        while (s > 0)\n            s--;\n"
            "    printf(\"%d\\n\", s);\n    return 0;\n}\n"
        )
        kinds, _, _ = self.check(src)
        # Inner loop: 3 entries x 2 iterations, exits once per outer iteration.
        exits = [k for k in kinds if k == "ForStmtExit"]
        self.assertEqual(len(exits), 3 + 1)
        self.assertEqual(kinds.count("ForStmtBody"), 3 + 6)
        # The while sits in the not-taken then-branch: neither body nor exit runs.
        self.assertEqual(kinds.count("WhileStmtBody"), 0)
        self.assertEqual(kinds.count("WhileStmtExit"), 0)
        # Both ifs are followed by statements -> merges run once each.
        self.assertEqual(kinds.count("IfMerge"), 2)

    def test_else_if_chain(self):
        src = (
            "#include <stdio.h>\n"
            "int g(int a)\n{\n    int r;\n"
            "    if (a == 0) return 10;\n    else if (a == 1) r = 1;\n    else if (a == 2) return 20;\n    else r = 3;\n"
            "    printf(\"%d\\n\", r);\n    return r;\n}\n"
            "int main(int argc, char **argv)\n{\n    int k;\n    for (k = 0; k < 4; k++)\n        printf(\"%d\\n\", g(k));\n    return 0;\n}\n"
        )
        kinds, _, _ = self.check(src)
        # Merge runs only for a = 1 and a = 3 (a = 0, 2 return early).
        self.assertEqual(kinds.count("IfMerge"), 2)
        self.assertEqual(kinds.count("ForStmtExit"), 1)

    def test_switch_exit_and_unbraced_case_body(self):
        src = (
            "#include <stdio.h>\n"
            "int h(int a)\n{\n    int r = 0;\n"
            "    switch (a) {\n    case 0: return 7;\n    case 1:\n        if (a) r = 2;\n        break;\n    default:\n        while (r < 3) r++;\n    }\n"
            "    printf(\"%d\\n\", r);\n    return r;\n}\n"
            "int main(int argc, char **argv)\n{\n    h(0); h(1); h(5);\n    return 0;\n}\n"
        )
        kinds, _, _ = self.check(src)
        self.assertEqual(kinds.count("SwitchExit"), 2)
        self.assertEqual(kinds.count("WhileStmtBody"), 3)
        self.assertEqual(kinds.count("WhileStmtExit"), 1)

    def test_unbraced_if_then_else_with_loop_in_then(self):
        src = (
            "#include <stdio.h>\n"
            "int k(int a)\n{\n    int s = 0;\n"
            "    if (a) while (s < 2) s++; else s = 9;\n"
            "    printf(\"%d\\n\", s);\n    return s;\n}\n"
            "int main(int argc, char **argv)\n{\n    k(1); k(0);\n    return 0;\n}\n"
        )
        kinds, _, _ = self.check(src)
        # Loop exit belongs to the then-branch: it runs only for k(1).
        self.assertEqual(kinds.count("WhileStmtExit"), 1)
        self.assertEqual(kinds.count("IfMerge"), 2)

    def test_braced_output_unchanged(self):
        # Fully braced code: placement is identical to the pre-fix layout.
        src = (
            "int f(int a)\n{\n    int x = 0;\n    if (a) {\n        x = 1;\n    }\n"
            "    while (x < 3) {\n        x++;\n    }\n    return x;\n}\n"
            "int main(int argc, char **argv)\n{\n    return f(argc) - 3;\n}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            text, points = _instrument(src, Path(tmp))
        merge = next(p for p in points if p.kind == "IfMerge")
        exit_ = next(p for p in points if p.kind == "WhileStmtExit")
        self.assertIn(f"    }}\n    __P_TRACE({merge.marker});", text)
        self.assertIn(f"    }}\n    __P_TRACE({exit_.marker});", text)


if __name__ == "__main__":
    unittest.main()
