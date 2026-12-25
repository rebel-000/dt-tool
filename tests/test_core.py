"""Tests for the parser and the comparison. Run: python3 -m unittest discover tests"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dttool.diff import compare  # noqa: E402
from dttool.parser import parse_file, parse_text  # noqa: E402
from dttool.preprocessor import ExpressionError, evaluate  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def values(node):
    return {name: prop.current.value for name, prop in node.properties.items()}


class ParserTest(unittest.TestCase):
    def parse(self, text, problems=0):
        tree = parse_text(text)
        self.assertEqual(len(tree.problems), problems, [str(p) for p in tree.problems])
        return tree

    def test_hash_properties_are_not_directives(self):
        tree = self.parse("/ {\n#address-cells = <2>;\n\t#size-cells = <1>;\n};")
        self.assertEqual(values(tree.root), {"#address-cells": "<2>", "#size-cells": "<1>"})

    def test_values_are_kept_verbatim(self):
        tree = self.parse('/ { a = <(1 * 2) (3 & 1)>; b = "x; // y", "z"; c; d = [00 ff]; };')
        self.assertEqual(values(tree.root), {
            "a": "<(1 * 2) (3 & 1)>", "b": '"x; // y", "z"', "c": "", "d": "[00 ff]"})

    def test_override_history(self):
        tree = self.parse('/ { u: uart { status = "disabled"; }; };\n&u { status = "okay"; };')
        prop = tree.labels["u"].properties["status"]
        self.assertEqual([c.value for c in prop.history], ['"disabled"', '"okay"'])
        self.assertEqual(prop.status, "overridden")
        self.assertEqual(prop.history[1].location.line, 2)
        self.assertEqual(prop.as_of(0).value, '"disabled"')

    def test_labels(self):
        tree = self.parse("/ { a: b: x { }; };\nc: &a { p; };\n&{/x} { q; };")
        self.assertEqual(tree.root.children["x"].labels, ["a", "b", "c"])
        self.assertEqual(values(tree.labels["b"]), {"p": "", "q": ""})

    def test_delete_and_recreate(self):
        tree = self.parse("/ { a: x { old; c { }; }; y { }; };\n/delete-node/ &a;\n"
                          "/ { /delete-node/ y; x { new; }; };")
        x = tree.root.children["x"]
        self.assertFalse(x.deleted)
        self.assertTrue(x.properties["old"].current.deleted)
        self.assertFalse(x.properties["new"].current.deleted)
        self.assertTrue(x.children["c"].deleted)
        self.assertTrue(tree.root.children["y"].deleted)

    def test_conditionals(self):
        tree = self.parse(
            "#define ON 1\n#define BOTH(a, b) ((a) && (b))\n/ {\n"
            "#if BOTH(ON, 0)\na;\n#elif defined(ON) && !defined(OFF)\nb;\n#else\nc;\n#endif\n"
            "#ifndef ON\nd;\n#endif\n};")
        self.assertEqual(list(tree.root.properties), ["b"])

    def test_unresolved_reference_is_kept(self):
        tree = self.parse("/plugin/;\n&elsewhere { status = \"okay\"; };")
        node = tree.root.children["&elsewhere"]
        self.assertEqual(node.status, "unresolved")

    def test_recovers_from_errors(self):
        tree = self.parse('/ {\n a = "1"\n b = <2>;\n MACRO(1, (2))\n c { d; };\n = ;\n e;\n};', problems=3)
        self.assertEqual(values(tree.root), {"a": '"1"', "b": "<2>", "e": ""})
        self.assertIn("c", tree.root.children)
        self.assertEqual(tree.problems[0].location.line, 2)

    def test_never_hangs_on_truncated_input(self):
        text = '/ { a: n@1 { p = <&a (1 << 2)>, "s"; /delete-property/ q; }; };\n&a { x; };'
        for end in range(len(text)):
            parse_text(text[:end])

    def test_macros_in_value(self):
        tree = self.parse('#define HIGH 4\n#define s 9\n/ { p = <&s HIGH HIGHER>, "HIGH s"; };')
        macros = tree.macros_in(tree.root.properties["p"].current.value)
        self.assertEqual([m.name for m in macros], ["HIGH"])


class IncludeTest(unittest.TestCase):
    def test_order_locations_and_search(self):
        with tempfile.TemporaryDirectory() as top:
            for name, text in {
                "dt-bindings/x.h": "#ifndef X\n#define X\n#define VAL 7\n#endif\n",
                "vendor/soc.dtsi": "#include <dt-bindings/x.h>\n/ { s: soc { v = <VAL>; }; };\n#include \"pins.dtsi\"\n",
                "vendor/pins.dtsi": "&s { pins; };\n",
                "vendor/board.dts": "/dts-v1/;\n#include \"soc.dtsi\"\n#include \"gone.dtsi\"\n&s { v = <1>; };\n",
            }.items():
                path = os.path.join(top, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as handle:
                    handle.write(text)
            tree = parse_file(os.path.join(top, "vendor/board.dts"))
        self.assertEqual(tree.missing, ["gone.dtsi"])
        self.assertEqual(tree.problems, [])
        self.assertEqual(tree.macros["VAL"].value, "7")
        self.assertEqual(list(tree.root.children), ["soc"])     # no stray placeholder
        self.assertEqual([str(c.location) for c in tree.labels["s"].properties["v"].history],
                         ["soc.dtsi:2", "board.dts:4"])

    def test_include_loop_is_reported(self):
        with tempfile.TemporaryDirectory() as top:
            path = os.path.join(top, "a.dts")
            with open(path, "w") as handle:
                handle.write('#include "a.dts"\n/ { x; };\n')
            self.assertEqual(len(parse_file(path).problems), 1)


class ExpressionTest(unittest.TestCase):
    def test_c_semantics(self):
        for text, expected in {"!0 == 1": 1, "-7 / 2": -3, "-7 % 2": -1, "1 + 2 * 3 << 1": 14,
                               "0x10UL | 1": 17, "010": 8, "0 ? 1 : 2 ? 3 : 4": 3, "~0 & 0xf": 15,
                               "UNKNOWN": 0}.items():
            self.assertEqual(evaluate(text), expected, text)

    def test_errors(self):
        for text in ("", "1 +", "(1", "1 2", "1 / 0", "$"):
            with self.assertRaises(ExpressionError, msg=text):
                evaluate(text)


class DiffTest(unittest.TestCase):
    def test_statuses(self):
        left = parse_text("/ { same = <1  2>; mod = <1>; gone; both; a { }; keep { n { x; }; }; };")
        right = parse_text("/ { same = < 1 2 >; mod = <2>; new; both; b { }; keep { n { }; }; "
                           "/delete-property/ both; };\n/ { both; };")
        diff = compare(left, right)
        self.assertEqual({p.name: p.status for p in diff.properties}, {
            "same": "unchanged", "mod": "changed", "gone": "removed", "both": "unchanged", "new": "added"})
        self.assertEqual({n: (c.status, c.has_changes) for n, c in diff.children.items()}, {
            "a": ("removed", True), "b": ("added", True), "keep": ("unchanged", True)})

    def test_deleted_equals_absent(self):
        left = parse_text("/ { a: x { }; p; };\n/delete-node/ &a;\n/ { /delete-property/ p; };")
        self.assertFalse(compare(left, parse_text("/ { };")).has_changes)


class SampleTest(unittest.TestCase):
    def test_sample(self):
        tree = parse_file(os.path.join(ROOT, "sample.dts"))
        self.assertEqual(tree.problems, [])
        self.assertEqual(values(tree.root)["model"], '"Sample Board Rev B"')
        self.assertTrue(tree.labels["temp_sensor"].deleted)
        self.assertTrue(tree.labels["uart1"].properties["clocks"].current.deleted)
        self.assertFalse(compare(tree, tree).has_changes)


if __name__ == "__main__":
    unittest.main()
