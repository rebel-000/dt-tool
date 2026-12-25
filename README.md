# DT Tool

A native GTK editor for device tree sources (`.dts`, `.dtsi`, overlays). It shows
the final tree together with where every value came from and what it replaced,
edits it in place, draws what is connected to what, and compares two trees.

![A board with two overlays: layers and tree, connection graph, properties, history and source](docs/open.png)

![Two boards compared: differing values side by side, common values once](docs/compare.png)

```bash
./dt-tool                                  # start with an empty tab
./dt-tool board.dts
./dt-tool board.dts -a one.dts -a two.dts  # with overlays on top, in this order
./dt-tool old.dts new.dts                  # compare
./dt-tool board.dts -I path/to/include     # extra include folder
```

`./install.sh` adds it to the application menu and to `~/.local/bin`
(`./install.sh --remove` undoes that).

It can also be installed as a Python package, into an environment that sees the
system's PyGObject:

```bash
python3 -m venv --system-site-packages ~/.local/share/dt-tool-venv
~/.local/share/dt-tool-venv/bin/pip install .
```

`uv` does not look at system packages and would compile PyGObject; use
`uv pip install --no-deps .` in such an environment instead.

## Requirements

Python 3.11+ and system libraries only, no pip packages:

- Fedora: `sudo dnf install python3-gobject gtk4 libadwaita gtksourceview5`
- Debian/Ubuntu: `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gtksource-5`

## Editing

- **Layers** (top left) lists the opened file and the overlays on top of it. Edits go
  to the selected layer, and the tree shows everything up to it. Drag overlays to
  reorder them. To leave a board file alone, add a new overlay and edit there.
- Double-click a value, property name, node name or label to edit it. Enter saves,
  Esc cancels, Shift+Enter starts a new line in a value. Suggestions (labels after
  `&`, macros, values used elsewhere) appear while typing; Tab accepts one,
  Ctrl+Space asks for them.
- Files pulled in with `#include` stay untouched: changing an inherited value writes
  an override into the selected layer. To change the original instead, double-click
  its entry in the history, below the properties.
- Right-click nodes, properties, history entries, layers and graph boxes for more.
- Nothing is written to disk before you save. Undo also covers adding, removing and
  reordering overlays.

The graph shows the selected node with its users on the left and what it uses on
the right. Click a box to select that node, double-click to centre on it, drag to
move, Ctrl+scroll to zoom. Hover a box for the properties behind a connection.

| Keys | |
|---|---|
| Ctrl+T, Ctrl+W, Ctrl+O | new tab, close tab, open |
| Ctrl+S, Ctrl+Shift+S | save all changes, save layer as |
| Ctrl+Z, Ctrl+Shift+Z | undo, redo |
| F2, Insert, Delete, Ctrl+D | rename, add, delete, duplicate the selected node or property |
| Enter | edit the selected property's value |
| Ctrl+X, Ctrl+C, Ctrl+V | cut, copy, paste as device tree source |
| Ctrl+F, Alt+←, Alt+→ | search, back, forward |
| Ctrl+G, F9, F5 | graph, source pane, reload |

## Good to know

- The folder containing `dt-bindings` is found automatically when it sits above the
  opened file, either directly or as `include/dt-bindings` as in the kernel.
- `#if`/`#ifdef` are evaluated. Macros in values are kept readable and their
  definitions are shown below the value instead.
- `●` overridden or changed, `✕` deleted, `+` added, `−` removed,
  `?` a reference whose target is not in the loaded files.
- Overlays cannot delete anything from the tree below them, so in an overlay use
  "Disable" on a node instead.
- Values are checked for syntax only. The tool does not know the bindings, so it
  is still worth compiling the result with `dtc`.

## Code

| File in `dttool/` | Purpose |
|---|---|
| `preprocessor.py` | includes, conditionals, macros, source locations |
| `parser.py`, `model.py` | device tree grammar; nodes and properties with history |
| `edit.py`, `document.py` | changes as small text replacements; layers, undo, saving |
| `diff.py`, `graph.py` | comparison of two trees; references and graph layout |
| `window.py`, `*_page.py` | tabs, and what goes in them |
| `*_panel.py`, `details.py`, `graph_view.py`, `inline_edit.py` | parts of a tab |

Tests: `python3 -m unittest discover tests`.

## License

[MIT](LICENSE)
