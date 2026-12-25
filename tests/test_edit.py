"""Tests for editing, overlays, undo and saving."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dttool.document import Document  # noqa: E402
from dttool.edit import EditError, check_value, serialize  # noqa: E402
from dttool.parser import parse_file, parse_text  # noqa: E402

SOC = """\
/ {
	soc {
		uart0: serial@1000 {
			reg = <0x1000 1>;
			status = "disabled";
			child { };
		};
		uart1: serial@2000 { reg = <0x2000 1>; };
		user { link = <&uart0>; };
	};
};
"""
BOARD = """\
/dts-v1/;
#include "soc.dtsi"

/ {
	model = "Board"; /* the model */
	leds: leds {
		compatible = "gpio-leds";	// a comment

		led-0 { label = "a"; };
	};
};

&uart0 {
	status = "okay";
};
"""


class EditCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.soc = self.write("soc.dtsi", SOC)
        self.board = self.write("board.dts", BOARD)
        self.doc = Document(self.board)

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def node(self, path):
        return self.doc.tree.root.find(path)

    def edit(self, change):
        result = self.doc.edit("test", change)
        self.assertEqual(self.doc.tree.problems, [])
        return result

    def text(self):
        return self.doc.read(self.doc.active_file)


class PropertyTest(EditCase):
    def test_change_in_place_keeps_the_rest(self):
        self.edit(lambda e: e.set_property(self.node("/"), "model", '"New"'))
        self.assertEqual(self.text(), BOARD.replace('"Board"', '"New"'))

    def test_override_goes_to_existing_block(self):
        self.edit(lambda e: e.set_property(self.node("/soc/serial@1000"), "reg", "<1 2>"))
        self.assertEqual(self.text(), BOARD.replace(
            'status = "okay";\n', 'status = "okay";\n\treg = <1 2>;\n'))
        self.assertEqual(self.doc.read(self.soc), SOC)

    def test_override_creates_block(self):
        self.edit(lambda e: e.set_property(self.node("/soc/serial@2000"), "status", '"okay"'))
        self.assertEqual(self.text(), BOARD + '\n&uart1 {\n\tstatus = "okay";\n};\n')

    def test_property_goes_before_children_and_after_comment(self):
        self.edit(lambda e: e.set_property(self.node("/leds"), "new", ""))
        self.assertIn('"gpio-leds";\t// a comment\n\t\tnew;\n\n\t\tled-0', self.text())

    def test_insert_into_one_line_node(self):
        self.edit(lambda e: e.set_property(self.node("/leds/led-0"), "x", "<1>"))
        self.assertIn('led-0 { label = "a";\n\t\t\tx = <1>;\n\t\t};', self.text())

    def test_boolean_and_back(self):
        self.edit(lambda e: e.set_property(self.node("/"), "model", ""))
        self.assertIn("\tmodel; /* the model */", self.text())
        self.edit(lambda e: e.set_property(self.node("/"), "model", '"x"'))
        self.assertIn('\tmodel = "x"; /* the model */', self.text())

    def test_delete_own_and_inherited(self):
        self.edit(lambda e: e.remove_property(self.node("/leds"), "compatible"))
        self.assertNotIn("gpio-leds", self.text())
        uart = "/soc/serial@1000"
        self.edit(lambda e: e.remove_property(self.node(uart), "status"))
        self.assertIn("&uart0 {\n\t/delete-property/ status;\n};", self.text())
        self.edit(lambda e: e.revert_property(self.node(uart), "status"))
        self.assertEqual(self.node(uart).value("status"), '"disabled"')

    def test_rename(self):
        self.edit(lambda e: e.rename_property(self.node("/"), "model", "title"))
        self.assertIn('title = "Board";', self.text())
        uart = "/soc/serial@1000"
        self.edit(lambda e: e.rename_property(self.node(uart), "reg", "regs"))
        self.assertIsNone(self.node(uart).value("reg"))
        self.assertEqual(self.node(uart).value("regs"), "<0x1000 1>")
        with self.assertRaises(EditError):
            self.edit(lambda e: e.rename_property(self.node(uart), "regs", "status"))

    def test_edit_a_definition_in_an_include(self):
        change = self.node("/soc/serial@1000").properties["status"].history[0]
        self.edit(lambda e: e.change_value(change, "status", '"reserved"'))
        self.assertEqual(self.doc.read(self.soc), SOC.replace('"disabled"', '"reserved"'))
        self.assertEqual(self.doc.modified_files(), [self.soc])

    def test_stays_outside_conditionals(self):
        path = self.write("cond.dts", "/ {\n\ta;\n#ifndef X\n\tb;\n#endif\n\tn { };\n};\n")
        self.doc = Document(path)
        self.edit(lambda e: e.set_property(self.node("/"), "c", ""))
        self.assertEqual(self.text(), "/ {\n\ta;\n#ifndef X\n\tb;\n#endif\n\tc;\n\tn { };\n};\n")

    def test_value_checks(self):
        tree = parse_text("#define ON 1\n/ { };")
        for good in ('"a", "b"', "<1 &x (1 << 2)>", "/bits/ 8 <1 2>", "[00 ff]", "&x", "ON", "",
                     '<1>,\n<2>', '"with; semicolon"'):
            self.assertEqual(check_value(good, tree), good)
        self.assertEqual(check_value(" <1> ; ", tree), "<1>")
        for bad in ("okay", "5", "<1", '"a', '"a" "b"', "<1>,", "<1>; x = <2>", "}", "<1> }"):
            with self.assertRaises(EditError, msg=bad):
                check_value(bad, tree)


class NodeTest(EditCase):
    def test_add_and_delete(self):
        self.edit(lambda e: e.amend(self.node("/leds"), {}, ["led-1 {\n};"]))
        self.assertIn('led-0 { label = "a"; };\n\n\t\tled-1 {\n\t\t};\n\t};', self.text())
        self.edit(lambda e: e.remove_node(self.node("/leds/led-1")))
        self.assertNotIn("led-1", self.text())

    def test_add_to_inherited_and_empty(self):
        self.edit(lambda e: e.amend(self.node("/soc/serial@2000"), {}, ["gps {\n};"]))
        self.assertTrue(self.text().endswith("\n&uart1 {\n\tgps {\n\t};\n};\n"))
        self.edit(lambda e: e.amend(self.node("/soc/serial@2000/gps"), {"a": ""}, ["b {\n};"]))
        self.assertIsNotNone(self.node("/soc/serial@2000/gps/b"))

    def test_delete_inherited(self):
        self.edit(lambda e: e.remove_node(self.node("/soc/serial@1000")))
        self.assertNotIn("&uart0 {", self.text())
        self.assertTrue(self.text().endswith("/delete-node/ &uart0;\n"))
        node = self.node("/soc/serial@1000")
        self.assertTrue(node.deleted)
        self.edit(lambda e: e.restore_node(node))
        self.assertFalse(self.node("/soc/serial@1000").deleted)

    def test_rename(self):
        self.edit(lambda e: e.rename_node(self.node("/leds"), "lights"))
        self.assertIn("leds: lights {", self.text())
        before = self.node("/soc/serial@1000")
        self.edit(lambda e: e.rename_node(before, "uart@1000"))
        after = self.node("/soc/uart@1000")
        self.assertEqual(serialize(after, "x"), serialize(before, "x"))
        self.assertIs(self.doc.tree.labels["uart0"], after)
        for bad in ("", "a b", "x{", "serial@2000"):
            with self.assertRaises(EditError, msg=bad):
                self.edit(lambda e: e.rename_node(self.node("/soc/uart@1000"), bad))

    def test_labels(self):
        self.edit(lambda e: e.set_labels(self.node("/leds"), ["lamps"]))
        self.assertIn("\tlamps: leds {", self.text())
        self.edit(lambda e: e.set_labels(self.node("/leds"), ["lamps", "more"]))
        self.assertEqual(self.node("/leds").labels, ["lamps", "more"])
        self.edit(lambda e: e.set_labels(self.node("/leds"), []))
        self.assertIn("\tleds {", self.text())
        self.edit(lambda e: e.set_labels(self.node("/soc/serial@2000"), ["uart1", "debug"]))
        self.assertEqual(self.node("/soc/serial@2000").labels, ["uart1", "debug"])
        with self.assertRaises(EditError):      # defined and used in soc.dtsi
            self.edit(lambda e: e.set_labels(self.node("/soc/serial@1000"), ["other"]))

    def test_label_rename_follows_references(self):
        self.edit(lambda e: e.set_property(self.node("/"), "led", "<&leds>, \"&leds\""))
        self.edit(lambda e: e.set_labels(self.node("/leds"), ["lamps"]))
        self.assertEqual(self.node("/").value("led"), '<&lamps>, "&leds"')

    def test_paste(self):
        copied = serialize(self.node("/soc/serial@1000"))
        names = self.edit(lambda e: e.paste(self.node("/leds"), copied + "\nextra = <1>;".join(["", ""])))
        self.assertEqual(names, ["serial@1000"])
        self.assertEqual(self.node("/leds/serial@1000").labels, [])     # uart0 is taken
        names = self.edit(lambda e: e.paste(self.node("/leds"), copied))
        self.assertEqual(names, ["serial-copy@1000"])
        for bad in ("", "hello world", "a = <1>; };", "x = okay;"):
            with self.assertRaises(EditError, msg=bad):
                self.edit(lambda e: e.paste(self.node("/leds"), bad))


class OverlayTest(EditCase):
    FRAGMENT = """\
