"""Draws the connections of a node; click to select, double-click to follow."""

from __future__ import annotations

from .common import on_theme_changed
from .graph import CHILD_INDENT, HEIGHT, WIDTH, Edge, Graph, Item, References, build
from .model import Node

from gi.repository import Adw, Gdk, GObject, Graphene, Gsk, Gtk, Pango

MIN_SCALE, MAX_SCALE = 0.25, 2.0


def _faded(color: Gdk.RGBA, alpha: float) -> Gdk.RGBA:
    result = color.copy()
    result.alpha *= alpha
    return result


class GraphCanvas(Gtk.Widget):
    __gtype_name__ = "DtToolGraphCanvas"
    __gsignals__ = {
        "node-clicked": (GObject.SignalFlags.RUN_FIRST, None, (object, bool)),  # node, follow
        "more-clicked": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "menu": (GObject.SignalFlags.RUN_FIRST, None, (object, float, float)),
    }

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True, overflow=Gtk.Overflow.HIDDEN, has_tooltip=True)
        self.graph = Graph()
        self.selected: Node | None = None
        self._scale, self._x, self._y = 1.0, 0.0, 0.0       # canvas origin in widget units
        self._fit_pending = False
        self._pointer = (0.0, 0.0)

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        self.add_controller(drag)
        click = Gtk.GestureClick()
        click.connect("released", self._on_click)
        self.add_controller(click)
        menu = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        menu.connect("pressed", self._on_menu)
        self.add_controller(menu)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        self.add_controller(motion)
        self.connect("query-tooltip", self._on_tooltip)
        on_theme_changed(self, self.queue_draw)

    def show(self, graph: Graph, selected: Node | None, fit: bool) -> None:
        self.graph, self.selected = graph, selected
        if fit:
            self.fit()
        self.queue_draw()

    def fit(self) -> None:
        """Show the whole graph if that stays readable, else its middle."""
        width, height = self.get_width(), self.get_height()
        if not width or not height:
            self._fit_pending = True
            return
        self._fit_pending = False
        if not self.graph.items:
            return
        left, top, right, bottom = self.graph.bounds()
        margin = 36
        scale = min(width / (right - left + margin), height / (bottom - top + 2 * margin))
        self._scale = min(max(scale, 0.6), 1.0)
        middle_x, middle_y = (left + right) / 2, (top + bottom) / 2
        if scale < 0.6:
            middle_x, middle_y = WIDTH / 2, HEIGHT / 2
        self._x = width / 2 - middle_x * self._scale
        self._y = height / 2 - middle_y * self._scale
        self.queue_draw()

    def do_size_allocate(self, _width: int, _height: int, _baseline: int) -> None:
        if self._fit_pending:
            self.fit()

    # ── Pointer ──────────────────────────────────────────────────────────────

    def item_at(self, x: float, y: float) -> Item | None:
        x, y = (x - self._x) / self._scale, (y - self._y) / self._scale
        for item in self.graph.items:
            if item.x <= x <= item.x + WIDTH and item.y <= y <= item.y + HEIGHT:
                return item
        return None

    def center_of(self, item: Item) -> tuple[float, float]:
        """Where an item is drawn, in widget coordinates."""
        return ((item.x + WIDTH / 2) * self._scale + self._x,
                (item.y + HEIGHT / 2) * self._scale + self._y)

    def _on_click(self, _gesture, presses: int, x: float, y: float) -> None:
        item = self.item_at(x, y)
        if item is None:
            return
        if item.node is None:
            self.emit("more-clicked", item)
        else:
            self.emit("node-clicked", item.node, presses >= 2)

    def _on_menu(self, gesture, _presses, x: float, y: float) -> None:
        item = self.item_at(x, y)
        if item and item.node:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.emit("menu", item.node, x, y)

    def _on_drag_begin(self, _gesture, _x, _y) -> None:
        self._drag_origin = (self._x, self._y)

    def _on_drag_update(self, gesture, dx: float, dy: float) -> None:
        if abs(dx) + abs(dy) > 6:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)   # no longer a click
        self._x, self._y = self._drag_origin[0] + dx, self._drag_origin[1] + dy
        self.queue_draw()

    def _on_scroll(self, controller, dx: float, dy: float) -> bool:
        if controller.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK:
            self.zoom(1.15 ** -dy, *self._pointer)
        else:
            unit = 1 if controller.get_unit() == Gdk.ScrollUnit.SURFACE else 60
            self._x -= dx * unit
            self._y -= dy * unit
            self.queue_draw()
        return True

    def zoom(self, factor: float, x: float | None = None, y: float | None = None) -> None:
        x = self.get_width() / 2 if x is None else x
        y = self.get_height() / 2 if y is None else y
        scale = min(max(self._scale * factor, MIN_SCALE), MAX_SCALE)
        self._x = x - (x - self._x) * scale / self._scale
        self._y = y - (y - self._y) * scale / self._scale
        self._scale = scale
        self.queue_draw()

    def _on_motion(self, _controller, x: float, y: float) -> None:
        self._pointer = (x, y)
        self.set_cursor_from_name("pointer" if self.item_at(x, y) else None)

    def _on_tooltip(self, _widget, x, y, _keyboard, tooltip) -> bool:
        item = self.item_at(x, y)
        if item is None or item.node is None:
            return False
        lines = [item.node.path]
        for edge in self.graph.edges:
            if edge.names and item in (edge.source, edge.target):
                other = edge.target if item is edge.source else edge.source
                verb = ("connected to" if edge.mutual else
                        "uses" if item is edge.source else "used by")
                lines.append(f"{verb} {other.title}: {', '.join(edge.names)}")
        tooltip.set_text("\n".join(lines[:14]))
        return True

    # ── Drawing ──────────────────────────────────────────────────────────────

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        style = Adw.StyleManager.get_default()
        text = self.get_color()
        accent = style.get_accent_color_rgba()
        paper = Gdk.RGBA()
        paper.parse("#2a2a2d" if style.get_dark() else "#ffffff")

        snapshot.save()
        snapshot.translate(Graphene.Point().init(self._x, self._y))
        snapshot.scale(self._scale, self._scale)
        chosen = next((i for i in self.graph.items if i.node is self.selected), None)
        for front in (False, True):         # edges of the selected node on top
            for edge in self.graph.edges:
                if (chosen in (edge.source, edge.target)) == front:
                    self._draw_edge(snapshot, edge, accent if front and edge.names else _faded(text, 0.35))
        for item in self.graph.items:
            self._draw_item(snapshot, item, item is chosen, text, accent, paper)
        snapshot.restore()

        users = any(i.kind == "user" for i in self.graph.items)
        used = any(i.kind == "used" for i in self.graph.items)
        for shown, title, align in ((users, "← used by", 0), (used, "uses →", 1)):
            if shown:
                layout = self.create_pango_layout(title)
                width, _height = layout.get_pixel_size()
                snapshot.save()
                snapshot.translate(Graphene.Point().init(
                    12 if align == 0 else self.get_width() - width - 12, 8))
                snapshot.append_layout(layout, _faded(text, 0.55))
                snapshot.restore()

    @staticmethod
    def _draw_edge(snapshot, edge: Edge, color: Gdk.RGBA) -> None:
        a, b = edge.source, edge.target
        path = Gsk.PathBuilder()
        stroke = Gsk.Stroke(1.5)
        if edge.names or "more" in (a.kind, b.kind) and b.x != a.x + CHILD_INDENT:
            # Leave and enter on the sides that face each other; +1 is the right side.
            out = -1 if b.x + WIDTH < a.x else 1
            into = -1 if b.x > a.x + WIDTH else 1
            x1, y1 = a.x + (WIDTH if out > 0 else 0), a.y + HEIGHT / 2
            x2, y2 = b.x + (WIDTH if into > 0 else 0), b.y + HEIGHT / 2
            bend = max(abs(x2 - x1) / 2, 40)
            path.move_to(x1 + (5 * out if edge.mutual else 0), y1)
            path.cubic_to(x1 + bend * out, y1, x2 + bend * into, y2, x2 + 5 * into, y2)
            snapshot.append_stroke(path.to_path(), stroke, color)
            heads = [(x2, y2, into)] if edge.names else []
            if edge.mutual:
                heads.append((x1, y1, out))
            for x, y, side in heads:
                head = Gsk.PathBuilder()
                head.move_to(x, y)
                head.line_to(x + 8 * side, y - 4)
                head.line_to(x + 8 * side, y + 4)
                head.close()
                snapshot.append_fill(head.to_path(), Gsk.FillRule.WINDING, color)
            return
        stroke.set_dash([4, 3])             # parent and child, not a reference
        x = a.x + 14
        if b.kind == "center":
            path.move_to(x, a.y + HEIGHT)
            path.line_to(x, b.y)
        else:
            path.move_to(x, a.y + HEIGHT)
            path.line_to(x, b.y + HEIGHT / 2)
            path.line_to(b.x, b.y + HEIGHT / 2)
        snapshot.append_stroke(path.to_path(), stroke, color)

    def _draw_item(self, snapshot, item: Item, chosen: bool, text, accent, paper) -> None:
        area = Graphene.Rect().init(item.x, item.y, WIDTH, HEIGHT)
        outline = Gsk.RoundedRect()
        outline.init_from_rect(area, 8)
        dim = item.node is not None and item.node.value("status") in ('"disabled"', '"fail"')
        if item.kind != "more":
            snapshot.push_rounded_clip(outline)
            snapshot.append_color(paper, area)
            if item.kind == "center":
                snapshot.append_color(_faded(accent, 0.22), area)
            snapshot.pop()
        border = accent if chosen else _faded(text, 0.12 if item.kind == "more" else 0.3)
        width = 2 if chosen else 1
        snapshot.append_border(outline, [width] * 4, [border] * 4)

        subtitle = item.subtitle + ("  · disabled" if dim else "")
        for line, content in enumerate((item.title, subtitle)):
            if not content:
                continue
            layout = self.create_pango_layout(content)
            layout.set_width((WIDTH - 20) * Pango.SCALE)
            layout.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            font = self.get_pango_context().get_font_description().copy()
            font.set_weight(Pango.Weight.SEMIBOLD if line == 0 else Pango.Weight.NORMAL)
            if line:
                font.set_size(int(font.get_size() * 0.82))
            layout.set_font_description(font)
            height = layout.get_pixel_size()[1]
            y = item.y + (6 if line == 0 else HEIGHT - height - 6)
            if not subtitle:
                y = item.y + (HEIGHT - height) / 2
            snapshot.save()
            snapshot.translate(Graphene.Point().init(item.x + 10, y))
            snapshot.append_layout(layout, _faded(text, (0.5 if dim else 1) * (0.65 if line else 1)))
            snapshot.restore()


