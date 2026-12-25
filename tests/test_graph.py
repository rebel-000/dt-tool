import unittest

from dttool.graph import References, build, device_of
from dttool.parser import parse_text

SOURCE = """/dts-v1/;
/ {
    clk: clock { };
    gone: gone { x = <&clk>; };
    off: unused { };
    dev: device@1 {
        clocks = <&clk 1>, <&clk 2>;
        note = "&off is text";
        path = &{/clock};
        ports { port { a: endpoint { remote-endpoint = <&b>; }; }; };
        child { supply = <&reg>; };
    };
    panel: panel { port { b: endpoint { remote-endpoint = <&a>; }; }; };
    reg: regulator { };
    user { devices = <&dev>; };
};
/delete-node/ &gone;
"""


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.tree = parse_text(SOURCE, "test.dts", [])
        self.references = References(self.tree)

    def graph(self, label, steps=1, limits=None, **options):
        return build(self.references, self.tree.labels[label], steps, limits or {}, **options)

    def edges(self, graph):
        return {(e.source.title, e.target.title): e for e in graph.edges if e.names}

    def test_users_and_used(self):
        edges = self.edges(self.graph("dev"))
        self.assertEqual(set(edges), {("user", "dev"), ("dev", "clk"), ("dev", "reg"), ("panel", "dev")})
        self.assertEqual(edges["dev", "clk"].names, ["clocks", "path"])
        self.assertTrue(edges["panel", "dev"].mutual)       # through their endpoints
        self.assertFalse(edges["dev", "clk"].mutual)

    def test_deleted_nodes_do_not_count(self):
        titles = {item.title for item in self.graph("clk").items}
        self.assertNotIn("gone", titles)
        self.assertEqual(titles, {"clk", "dev", "/"})

    def test_steps(self):
        titles = {item.title for item in self.graph("clk", steps=2).items}
        self.assertEqual(titles, {"clk", "dev", "/", "user", "panel"})

    def test_limits(self):
        graph = self.graph("clk", steps=2, default_limit=0)     # one more is shown anyway
        self.assertIn("dev", {item.title for item in graph.items})
        graph = self.graph("dev", default_limit=0)
        more = [item for item in graph.items if item.kind == "more"]
        self.assertTrue(more)
        key, limit = more[0].expands
        fuller = self.graph("dev", default_limit=0, limits={key: limit + 40})
        self.assertGreater(len(fuller.items), len(graph.items))

    def test_nothing_overlaps(self):
        for steps in (1, 2, 3):
            places = [(item.x, item.y) for item in self.graph("dev", steps).items]
            self.assertEqual(len(places), len(set(places)))

    def test_device_of(self):
        self.assertIs(device_of(self.tree.labels["a"]), self.tree.labels["dev"])

    def test_users_outside_of_subtree(self):
        names = {node.name for node in self.references.users(self.tree.labels["dev"])}
        self.assertEqual(names, {"user", "endpoint"})


if __name__ == "__main__":
    unittest.main()