/dts-v1/;
/plugin/;
/ {
	metadata { title = "x"; };
	fragment@0 {
		target = <&uart0>;
		__overlay__ {
			speed = <1>;
			gps: gps { };
		};
	};
	fragment@1 {
		__overlay__ { note; };
		target-path = "/";
	};
	trailer { };
};
&gps { ok; };
"""

    def test_fragments_apply(self):
        tree = parse_file(self.board, overlays=[self.write("o.dts", self.FRAGMENT)])
        self.assertEqual(tree.problems, [])
        uart = tree.labels["uart0"]
        self.assertEqual(uart.value("speed"), "<1>")
        self.assertEqual(uart.children["gps"].value("ok"), "")
        self.assertEqual(tree.root.value("note"), "")
        self.assertEqual(set(tree.root.children), {"soc", "leds"})
        self.assertEqual(uart.touches[-1].layer.target, "&uart0 (fragment@0)")

    def test_edit_inside_fragment(self):
        self.doc.add_overlay(self.write("o.dts", self.FRAGMENT))
        self.edit(lambda e: e.set_property(self.node("/soc/serial@1000"), "extra", ""))
        self.assertIn("speed = <1>;\n\t\t\textra;\n\t\t\tgps", self.text())
        self.assertEqual(self.doc.read(self.board), BOARD)

    def test_new_overlay(self):
        self.doc.new_overlay()
        self.edit(lambda e: e.set_property(self.node("/soc/serial@1000"), "status", '"fail"'))
        self.edit(lambda e: e.set_property(self.node("/"), "x", ""))
        self.assertEqual(self.text(), '/dts-v1/;\n/plugin/;\n\n&uart0 {\n\tstatus = "fail";\n};\n'
                                      "\n&{/} {\n\tx;\n};\n")
        self.doc.select_layer(0)
        self.assertEqual(self.node("/soc/serial@1000").value("status"), '"okay"')

    def test_overlay_limits(self):
        self.doc.new_overlay()
        uart = "/soc/serial@1000"
        for change in (lambda e: e.remove_property(self.node(uart), "status"),
                       lambda e: e.remove_node(self.node(uart)),
                       lambda e: e.rename_node(self.node(uart), "x")):
            with self.assertRaises(EditError):
                self.edit(change)
        tree = parse_file(self.board, overlays=[self.write(
            "bad.dts", "/plugin/;\n&nope { a; };\n&uart0 { /delete-property/ reg; };\n")])
        self.assertEqual(len(tree.problems), 2)
        self.assertEqual(tree.labels["uart0"].value("reg"), "<0x1000 1>")

    def test_order_matters(self):
        one = self.write("1.dts", "/plugin/;\n&uart0 { v = <1>; };\n")
        two = self.write("2.dts", "/plugin/;\n&uart0 { v = <2>; };\n")
        self.doc.add_overlay(one)
        self.doc.add_overlay(two)
        self.assertEqual(self.node("/soc/serial@1000").value("v"), "<2>")
        self.doc.move_overlay(2, 1)
        self.assertEqual(self.doc.active, 1)
        self.doc.select_layer(2)
        self.assertEqual(self.node("/soc/serial@1000").value("v"), "<1>")
        self.doc.undo()
        self.assertEqual(self.doc.layers, (self.board, one, two))


class DocumentTest(EditCase):
    def test_undo_redo(self):
        self.edit(lambda e: e.set_property(self.node("/"), "model", '"1"'))
        self.edit(lambda e: e.set_property(self.node("/"), "model", '"2"'))
        self.doc.undo()
        self.assertEqual(self.node("/").value("model"), '"1"')
        self.doc.undo()
        self.assertEqual((self.text(), self.doc.undo_action), (BOARD, None))
        self.assertEqual(self.doc.modified_files(), [])
        self.doc.redo()
        self.edit(lambda e: e.set_property(self.node("/"), "model", '"3"'))
        self.assertIsNone(self.doc.redo_action)

    def test_failed_edit_changes_nothing(self):
        state = self.doc.state
        with self.assertRaises(EditError):
            self.doc.edit("bad", lambda e: e.set_property(self.node("/"), "model", "<1"))
        self.assertIs(self.doc.state, state)

    def test_save_and_save_as(self):
        self.edit(lambda e: e.set_property(self.node("/"), "model", '"1"'))
        self.doc.save(self.board)
        with open(self.board) as handle:
            self.assertEqual(handle.read(), BOARD.replace('"Board"', '"1"'))
        self.assertEqual(self.doc.modified_files(), [])
        self.doc.undo()
        self.assertEqual((self.text(), self.doc.modified_files()), (BOARD, [self.board]))
        self.doc.new_overlay()
        new = self.doc.active_file
        self.assertTrue(self.doc.is_new(new))
        self.assertIn(new, self.doc.modified_files())
        target = os.path.join(self.dir, "mine.dtso")
        self.doc.save(new, target)
        self.assertEqual((self.doc.active_file, self.doc.is_new(target)), (target, False))
        self.assertFalse(os.path.exists(new))

    def test_bytes_survive(self):
        raw = b'/ {\r\n\ta = "\xff\xfe";\r\n\tb;\r\n};\r\n'
        path = os.path.join(self.dir, "crlf.dts")
        with open(path, "wb") as handle:
            handle.write(raw)
        self.doc = Document(path)
        self.edit(lambda e: e.set_property(self.node("/"), "c", ""))
        self.doc.save(path)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), raw.replace(b"\tb;\r\n", b"\tb;\r\n\tc;\r\n"))

    def test_detects_outside_changes_and_reloads(self):
        self.assertFalse(self.doc.changed_on_disk(self.board))
        self.write("board.dts", BOARD.replace("Board", "Else"))
        self.assertTrue(self.doc.changed_on_disk(self.board))
        self.doc.reload()
        self.assertEqual(self.node("/").value("model"), '"Else"')


if __name__ == "__main__":
    unittest.main()
