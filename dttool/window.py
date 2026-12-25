"""The application window: tabs, header bar and everything around them."""

from __future__ import annotations

import os

from . import APP_NAME
from .common import add_shortcuts, set_status_class
from .compare_page import ComparePage
from .document import Document
from .page import Page
from .start_page import StartPage
from .view_page import ViewPage

from gi.repository import Adw, Gio, GLib, Gtk

# Actions the current tab carries out.
PAGE_COMMANDS = ("undo", "redo", "save", "save-as", "reload", "swap", "include-dir", "search",
                 "back", "forward")
OPTIONS = {"graph": False, "details": True, "macros": True}


class Window(Adw.ApplicationWindow):
    __gtype_name__ = "DtToolWindow"

    def __init__(self, app: Adw.Application, include_dirs: list[str]):
        super().__init__(application=app, title=APP_NAME, default_width=1360, default_height=860)
        self.include_dirs = list(include_dirs)
        self._closing = False
        self._undo_toast: Adw.Toast | None = None
        self._add_actions()
        self._build()
        self.connect("close-request", self._on_close_request)
        self.new_tab()

    # ── Construction ─────────────────────────────────────────────────────────

    def _add_actions(self) -> None:
        for name, handler in (
            ("new-tab", lambda *_: self.new_tab()),
            ("open", lambda *_: self._browse()),
            ("compare-with", lambda *_: self._compare_with()),
            ("close-tab", lambda *_: self._tabs.close_page(self._tabs.get_selected_page())),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
        for name in PAGE_COMMANDS:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _param, command=name: self.page.commands[command]())
            self.add_action(action)
        for name, default in OPTIONS.items():
            action = Gio.SimpleAction.new_stateful(name, None, GLib.Variant.new_boolean(default))
            action.connect("change-state", self._on_option)
            self.add_action(action)

    def _build(self) -> None:
        self._title = Adw.WindowTitle(title=APP_NAME)
        header = Adw.HeaderBar(title_widget=self._title)

        def button(icon: str, action: str, tip: str, kind=Gtk.Button) -> Gtk.Button:
            return kind(icon_name=icon, action_name=action, tooltip_text=tip)

        def linked(*buttons) -> Gtk.Box:
            box = Gtk.Box()
            box.add_css_class("linked")
            for each in buttons:
                box.append(each)
            return box

        header.pack_start(button("tab-new-symbolic", "win.new-tab", "New tab (Ctrl+T)"))
        header.pack_start(linked(
            button("go-previous-symbolic", "win.back", "Back (Alt+Left)"),
            button("go-next-symbolic", "win.forward", "Forward (Alt+Right)")))
        self._undo = button("edit-undo-symbolic", "win.undo", "Undo (Ctrl+Z)")
        self._redo = button("edit-redo-symbolic", "win.redo", "Redo (Ctrl+Shift+Z)")
        header.pack_start(linked(self._undo, self._redo))
        self._save = button("document-save-symbolic", "win.save", "Save all changes (Ctrl+S)")
        header.pack_start(self._save)

        menu = Gio.Menu()
        for entries in (
            (("New Tab", "win.new-tab"), ("Compare With…", "win.compare-with")),
            (("Save", "win.save"), ("Save Layer As…", "win.save-as"), ("Reload", "win.reload")),
            (("Swap Sides", "win.swap"), ("Add Include Folder…", "win.include-dir")),
            (("Show Graph", "win.graph"), ("Show Source Pane", "win.details"),
             ("Show Macro Values", "win.macros")),
            ((f"About {APP_NAME}", "app.about"),),
        ):
            section = Gio.Menu()
            for label, action in entries:
                section.append(label, action)
            menu.append_section(None, section)
        header.pack_end(Gtk.MenuButton(
            icon_name="open-menu-symbolic", menu_model=menu, primary=True, tooltip_text="Menu"))
        self._graph = button("dt-tool-graph-symbolic", "win.graph",
                             "Show connections as a graph (Ctrl+G)", Gtk.ToggleButton)
        header.pack_end(self._graph)

        self._problem_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._problem_list.connect("row-activated", self._on_problem_activated)
        self._problem_popover = Gtk.Popover(child=Gtk.ScrolledWindow(
            child=self._problem_list, propagate_natural_height=True, max_content_height=400,
            width_request=460, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self._problems = Gtk.MenuButton(popover=self._problem_popover, visible=False,
                                        tooltip_text="Problems found while parsing")
        self._problem_items: list = []
        header.pack_end(self._problems)

        self._banner = Adw.Banner(button_label="Add Include Folder…", action_name="win.include-dir")
        self._tabs = Adw.TabView()
        # Leave Ctrl+PageUp and the like to it, but not keys the editor needs.
        self._tabs.remove_shortcuts(Adw.TabViewShortcuts.CONTROL_HOME | Adw.TabViewShortcuts.CONTROL_END
                                    | Adw.TabViewShortcuts.CONTROL_SHIFT_HOME
                                    | Adw.TabViewShortcuts.CONTROL_SHIFT_END)
        self._tabs.connect("notify::selected-page", lambda *_: self._on_tab_switched())
        self._tabs.connect("close-page", self._on_close_page)
        self._toasts = Adw.ToastOverlay(child=self._tabs)

        view = Adw.ToolbarView(content=self._toasts)
        view.add_top_bar(header)
        view.add_top_bar(Adw.TabBar(view=self._tabs))
        view.add_top_bar(self._banner)
        self.set_content(view)
        # Not application-wide accelerators, so that text fields get to undo first.
        add_shortcuts(self, {"<Control>z": "win.undo", "<Control><Shift>z": "win.redo",
                             "<Control>y": "win.redo"})

    # ── Tabs ─────────────────────────────────────────────────────────────────

    @property
    def page(self) -> Page | None:
        selected = self._tabs.get_selected_page()
        return selected.get_child() if selected else None

    def pages(self) -> list[Page]:
        return [self._tabs.get_nth_page(i).get_child() for i in range(self._tabs.get_n_pages())]

    def _add(self, page: Page) -> None:
        """Show a page in a tab, taking the place of an unused start page."""
        previous = self._tabs.get_selected_page()
        page.connect("changed", lambda changed: self._on_page_changed(changed))
        if isinstance(page, ViewPage):
            page.connect("open-file", lambda _page, path: self.open([path]))
            page.connect("show-graph", lambda _page: self.set_option("graph", True))
        tab = self._tabs.add_page(page, previous)
        for name in OPTIONS:
            page.set_option(name, self._option(name))
        self._tabs.set_selected_page(tab)
        if previous and isinstance(previous.get_child(), StartPage) and not isinstance(page, StartPage):
            self._tabs.close_page(previous)
        self._on_page_changed(page)

    def new_tab(self, first: str = "") -> StartPage:
        page = StartPage(self._current_file(), first)
        page.connect("open", lambda _page, one, two: self.open([one, two] if two else [one]))
        self._add(page)
        page.focus()
        return page

    def open(self, files: list[str], overlays: list[str] = ()) -> bool:
        """Open one file in a tab, or compare two."""
        try:
            if len(files) == 2:
                page = ComparePage(*map(os.path.abspath, files), self.include_dirs)
            else:
                page = ViewPage(Document(files[0], list(overlays), self.include_dirs))
        except OSError as error:
            self.toast(f"Cannot open {os.path.basename(error.filename or files[0])}: {error.strerror}")
            return False
        self._add(page)
        return True

    def _current_file(self) -> str | None:
        page = self.page
        return page.document.layers[0] if isinstance(page, ViewPage) else None

    def _browse(self) -> None:
        page = self.page if isinstance(self.page, StartPage) else self.new_tab()
        page.browse()

    def _compare_with(self) -> None:
        self.new_tab(self._current_file() or "")

    def _on_tab_switched(self) -> None:
        self.dismiss_undo()
        if self.page:
            self._on_page_changed(self.page)

    def _on_page_changed(self, page: Page) -> None:
        """Bring titles, buttons and the banner in line with a page."""
        tab = self._tabs.get_page(page)
        modified = page.modified_files()
        tab.set_title(("● " if modified else "") + page.title)
        tab.set_tooltip(GLib.markup_escape_text(page.subtitle))
        if page is not self.page:
            return
        start = isinstance(page, StartPage)
        self._title.set_title(APP_NAME if start else page.title)
        self._title.set_subtitle(page.subtitle + (f"  ·  {len(modified)} unsaved" if modified else ""))
        self.set_title(APP_NAME if start else f"{page.title} – {APP_NAME}")
        for name in PAGE_COMMANDS:
            self.lookup_action(name).set_enabled(name in page.commands and page.can(name))
        self.lookup_action("graph").set_enabled(isinstance(page, ViewPage))
        self.lookup_action("compare-with").set_enabled(isinstance(page, ViewPage))
        if isinstance(page, ViewPage):
            undo, redo = page.document.undo_action, page.document.redo_action
            self._undo.set_tooltip_text(f"Undo {undo.lower()} (Ctrl+Z)" if undo else "Undo (Ctrl+Z)")
            self._redo.set_tooltip_text(
                f"Redo {redo.lower()} (Ctrl+Shift+Z)" if redo else "Redo (Ctrl+Shift+Z)")
        self._show_problems(page)

    def _show_problems(self, page: Page) -> None:
        missing = getattr(page, "missing", [])
        if missing:
            count = "1 include file" if len(missing) == 1 else f"{len(missing)} include files"
            names = ", ".join(missing[:3]) + ("…" if len(missing) > 3 else "")
            self._banner.set_title(f"{count} not found: {names}")
        self._banner.set_revealed(bool(missing))

        items = page.problems()
        if items != self._problem_items:
            self._problem_items = items
            self._problem_list.remove_all()
            for _tree, problem in items:
                self._problem_list.append(Adw.ActionRow(
                    title=GLib.markup_escape_text(problem.message),
                    subtitle=GLib.markup_escape_text(str(problem.location)), activatable=True))
            self._problems.set_child(Adw.ButtonContent(
                icon_name="dialog-warning-symbolic", label=str(len(items))))
            set_status_class(self._problems, "unresolved")
        self._problems.set_visible(bool(items))

    def _on_problem_activated(self, _list, row) -> None:
        self._problem_popover.popdown()
        self.set_option("details", True)
        self.page.show_problem(*self._problem_items[row.get_index()])

    # ── Options ──────────────────────────────────────────────────────────────

    def _option(self, name: str) -> bool:
        return self.lookup_action(name).get_state().get_boolean()

    def set_option(self, name: str, value: bool) -> None:
        self.lookup_action(name).change_state(GLib.Variant.new_boolean(value))

    def _on_option(self, action, value) -> None:
        action.set_state(value)
        for page in self.pages():
            page.set_option(action.get_name(), value.get_boolean())

    def toast(self, message: str, undo: bool = False) -> None:
        toast = Adw.Toast(title=GLib.markup_escape_text(message))
        if undo:
            self.dismiss_undo()
            self._undo_toast = toast
            toast.set_button_label("Undo")
            toast.set_action_name("win.undo")
        self._toasts.add_toast(toast)

    def dismiss_undo(self) -> None:
        """Drop an "Undo" offer that would now undo something else."""
        if self._undo_toast:
            self._undo_toast.dismiss()
            self._undo_toast = None

    # ── Closing ──────────────────────────────────────────────────────────────

    def _ask_to_save(self, pages: list[Page], proceed, cancel) -> None:
        """Let the user save, discard or cancel; then run one of the callbacks."""
        names = [os.path.basename(path) for page in pages for path in page.modified_files()]
        dialog = Adw.AlertDialog(
            heading="Save Changes?",
            body="These files have unsaved changes:\n" + "\n".join(dict.fromkeys(names)))
        for response, label in (("cancel", "Cancel"), ("discard", "Discard"), ("save", "Save")):
            dialog.add_response(response, label)
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")

        def respond(_dialog, response: str) -> None:
            if response == "save":
                remaining = list(pages)

                def following() -> None:
                    if remaining:
                        remaining.pop(0).save(following)
                    else:
                        proceed()

                # Stay open for now: saving may ask for names and be cancelled.
                cancel()
                following()
            elif response == "discard":
                proceed()
            else:
                cancel()

        dialog.connect("response", respond)
        dialog.present(self)

    def _on_close_page(self, tabs: Adw.TabView, tab: Adw.TabPage) -> bool:
        page = tab.get_child()

        def finish() -> None:
            if tabs.get_n_pages() == 1 and not self._closing:
                if isinstance(page, StartPage):
                    self.close()
                    return
                self.new_tab()

        if page.modified_files() and not getattr(page, "discard", False):
            tabs.close_page_finish(tab, False)

            def proceed() -> None:
                page.discard = True
                tabs.close_page(tab)

            self._tabs.set_selected_page(tab)
            self._ask_to_save([page], proceed, lambda: None)
            return True
        finish()
        tabs.close_page_finish(tab, True)
        return True

    def _on_close_request(self, _window) -> bool:
        pages = [page for page in self.pages() if page.modified_files()]
        if self._closing or not pages:
            return False

        def proceed() -> None:
            self._closing = True
            self.close()

        self._ask_to_save(pages, proceed, lambda: None)
        return True