class GraphPanel(Gtk.Overlay):
    """The canvas with its controls."""

    __gtype_name__ = "DtToolGraphPanel"
    __gsignals__ = {
        "node-selected": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "menu": (GObject.SignalFlags.RUN_FIRST, None, (object, float, float)),
    }

    def __init__(self):
        super().__init__()
        self._references: References | None = None
        self._center: Node | None = None
        self._limits: dict[tuple, int] = {}

        self.canvas = GraphCanvas()
        self.canvas.connect("node-clicked", self._on_clicked)
        self.canvas.connect("more-clicked", self._on_more)
        self.canvas.connect("menu", lambda _canvas, *args: self.emit("menu", *args))
        self.set_child(self.canvas)

        self._steps = Gtk.DropDown.new_from_strings(["1 step", "2 steps", "3 steps"])
        self._steps.set_tooltip_text("How far to follow the connections")
        self._steps.connect("notify::selected", lambda *_: self._rebuild(fit=True))
        controls = Gtk.Box(spacing=6, halign=Gtk.Align.END, valign=Gtk.Align.END,
                           margin_end=12, margin_bottom=12)
        controls.append(self._steps)
        buttons = Gtk.Box()
        buttons.add_css_class("linked")
        for icon, tip, handler in (
                ("zoom-out-symbolic", "Zoom out", lambda *_: self.canvas.zoom(1 / 1.25)),
                ("zoom-fit-best-symbolic", "Fit", lambda *_: self.canvas.fit()),
                ("zoom-in-symbolic", "Zoom in (Ctrl+scroll)", lambda *_: self.canvas.zoom(1.25))):
            button = Gtk.Button(icon_name=icon, tooltip_text=tip)
            button.connect("clicked", handler)
            buttons.append(button)
        controls.append(buttons)
        self.add_overlay(controls)

    def show_tree(self, references: References, node: Node) -> None:
        """Refresh after the tree changed, keeping the view where it was."""
        self._references = references
        same = self._center is not None and self._center.path == node.path
        self._center = node
        self._rebuild(fit=not same)

    def select(self, node: Node) -> None:
        """Follow a selection made elsewhere, or mark one made here."""
        if any(item.node is node for item in self.canvas.graph.items):
            self.canvas.selected = node
            self.canvas.queue_draw()
        else:
            self.center_on(node)

    def center_on(self, node: Node) -> None:
        self._center = node
        self._limits.clear()
        self._rebuild(fit=True)

    def _rebuild(self, fit: bool, selected: Node | None = None) -> None:
        if self._references and self._center:
            graph = build(self._references, self._center, self._steps.get_selected() + 1, self._limits)
            self.canvas.show(graph, selected or self._center, fit)

    def _on_clicked(self, _canvas, node: Node, follow: bool) -> None:
        if follow:
            self.center_on(node)
        else:
            self.canvas.selected = node
            self.canvas.queue_draw()
        self.emit("node-selected", node)

    def _on_more(self, _canvas, item: Item) -> None:
        key, limit = item.expands
        self._limits[key] = limit + 40
        self._rebuild(fit=False, selected=self.canvas.selected)
