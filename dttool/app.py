"""Command line and application entry point."""

from __future__ import annotations

import argparse
import os
import sys

from . import APP_ID, APP_NAME, __version__


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="dt-tool",
        description="View and edit a device tree source with its overlays, or compare two.",
        epilog="The folder holding dt-bindings is found automatically when it is above the file.")
    parser.add_argument("files", nargs="*", metavar="FILE",
                        help="a .dts/.dtsi file to open, or two files to compare")
    parser.add_argument("-a", "--overlay", action="append", default=[], metavar="FILE",
                        help="apply an overlay on top of the opened file (repeatable, in order)")
    parser.add_argument("-I", "--include-dir", action="append", default=[], metavar="DIR",
                        help="add a folder to the include search path (repeatable)")
    parser.add_argument("--diff-with", metavar="FILE", help="same as giving a second FILE")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    args = parser.parse_args(argv)
    if args.diff_with:
        args.files.append(args.diff_with)
    if args.diff_with and len(args.files) < 2:
        parser.error("--diff-with needs a file to compare against")
    if len(args.files) > 2:
        parser.error("at most two files can be given")
    if args.overlay and len(args.files) != 1:
        parser.error("--overlay needs exactly one FILE to apply to")
    for path in (*args.files, *args.overlay):
        if not os.path.isfile(path):
            parser.error(f"no such file: {path}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(sys.argv[1:] if argv is None else argv)
    try:
        from .common import GLib
        from .details import DATA_DIR
        from .window import Window
        from gi.repository import Adw, Gdk, Gio, Gtk
    except (ImportError, ValueError) as error:
        print(f"dt-tool: missing system library: {error}\n"
              "Fedora:        sudo dnf install python3-gobject gtk4 libadwaita gtksourceview5\n"
              "Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 "
              "gir1.2-gtksource-5", file=sys.stderr)
        return 1

    if Gdk.Display.get_default() is None:
        print("dt-tool: no graphical display available", file=sys.stderr)
        return 1

    GLib.set_application_name(APP_NAME)
    GLib.set_prgname(APP_ID)
    app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)

    def on_startup(_app) -> None:
        icons = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        icons.add_search_path(os.path.join(DATA_DIR, "icons"))
        Gtk.Window.set_default_icon_name(APP_ID)
        for action, keys in {
            "win.new-tab": ["<Control>t"], "win.open": ["<Control>o"],
            "win.close-tab": ["<Control>w"], "win.save": ["<Control>s"],
            "win.save-as": ["<Control><Shift>s"], "win.reload": ["F5", "<Control>r"],
            "win.search": ["<Control>f"], "win.graph": ["<Control>g"], "win.details": ["F9"],
            "win.back": ["<Alt>Left"], "win.forward": ["<Alt>Right"], "app.quit": ["<Control>q"],
        }.items():
            app.set_accels_for_action(action, keys)
        for name, handler in (("quit", lambda *_: app.get_active_window().close()), ("about", on_about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            app.add_action(action)

    def on_about(*_args) -> None:
        Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID, version=__version__,
                        comments="Explore, edit and compare device tree sources.",
                        ).present(app.get_active_window())

    def on_activate(_app) -> None:
        window = Window(app, args.include_dir)
        if args.files:
            window.open(args.files, args.overlay)
        window.present()

    app.connect("startup", on_startup)
    app.connect("activate", on_activate)
    return app.run([])
