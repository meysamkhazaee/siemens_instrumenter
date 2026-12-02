"""Fault-predicate mapping: changed source lines -> fault predicates.

The mapping must use only the faulty/reference sources (no tests, no traces)
and must prefer statement-level predicates on, or owned by, the changed code
over merge markers or unrelated preceding predicates.
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_test_scenarios as rts  # noqa: E402

HAVE_CLANG = shutil.which("clang") is not None


def _map(orig: str, faulty: str):
    """Return (markers, details, points_by_marker) for a one-file change."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "o").mkdir()
        (root / "f").mkdir()
        orig_c = root / "o" / "prog.c"
        faulty_c = root / "f" / "prog.c"
        orig_c.write_text(orig, encoding="utf-8")
        faulty_c.write_text(faulty, encoding="utf-8")
        markers, details, points = rts.get_project_fault_markers({"prog.c": orig_c}, {"prog.c": faulty_c})
    return markers, details, {p.marker: p for p in points}


def _kinds(markers, by_marker):
    return sorted((by_marker[m].line, by_marker[m].kind) for m in markers)


FIND_NTH = """\
typedef struct ele { struct ele *next; } Ele;
typedef struct list { Ele *first; } List;
Ele *find_nth(List *f_list, int n)
{
    Ele *f_ele;
    int i;

    if (!f_list)
\treturn 0;
    f_ele = f_list->first;
    for (i=1; f_ele && (i<n); i++)
\tf_ele = f_ele->next;
    return f_ele;
}
"""


@unittest.skipUnless(HAVE_CLANG, "clang is required")
class FaultMappingTests(unittest.TestCase):
    def test_loop_condition_maps_to_loop_and_live_merge(self):
        # schedule v1: the loop header changes. Up to v1.3.0 the IfMerge of
        # the preceding `if (...) return` was emitted inside the generated
        # braces after the return (dead); since v1.4.0 it follows the closing
        # brace and is the live predicate the loop condition is evaluated under.
        faulty = FIND_NTH.replace("f_ele && (i<n)", "f_list->first && (i<n)")
        markers, details, pts = _map(FIND_NTH, faulty)
        kinds = _kinds(markers, pts)
        self.assertIn((12, "ForStmtBody"), kinds)
        self.assertIn((12, "ForStmtExit"), kinds)
        self.assertIn((9, "IfMerge"), kinds)
        self.assertNotIn((4, "FunctionEntry"), kinds)
        self.assertEqual(details[0]["fault_mapping"], "enclosing_statement")
        self.assertEqual(rts.fault_mapping_summary(details), "enclosing_statement")

    def test_statement_after_early_return_maps_to_live_merge(self):
        faulty = FIND_NTH.replace("    f_ele = f_list->first;", "    f_ele = 0;")
        markers, details, pts = _map(FIND_NTH, faulty)
        self.assertEqual(_kinds(markers, pts), [(9, "IfMerge")])
        self.assertEqual(details[0]["fault_mapping"], "nearest_fallback")

    def test_unbraced_loop_body_change_maps_to_body_not_exit(self):
        # The Exit of an unbraced loop follows the generated body braces, so
        # a change in the body is dominated by the Body predicate.
        faulty = FIND_NTH.replace("\tf_ele = f_ele->next;", "\tf_ele = f_ele;")
        markers, details, pts = _map(FIND_NTH, faulty)
        self.assertEqual([k for _, k in _kinds(markers, pts)], ["ForStmtBody"])

    def test_exact_line_never_selects_merge_on_same_line(self):
        orig = (
            "int f(int a)\n{\n    int x = 0;\n    if (a > 1)\n        x = 1;\n"
            "    else\n        x = 2;\n    return x;\n}\n"
        )
        faulty = orig.replace("x = 2;", "x = 3;")
        markers, details, pts = _map(orig, faulty)
        self.assertEqual(_kinds(markers, pts), [(7, "IfElse")])
        self.assertEqual(details[0]["fault_mapping"], "exact_line")
        on_line = {p.kind for p in pts.values() if p.line == 7}
        self.assertIn("IfMerge", on_line)  # a merge exists on the line but is not chosen

    def test_if_condition_includes_condition_and_branch_predicates(self):
        orig = (
            "int g(int a)\n{\n    int x = 0;\n    x = a * 2;\n    if (a < 3) {\n        x = 1;\n    }\n"
            "    x = x + 1;\n    return x;\n}\n"
        )
        faulty = orig.replace("if (a < 3)", "if (a < 4)")
        markers, details, pts = _map(orig, faulty)
        kinds = _kinds(markers, pts)
        self.assertEqual(details[0]["fault_mapping"], "enclosing_statement")
        self.assertIn((5, "IfThen"), kinds)
        # The false outcome is covered by the predicate the if is evaluated under.
        self.assertIn((2, "FunctionEntry"), kinds)
        self.assertNotIn("IfMerge", {k for _, k in kinds})

    def test_plain_statement_falls_back_to_live_dominator(self):
        orig = (
            "int h(int a)\n{\n    int x = 0;\n    if (a) {\n        x = 1;\n    }\n"
            "    x = x + 2;\n    x = x * 3;\n    return x;\n}\n"
        )
        faulty = orig.replace("x = x * 3;", "x = x * 4;")
        markers, details, pts = _map(orig, faulty)
        self.assertEqual(_kinds(markers, pts), [(6, "IfMerge")])
        self.assertEqual(details[0]["fault_mapping"], "nearest_fallback")

    def test_case_label_dominates_its_code(self):
        orig = (
            "int s(int a)\n{\n    int r = 0;\n    switch (a) {\n    case 1:\n        r = 1;\n        break;\n"
            "    case 2:\n        r = 5;\n        r = r + 2;\n        break;\n    }\n    return r;\n}\n"
        )
        faulty = orig.replace("r = r + 2;", "r = r + 3;")
        markers, details, pts = _map(orig, faulty)
        self.assertEqual(_kinds(markers, pts), [(8, "CaseEntry")])

    def test_macro_change_maps_to_use_sites(self):
        orig = "#define LIMIT 10\nint u(int a)\n{\n    int x = 0;\n    if (a > 1) {\n        x = LIMIT;\n    }\n    return x;\n}\n"
        faulty = orig.replace("#define LIMIT 10", "#define LIMIT 11")
        markers, details, pts = _map(orig, faulty)
        self.assertEqual(_kinds(markers, pts), [(5, "IfThen")])
        self.assertEqual(details[0]["fault_mapping"], "definition_use")

    def test_global_array_change_maps_to_use_sites(self):
        orig = "int tab[4];\nvoid init(void)\n{\n    tab[1] = 3;\n}\nint v(int a)\n{\n    return tab[a];\n}\n"
        faulty = orig.replace("int tab[4];", "int tab[3];")
        markers, details, pts = _map(orig, faulty)
        self.assertEqual({k for _, k in _kinds(markers, pts)}, {"FunctionEntry"})
        self.assertEqual(len(markers), 2)
        self.assertEqual(details[0]["fault_mapping"], "definition_use")

    def test_comment_only_change_is_cosmetic(self):
        orig = "/* edited Mon */\nint w(int a)\n{\n    int x = a;\n    if (x) {\n        x = 2;\n    }\n    return x;\n}\n"
        faulty = orig.replace("Mon", "Tue").replace("x = 2;", "x = 5;")
        markers, details, pts = _map(orig, faulty)
        rules = [d["fault_mapping"] for d in details]
        # The changed `x = 5;` has no marker of its own; its branch entry
        # (after the brace on line 5) dominates it.
        self.assertEqual(rules, ["cosmetic", "nearest_fallback"])
        self.assertEqual(_kinds(markers, pts), [(5, "IfThen")])
        self.assertEqual(rts.fault_mapping_summary(details), "nearest_fallback")

    def test_commented_out_code_maps_to_dominator_of_the_gap(self):
        orig = (
            "int z(int p)\n{\n    int r;\n    if (p > 9) return -1;\n    r = p * 2;\n    return r;\n}\n"
        )
        faulty = orig.replace("    if (p > 9) return -1;", "/*  if (p > 9) return -1; MISSING */")
        markers, details, pts = _map(orig, faulty)
        self.assertEqual(_kinds(markers, pts), [(2, "FunctionEntry")])
        self.assertEqual(details[0]["fault_mapping"], "nearest_fallback")

    def test_mapping_ignores_tests(self):
        # The mapping API takes sources only; no test/trace argument exists.
        import inspect

        params = inspect.signature(rts.get_project_fault_markers).parameters
        self.assertFalse({"tests", "traces", "results"} & set(params))


if __name__ == "__main__":
    unittest.main()
