"""Interactive terminal interface for agent-auto-approve."""

import asyncio
import os
import time
from contextlib import suppress
from functools import lru_cache
from itertools import cycle
from pathlib import Path
from threading import Event, Lock

from prompt_toolkit.application import Application, get_app, get_app_session, run_in_terminal
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import ConditionalContainer, Dimension, DynamicContainer, Float, FloatContainer, HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import Box, Button, Dialog, Label, RadioList, TextArea

import codex_approval_hook as hooks
from agent_auto_approve_catalog import Catalog, global_locations, location_key, project_location, scan


AGENT_CHOICES = [(agent, agent.name) for agent in hooks.AGENTS.values()]
AGENT_DIRECTORIES = {agent.directory for agent in hooks.AGENTS.values()}
MODE_NAMES = {True: "Workspace only", False: "All requests"}
MODE_CHOICES = list(MODE_NAMES.items())
START_CHOICES = [
    ("l", "Run once", "Auto-approve for one session."),
    ("a", "Add a hook", "Keep auto-approval on until you remove it."),
]
CONTROL_CHARACTERS = {**dict.fromkeys(range(32), "?"), **dict.fromkeys(range(127, 160), "?")}
SCAN_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SCAN_FRAME_INTERVAL = 0.1
DIALOG_WIDTH = 72
DIALOG_INSET = 6  # Borders, padding and a two-cell safety margin.
DIALOG_CHROME = 7  # Two borders, padding, buttons and the keyboard footer.
HISTORY_PAGE_SIZE = 50
COLUMN_GAP = "  "
HISTORY_COLUMNS = (14, 19, 8)  # Date and time, request_permissions, decision
HISTORY_PREFIX = sum(HISTORY_COLUMNS) + 3 * len(COLUMN_GAP)
HISTORY_FULL_WIDTH = HISTORY_PREFIX + 19  # Longest built-in reason


def terminal_style(depth):
    # Leave the main canvas on the user's terminal theme. Give floating
    # dialogs their own matching foreground and background colors.
    limited = depth in (ColorDepth.DEPTH_1_BIT, ColorDepth.DEPTH_4_BIT)
    panel = "bg:ansiblack fg:ansiwhite" if limited else "bg:#202733 fg:#d7dfe9"
    field = "bg:ansiblack fg:ansiwhite" if limited else "bg:#151c26 fg:#e0e8f0"
    accent = "ansicyan" if limited else "#87d7d7"
    muted = "ansiwhite" if limited else "#b0c1d2"
    highlight = "bg:ansiblue fg:ansiwhite" if limited else "bg:#164957 fg:#e4f6f5"
    warning = "ansiyellow" if limited else "#ffd787"
    danger = "ansired" if limited else "#ffafaf"
    selected = "noreverse bold " + highlight
    if depth == ColorDepth.DEPTH_1_BIT:
        selected = "noreverse bold underline fg:default bg:default"
    return Style.from_dict({
        "heading": "bold",
        "labels": "bold ansicyan",
        "rule": "ansibrightblack",
        "selected": selected,
        "warning": "ansiyellow",
        "paused": "bold",
        "error": "ansired",
        "keys": "bold ansicyan",
        "dialog.body": panel,
        "dialog frame.border": "ansicyan" if limited else "#608092",
        "dialog frame.label": "bold " + accent,
        "dialog.body text-area": field,
        "dialog.body text-area last-line": "nounderline",
        "dialog.body hint": muted,
        "dialog.body scrollbar.background": field,
        "dialog.body scrollbar.button": highlight,
        "dialog.body scrollbar.arrow": panel,
        "dialog.body current": "bold " + accent,
        "dialog.body section": "bold " + accent,
        "dialog.body caution": "bold " + warning,
        "dialog.body danger": "bold " + danger,
        "dialog.body choice-focus radio-selected": selected,
        "dialog.body button.danger": danger,
        "dialog.body radio-checked": accent,
        "dialog.body button.arrow": "nobold",
        "dialog.body button.focused": selected + " underline",
        "shadow": "bg:default",
    })


def safe_text(value):
    return str(value).translate(CONTROL_CHARACTERS)


def short_path(path):
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def mode_help(modes):
    def description():
        if modes.current_value:
            return [("class:hint", "Only verified paths in the workspace.")]
        return [("class:caution", "Includes paths outside the workspace.")]
    return Label(description)


def choice_list(items, default=None, *, menu=False):
    # A checked value stays visible when Tab moves to another group. Only
    # the group receiving arrow keys gets the filled selection background.
    choices = RadioList(items, default=default, select_on_focus=True, show_scrollbar=False,
                        open_character="", close_character="", select_character="›" if menu else "●",
                        show_cursor=False)
    choices.window.style = lambda: "class:choice-focus" if get_app().layout.has_focus(choices) else ""
    # In prompt_toolkit 3.0, paging and typing an initial can move the cursor
    # without updating current_value. Keep the hint and pending action in sync.
    bindings = choices.control.key_bindings
    for key in (Keys.PageUp, Keys.PageDown, Keys.Any):
        navigate = bindings.get_bindings_for_keys((key,))[-1].handler

        @bindings.add(key)
        def move(event, navigate=navigate):
            navigate(event)
            choices._handle_enter()

    return choices


def review_related_hooks(locations, workspace_only, summary):
    rows = list(hooks.inspect_installations(locations, include_empty=True))
    for row in rows:
        if row.error:
            raise ValueError(row.error)
        if not row.registered or row.paused:
            continue
        location = row.location
        summary.append(f"{location.scope.title()} hook ({MODE_NAMES[row.workspace_only]})")
        if not row.script_exists:
            summary.append(("class:danger", "Hook script missing."))
        elif workspace_only and not row.workspace_only:
            summary.append(("class:caution", "May also approve outside this workspace."))
        else:
            summary.append("Both hooks may apply.")
        summary.append(("class:hint", short_path(location.config_path)))
    return rows


def take_cells(chars, width):
    result = []
    for char in chars:
        width -= get_cwidth(char)
        if width < 0:
            break
        result.append(char)
    return "".join(result)


def compact_path(path, width):
    text = safe_text(short_path(path))
    if get_cwidth(text) <= width:
        return text
    # Prefer entire trailing components. A settings filename alone can be
    # identical for every project, so keep the project name ahead of it.
    tail = take_cells(reversed(text), width - 1)[::-1]
    if os.sep not in tail:
        # Distinguish both team-a-production / team-b-production and
        # frontend-production / frontend-staging in a narrow directory cell.
        name = text.rsplit(os.sep, 1)[-1]
        if get_cwidth(name) == width:
            return name
        if get_cwidth(name) > width:
            # Keep a readable suffix such as "production" when possible.
            suffix = name.rsplit("-", 1)[-1]
            split = (width - 1) // 2
            if split < get_cwidth(suffix) <= width - 5:
                split = width - 1 - get_cwidth(suffix)
            head = take_cells(name, split)
            end = take_cells(reversed(name), width - get_cwidth(head) - 1)[::-1]
            return head + "…" + end
        return "…" + tail
    start = tail.index(os.sep)
    if start == 0:
        return "…" + tail
    # Do not discard the project when only the shared settings path follows.
    if tail[start + 1:].split(os.sep, 1)[0] in AGENT_DIRECTORIES:
        return "…" + tail
    suffix = tail[start:]
    prefix = take_cells(text, width - get_cwidth(suffix) - 1).rpartition(os.sep)[0]
    return (prefix + os.sep if prefix else "") + "…" + suffix


def column(text, width):
    text = safe_text(text)
    if get_cwidth(text) > width:
        text = take_cells(text, width - 1) + "…"
    return text + " " * (width - get_cwidth(text))


def directory_cell(row, width):
    directory = row.location.directory
    if row.location.scope == "project":
        directory = directory.parent
    status = ""
    if row.error:
        status = "Read error"
    elif row.cleanup_pending:
        status = "Cleanup pending"
    elif row.registered and not row.script_exists:
        status = "Script missing"
    if not status:
        return compact_path(directory, width)
    if width <= len(status) + 1:
        return status
    return compact_path(directory, width - len(status) - 1) + " " + status


class ScanCancelled(Exception):
    pass


class ScanProgress:
    def __init__(self):
        self._lock = Lock()
        self.cancelled = Event()
        self._visited = 0
        self._directory = None

    def check_cancelled(self):
        if self.cancelled.is_set():
            raise ScanCancelled

    def update(self, directory):
        self.check_cancelled()
        with self._lock:
            self._visited += 1
            self._directory = directory

    def snapshot(self):
        with self._lock:
            return self._visited, self._directory


class TerminalUI:
    def __init__(self, *, input=None, output=None):
        self.output = get_app_session().output if output is None else output
        self.settings_error = ""
        try:
            self.catalog = Catalog.load()
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.catalog = Catalog(auto_scan=False)
            self.settings_error = f"Could not read settings: {error}"
        self.cached = bool(self.catalog.rows)
        self.scanning = None
        self.rescan_after_change = False
        self.working = False
        self.rows = []
        self.marked = set()
        self.filtering = False
        self.filter_input = TextArea(prompt=" Filter  ", multiline=False, height=1)
        self.filter_input.buffer.on_text_changed += self.apply_filter
        self.index = 0
        self.start_index = 0
        self.scan_progress = None
        self.scan_frame = SCAN_FRAMES[0]
        self.notice = self.settings_error
        self.busy = False
        self.dialog = None
        self.dialog_buttons = []
        self.dismiss_dialog = None
        self.empty_float = Window(height=0, width=0)
        self.dialog_hints = None
        self.table = FormattedTextControl(
            self.table_text, focusable=True,
            get_cursor_position=lambda: Point(0, 2 + 3 * self.start_index if self.show_start else self.index),
        )
        body = HSplit([
            Window(FormattedTextControl(self.heading_text), height=2, wrap_lines=False),
            ConditionalContainer(self.filter_input, filter=Condition(lambda: self.filtering or bool(self.filter_input.text))),
            ConditionalContainer(Window(FormattedTextControl(self.column_headers), height=1, style="class:labels"),
                                 filter=Condition(lambda: bool(self.rows))),
            ConditionalContainer(Window(height=1, char="─", style="class:rule"),
                                 filter=Condition(lambda: bool(self.rows) and self.output.get_size().rows >= 18)),
            Window(self.table, always_hide_cursor=True, wrap_lines=False, dont_extend_height=True),
            Window(height=lambda: Dimension.exact(int(bool(self.rows))), char="─", style="class:rule"),
            Window(FormattedTextControl(self.detail_text), height=Dimension(max=4), wrap_lines=True,
                   dont_extend_height=True),
            Window(),
            Window(FormattedTextControl(self.notice_text), height=Dimension(max=2), wrap_lines=True,
                   dont_extend_height=True),
        ])
        # Keep the footer outside the overlay. A tall dialog must not obscure
        # its own shortcuts or leave unrelated rows visible beside its frame.
        backdrop = Window()
        content = FloatContainer(
            DynamicContainer(lambda: backdrop if self.dialog else body),
            [Float(content=DynamicContainer(self.dialog_content))],
        )
        footer = Window(FormattedTextControl(self.key_hints), wrap_lines=False,
                        height=lambda: Dimension.exact(1 + sum(t.count("\n") for _, t in self.key_hints())))
        self.app = Application(
            layout=Layout(HSplit([content, footer]), focused_element=self.table),
            full_screen=True, key_bindings=self.bindings(), input=input, output=self.output,
            style=terminal_style(self.output.get_default_color_depth()),
        )
        self.apply_filter()
        self.filter_input.text = self.catalog.query
        self.restore_selection(self.catalog.selected)
        self.app.pre_run_callables.append(self.startup)

    @property
    def all_rows(self):
        return self.catalog.rows

    def startup(self):
        if not self.cached or not self.catalog.auto_scan:
            self.recheck_locations()
        if self.catalog.auto_scan:
            self.start_scan()
        else:
            self.notice = self.settings_error or "Auto scan is off. Press r to discover new hooks."

    def save(self):
        if self.settings_error:
            return
        self.catalog.query = self.filter_input.text
        self.catalog.selected = location_key(self.rows[self.index].location) if self.rows else []
        try:
            self.catalog.save()
        except (OSError, ValueError, RuntimeError) as error:
            self.notice = f"Could not save settings: {error}"

    @property
    def width(self):
        return self.output.get_size().columns

    @property
    def content_width(self):
        return max(4, min(DIALOG_WIDTH, self.width) - DIALOG_INSET)

    @property
    def content_height(self):
        return max(1, self.output.get_size().rows - DIALOG_CHROME)

    def section_gap(self, minimum=10):
        # Only add whitespace when it leaves room for the controls.
        return ConditionalContainer(Window(height=1), filter=Condition(lambda: self.content_height >= minimum))

    def path_label(self, path):
        return Label(lambda: compact_path(path, self.content_width), style="class:hint")

    def dialog_content(self):
        return self.dialog if self.dialog is not None else self.empty_float

    def heading(self):
        projects = {r.location.directory.parent for r in self.all_rows
                    if r.registered and r.location.scope == "project"}
        count = sum(r.registered for r in self.all_rows)
        summary = f"{count} hook{'s' if count != 1 else ''}  ·  {len(projects)} project{'s' if len(projects) != 1 else ''}"
        if self.marked:
            summary += f"  ·  {len(self.marked)} marked"
        if self.filter_input.text:
            summary += f"  ·  {len(self.rows)} shown"
        title = "agent-auto-approve  /  Hooks"
        if self.cached:
            title += "  ·  Cached"
        if get_cwidth(summary) > self.width - 2:
            summary = f"{len(self.rows)} shown / {count} hooks · {len(self.marked)} marked"
        return f" {title}\n {summary}"

    def heading_text(self):
        if self.show_start:
            return [("class:heading", " agent-auto-approve")]
        title, summary = self.heading().splitlines()
        gap = self.width - get_cwidth(title) - get_cwidth(summary) - 1
        if gap >= 3:
            return [("class:heading", title), ("", " " * gap + summary)]
        return [("class:heading", title), ("", "\n" + summary)]

    def column_widths(self):
        agent_width = 15 if self.width >= 68 else 11 if self.width >= 54 else 6
        # Reserve a three-cell status gutter, a right margin and two cells
        # of whitespace between columns, even for the longest labels.
        widths = (agent_width, 7, 9)
        remaining = self.width - 4 - sum(widths) - len(widths) * len(COLUMN_GAP)
        return (*widths, max(1, remaining))

    def column_headers(self):
        values = ("Agent", "Scope", "Mode", "Directory")
        return "   " + COLUMN_GAP.join(column(v, w) for v, w in zip(values, self.column_widths()))

    @property
    def show_start(self):
        return not self.all_rows and not self.filter_input.text and not self.filtering

    def table_text(self):
        if self.show_start:
            lines = [("bold", " How long should auto-approval last?")]
            for i, (key, label, description) in enumerate(START_CHOICES):
                selected = self.start_index == i
                style = "class:selected" if selected else "bold"
                marker = "›" if selected else " "
                lines.extend([("", "\n\n"), (style, f" {marker} {label:<13} [{key}] "),
                              ("", "\n   " + description)])
            return lines
        if not self.rows:
            return " No matching hooks." if self.filter_input.text else " No hooks found."
        widths = self.column_widths()
        agent_width, _, _, directory_width = widths
        lines = []
        for index, row in enumerate(self.rows):
            style = "class:selected" if self.index == index else ""
            location = row.location
            workspace_flag = "—" if not row.registered else "Workspace" if row.workspace_only else "All"
            name = location.agent.name
            if agent_width < get_cwidth(name):
                if location.agent is hooks.AGY:
                    name = "Antigravity" if agent_width >= 11 else "AGY"
                elif location.agent is hooks.CLAUDE:
                    name = "Claude"
            cells = (name, location.scope.title(), workspace_flag, directory_cell(row, directory_width))
            rendered = [column(v, w) for v, w in zip(cells, widths)]
            agent, scope, mode, directory = rendered
            symbol = "!" if not row.managed else "Ⅱ" if row.paused else "●"
            mark = "*" if location in self.marked else " "
            if style:
                lines.append((style, f"{mark}{symbol} " + COLUMN_GAP.join(rendered)))
            else:
                # Keep paths readable, even when every hook has the same warning.
                status = "class:error" if not row.managed else "class:paused" if row.paused else ""
                risk = row.registered and not row.paused and not row.workspace_only
                lines.extend([("class:keys", mark), (status, symbol),
                              ("", f" {agent}{COLUMN_GAP}{scope}{COLUMN_GAP}"),
                              ("class:warning" if risk else "", mode), ("", COLUMN_GAP + directory)])
            lines.append(("", "\n"))
        return lines[:-1]

    def detail_text(self):
        if not self.rows:
            return ""
        row = self.rows[self.index]
        location = row.location
        if row.error:
            return [("class:error", " " + safe_text(row.error))]
        status = ""
        if row.cleanup_pending:
            status = "Cleanup pending"
        elif not row.registered:
            status = "Not registered"
        elif not row.script_exists:
            status = "Hook script missing"
        elif not row.managed:
            status = "Reinstall for pause and history"
        elif row.paused:
            status = "Paused"
        path = compact_path(location.config_path, max(3, self.width - 2))
        lines = []
        if status:
            lines.append(("bold", " " + status))
            separator = "  " if get_cwidth(status + path) + 3 <= self.width else "\n "
        else:
            separator = " "
        lines.append(("", separator + path))
        if location.scope == "project":
            global_row = next(
                (entry for entry in self.all_rows
                 if entry.location.agent is location.agent and entry.location.scope == "global"
                 and entry.registered and not entry.paused and entry.script_exists),
                None,
            )
            if global_row is not None:
                mode = MODE_NAMES[global_row.workspace_only]
                warning = f"Global {mode} may also apply."
                if row.workspace_only and not global_row.workspace_only:
                    warning = ("Global hook may also approve outside this workspace."
                               if self.width >= 54 else "Global may approve outside this workspace.")
                lines.append(("class:warning", "\n " + warning))
        return lines

    def key_hints(self):
        if self.busy:
            return []
        if self.dialog:
            keys = self.dialog_hints()
        elif self.filtering:
            keys = [("Enter", "Keep filter"), ("Esc", "Clear")]
        else:
            # Keep the resting footer short. Show bulk actions when marks
            # exist and list the complete key map in keyboard help.
            keys = []
            if self.show_start:
                keys.extend([("↑↓", "Move"), ("Enter", "Select")])
            elif self.rows:
                row = self.rows[self.index]
                keys.append(("Enter", "Manage"))
                if row.managed:
                    keys.append(("h", "History"))
            if self.marked:
                if self.rows and self.removable(self.rows[self.index]):
                    marked = self.rows[self.index].location in self.marked
                    keys.append(("Space", "Unmark" if marked else "Mark"))
                keys.append(("A", "Clear marks"))
                if self.marked.issubset(row.location for row in self.rows if self.removable(row)):
                    keys.append(("b", f"Remove {len(self.marked)}"))
            elif self.all_rows or self.filter_input.text:
                keys.append(("a", "Add"))
                if not self.rows or self.rows[self.index].location.agent is not hooks.AGY:
                    keys.append(("l", "Run once"))
                if self.width >= 94 and self.rows and self.removable(self.rows[self.index]):
                    keys.append(("Space", "Mark"))
            if self.all_rows:
                keys.append(("/", "Filter"))
            if self.scan_progress:
                keys.append(("Esc", "Stop scan"))
            elif self.filter_input.text:
                keys.append(("Esc", "Clear filter"))
            keys.append((",", "Settings"))
            keys.extend([("?", "Help"), ("q", "Quit")])
        result = []
        used = 0
        for key, label in keys:
            gap = "   " if used else " "
            if key == "," and self.show_start and self.width < 62 and used:
                result.append(("", "\n"))
                gap, used = " ", 0
            size = get_cwidth(f"{key} {label}")
            if used and used + len(gap) + size >= self.width:
                result.append(("", "\n"))
                used = 0
                gap = " "
            result.extend([("class:keys", gap + key), ("", " " + label)])
            used += len(gap) + size
        return result

    def notice_text(self):
        if self.scan_progress is None:
            return " " + safe_text(self.notice) if self.notice else ""
        visited, directory = self.scan_progress.snapshot()
        noun = "dir" if visited == 1 else "dirs"
        status = [("class:keys", f" {self.scan_frame} "), ("", f"Scanning…  {visited:,} {noun}")]
        if directory is not None:
            path = compact_path(directory, max(1, self.width - 2))
            status.append(("", "\n " + path))
        return status

    def bindings(self):
        keys = KeyBindings()
        active = Condition(lambda: not self.working and not self.busy and not self.filtering)

        @keys.add("/", filter=active)
        def start_filter(event):
            self.filtering = True
            event.app.layout.focus(self.filter_input)

        @keys.add("enter", filter=Condition(lambda: self.filtering), eager=True)
        def keep_filter(event):
            self.filtering = False
            event.app.layout.focus(self.table)

        @keys.add(" ", filter=active)
        def toggle_mark(_event):
            if self.rows:
                row = self.rows[self.index]
                if not self.removable(row):
                    self.notice = "This hook cannot be removed from this scan."
                    return
                self.marked.symmetric_difference_update([row.location])
                self.notice = f"{len(self.marked)} marked." if self.marked else ""

        @keys.add("A", filter=active)
        def mark_shown(_event):
            if self.marked:
                self.marked.clear()
                self.notice = "Marks cleared."
            else:
                self.marked = {row.location for row in self.rows if self.removable(row)}
                self.notice = f"{len(self.marked)} marked."

        @keys.add("up", filter=active)
        @keys.add("down", filter=active)
        def move(event):
            offset = -1 if event.key_sequence[-1].key == "up" else 1
            if self.show_start:
                self.start_index = max(0, min(len(START_CHOICES) - 1, self.start_index + offset))
            else:
                self.index = max(0, min(len(self.rows) - 1, self.index + offset))

        @keys.add("q", filter=active)
        def quit_app(event):
            self.stop_scan()
            self.save()
            event.app.exit(result=0)

        @keys.add("c-c", is_global=True)
        @keys.add("escape", is_global=True, eager=True)
        def cancel(event):
            if self.dismiss_dialog is not None:
                self.dismiss_dialog()
            elif not self.busy:
                if self.filtering:
                    self.clear_filter()
                elif self.scan_progress is not None:
                    self.stop_scan()
                elif self.filter_input.text:
                    self.clear_filter()
                elif event.key_sequence[-1].key != "escape":
                    self.save()
                    event.app.exit(result=130)

        @keys.add("r", filter=active)
        def refresh(_event):
            self.start_scan()

        actions = {
            "a": self.add_hook, ",": self.settings, "l": self.launch, "b": self.bulk_remove,
            "enter": self.select_row, "h": self.selected_history, "?": self.show_help,
        }
        for key, action in actions.items():
            def handle(event, action=action):
                self.working = True
                event.app.create_background_task(self.handle(action))
            keys.add(key, filter=active)(handle)
        return keys

    def clear_filter(self):
        self.filtering = False
        self.filter_input.text = ""
        self.app.layout.focus(self.table)

    async def handle(self, action):
        try:
            await action()
        except (OSError, RuntimeError, ValueError) as error:
            self.notice = safe_text(error)
        finally:
            self.working = False
            if self.rescan_after_change:
                self.rescan_after_change = False
                self.start_scan()
            self.app.invalidate()

    async def work(self, notice, action):
        self.busy = True
        self.notice = notice
        self.app.invalidate()
        try:
            return await asyncio.get_running_loop().run_in_executor(None, action)
        finally:
            self.busy = False
            self.app.invalidate()

    async def animate_scan(self):
        for frame in cycle(SCAN_FRAMES):
            self.scan_frame = frame
            self.app.invalidate()
            await asyncio.sleep(SCAN_FRAME_INTERVAL)

    def start_scan(self):
        if self.scanning is None:
            self.scan_progress = ScanProgress()
            self.scanning = self.app.create_background_task(self.refresh(self.scan_progress))

    def stop_scan(self):
        if self.scanning is not None:
            self.scan_progress.cancelled.set()
            self.scanning.cancel()
            self.scan_progress = self.scanning = None
            self.notice = "Scan cancelled. Previous results kept."

    async def refresh(self, progress):
        animation = asyncio.create_task(self.animate_scan())
        roots = list(self.catalog.roots)
        try:
            rows, projects, errors = await asyncio.get_running_loop().run_in_executor(None, scan, roots, progress)
            if progress.cancelled.is_set():
                return
            self.catalog.projects = projects
            self.set_rows(rows)
            visited, _ = progress.snapshot()
            noun = "directory" if visited == 1 else "directories"
            self.notice = f"Scanned {visited:,} {noun}."
            if errors:
                self.notice += f" Skipped {len(errors)} unreadable paths. {errors[0]}"
            self.save()
        except ScanCancelled:
            pass
        except (OSError, RuntimeError, ValueError) as error:
            self.notice = f"Scan failed: {error}"
        finally:
            animation.cancel()
            if self.scan_progress is progress:
                self.scanning = self.scan_progress = None
            with suppress(asyncio.CancelledError):
                await animation
            self.app.invalidate()

    async def ask(self, title, body, value, *, accept="Continue", focus=None, show_cancel=True,
                  lists=(), save=False, move=None, shortcuts=None, enabled=None, destructive=False,
                  escape="Cancel", tab_hint=None):
        result = asyncio.get_running_loop().create_future()

        def finish(value):
            if not result.done():
                result.set_result(value)

        def accept_value():
            if enabled is not None and not enabled():
                return
            chosen = value()
            if chosen is not None:
                finish(chosen)

        def button(label, handler):
            return Button(label, handler=handler, width=max(10, len(label) + 4), left_symbol="[", right_symbol="]")

        # Lists and text fields already handle Enter. Only show buttons for
        # separate actions, such as saving edits or confirming a change.
        buttons = []
        if focus is None:
            submit = button(accept, accept_value)
            if destructive:
                submit.window.style = lambda: ("class:button.focused" if self.app.layout.has_focus(submit)
                                               else "class:button.danger")
            buttons.append(submit)
        elif save:
            buttons.append(button("Save", lambda: finish("Save")))
        if buttons and show_cancel:
            # In a review, explicit Cancel ends the task. Esc can go back to edit.
            buttons.append(button("Cancel", lambda: finish(False if focus is None else None)))

        def hints():
            focused = next((b for b in buttons if self.app.layout.has_focus(b)), None)
            keys = []
            if focused:
                if len(buttons) > 1:
                    target = "to " + buttons[0].text if focus is None and focused is buttons[-1] else "Move"
                    keys.append(("Tab", target))
                keys.append(("Enter", focused.text))
                if focus is None and escape == "Back":
                    keys.append(("Esc", "Back"))
                elif show_cancel and focused is not buttons[-1]:
                    keys.append(("Esc", "Cancel"))
                return keys
            if save:
                keys.append(("Tab", "to Save"))
            elif tab_hint:
                destination = tab_hint()
                keys.append(("Tab", destination) if destination else ("↑↓", "Move"))
            elif lists:
                keys.append(("↑↓", "Move"))
            if enabled is None or enabled():
                keys.append(("Enter", accept() if callable(accept) else accept))
            if escape:
                keys.append(("Esc", escape))
            return keys

        if move:
            controls = [b.control for b in buttons] if buttons else [focus]
            for control in controls:
                control.key_bindings.add("up")(lambda event: move(-1))
                control.key_bindings.add("down")(lambda event: move(1))
        if shortcuts:
            controls = [choice.control for choice in lists] if lists else [focus]
            for control in controls:
                for key, action in shortcuts.items():
                    control.key_bindings.add(key)(lambda event, action=action: finish(action))
        if isinstance(focus, TextArea):
            def accept_text(_buffer):
                accept_value()
                return True
            focus.accept_handler = accept_text
        elif isinstance(focus, FormattedTextControl):
            focus.key_bindings.add("enter")(lambda event: accept_value())
        for choices in lists:
            @choices.control.key_bindings.add("enter")
            def accept_choice(_event, choices=choices):
                choices._handle_enter()
                accept_value()
        self.dialog_buttons = buttons
        self.dialog_hints = hints
        if not buttons:
            body = Box(body, padding=Dimension(preferred=1, max=1))
        self.dialog = Dialog(body, title=title, buttons=buttons, width=Dimension(preferred=DIALOG_WIDTH))
        self.dismiss_dialog = lambda: finish(None)
        self.app.layout.focus(focus if focus is not None else buttons[-1])
        self.app.invalidate()
        try:
            return await result
        finally:
            self.dialog = self.dismiss_dialog = None
            self.dialog_buttons = []
            self.dialog_hints = None
            self.app.layout.focus(self.table)
            self.app.invalidate()

    async def confirm(self, title, lines, *, accept, show_cancel=True, destructive=False, back=False):
        # Keep long paths and warnings reachable with the buttons focused,
        # including after the terminal is resized.
        @lru_cache(maxsize=1)
        def wrap(width):
            rows = []
            for item in lines:
                style, line = item if isinstance(item, tuple) else ("", item)
                remaining = safe_text(line)
                while get_cwidth(remaining) > width:
                    part = take_cells(remaining, width)
                    rows.append((style, part))
                    remaining = remaining[len(part):]
                rows.append((style, remaining))
            return rows

        def rows():
            return wrap(self.content_width)

        index = 0

        def position():
            return min(index, len(rows()) - 1)

        def move(delta):
            nonlocal index
            index = max(0, min(len(rows()) - 1, position() + delta))

        def content():
            return [(style, line + ("\n" if i + 1 < len(rows()) else ""))
                    for i, (style, line) in enumerate(rows())]

        text = FormattedTextControl(content, get_cursor_position=lambda: Point(0, position()),
                                    focusable=not show_cancel, key_bindings=KeyBindings())
        hint = ConditionalContainer(
            Label(lambda: f"↑↓ Review  {position() + 1}/{len(rows())}", style="class:hint"),
            filter=Condition(lambda: len(rows()) > self.content_height + (0 if show_cancel else 2)),
        )
        body = HSplit([hint, Window(text, wrap_lines=False, dont_extend_height=True, always_hide_cursor=True)])
        return await self.ask(title, body, lambda: True, accept=accept, move=move, show_cancel=show_cancel,
                              focus=None if show_cancel else text, escape="Back" if back else None,
                              destructive=destructive)

    async def show_information(self, title, text):
        await self.confirm(title, text.splitlines() or [""], accept="Close", show_cancel=False)

    def apply_filter(self, _buffer=None):
        selected = self.rows[self.index].location if self.rows else None
        query = self.filter_input.text.strip().casefold()

        def matches(row):
            location = row.location
            if query in ("yes", "no", "workspace", "all"):
                return row.registered and row.workspace_only == (query in ("yes", "workspace"))
            if query in ("active", "paused"):
                return row.registered and row.script_exists and row.paused == (query == "paused")
            mode = (f"{hooks.approval_mode(row.workspace_only)} {MODE_NAMES[row.workspace_only]}"
                    if row.registered else "not registered")
            text = f"{location.agent.name} {location.scope} {mode} {short_path(location.directory)}"
            return query in text.casefold()

        self.rows = [row for row in self.all_rows if matches(row)] if query else self.all_rows
        self.index = next((i for i, row in enumerate(self.rows) if row.location == selected), 0)

    def restore_selection(self, key):
        for i, row in enumerate(self.rows):
            if location_key(row.location) == key:
                self.index = i
                break

    def set_rows(self, rows):
        self.catalog.rows = rows
        self.cached = False
        self.marked.intersection_update(row.location for row in rows)
        self.apply_filter()

    def recheck_locations(self, extra=()):
        locations = global_locations() + [row.location for row in self.all_rows] + list(extra)
        self.set_rows(list(hooks.inspect_installations(locations)))

    def list_style(self, control):
        return "class:selected" if self.app.layout.has_focus(control) else "class:current"

    async def picker(self, title, items, *, caption="", project_prompt="", selected=None):
        """Filter the entire list while keeping keyboard focus in the search field."""
        projects = bool(project_prompt)
        field = TextArea(prompt="Search: ", multiline=False, height=1)
        visible = items
        index = next((i for i, (value, _) in enumerate(items) if value == selected), 0)

        def filter_items(buffer):
            nonlocal visible, index
            query = buffer.text.casefold()
            def matches(item):
                value, label = item
                if projects and isinstance(value, Path):
                    label += " " + " ".join(self.catalog.projects.get(value, []))
                return query in label.casefold()
            visible = [item for item in items if matches(item)]
            index = 0

        field.buffer.on_text_changed += filter_items
        keys = KeyBindings()
        field.control.key_bindings = keys

        @keys.add("up")
        @keys.add("down")
        def move(event):
            nonlocal index
            delta = 1 if event.key_sequence[-1].key == "down" else -1
            index = max(0, min(len(visible) - 1, index + delta))

        def lines():
            if not visible:
                return "No matches. Try a shorter search."
            width = self.content_width - 2
            result = []
            for i, (value, label) in enumerate(visible):
                if projects and isinstance(value, Path):
                    prefix = label[:9]
                    label = prefix + compact_path(value, max(1, width - len(prefix)))
                marker = "› " if i == index else "  "
                result.extend([(self.list_style(field) if i == index else "", marker + column(label, width)),
                               ("", "\n")])
            return result[:-1]

        listing = Window(FormattedTextControl(lines, get_cursor_position=lambda: Point(0, index)),
                         height=Dimension(min=1, preferred=min(len(items), 9)), wrap_lines=False)
        if projects:
            parts = [Label(project_prompt, style="class:section")]
        else:
            parts = [self.path_label(caption)] if caption else []
        parts.extend([field, self.section_gap(13), listing, self.section_gap(13)])

        def details():
            if not visible:
                return ""
            value = visible[index][0]
            names = self.catalog.projects.get(value, []) if projects else []
            hints = ["↑↓ Move"] if len(visible) > 1 else []
            if names:
                hints.append("Found  " + "  ".join(names))
            return "   ".join(hints)

        def selection():
            value = visible[index][0]
            if projects:
                return "Browse" if value == "browse" else "Select"
            return "Select" if value == "use" else "Open"

        parts.append(ConditionalContainer(Label(details, style="class:hint"), filter=Condition(lambda: bool(details()))))
        return await self.ask(title, HSplit(parts), lambda: visible[index][0] if visible else None,
                              focus=field, accept=selection, enabled=lambda: bool(visible),
                              escape="Back" if caption else "Cancel")

    async def browse(self, initial):
        current = initial
        while True:
            items = [("use", "Use this directory"), ("path", "Enter path…"), (current.parent, "..")]
            children = sorted((child for child in current.iterdir() if child.is_dir()),
                              key=lambda child: (child.name.startswith("."), child.name.casefold()))
            items.extend((child, child.name) for child in children)
            selected = await self.picker("Browse directory", items, caption=current)
            if selected is None:
                return None
            if selected == "use":
                return hooks.resolve_search_root(current)
            if selected == "path":
                field = TextArea(prompt="Path: ", multiline=False, height=1, complete_while_typing=False,
                                 completer=PathCompleter(only_directories=True, expanduser=True,
                                                         get_paths=lambda: [str(current)]))
                body = HSplit([Label("Relative to", style="class:section"), self.path_label(current), field])
                entered = await self.ask("Enter path", body, lambda: field.text, focus=field, accept="Open",
                                         enabled=lambda: bool(field.text), escape="Back")
                if not entered:
                    continue
                selected = current / Path(entered).expanduser()
            try:
                current = hooks.resolve_search_root(selected)
            except (ValueError, OSError, RuntimeError) as error:
                await self.show_information("Cannot open directory", safe_text(error))

    async def choose_project(self, title, *, allow_global=False, initial=None, selected=None):
        start = initial or Path.cwd().resolve()
        items = []
        seen = set()
        for label, paths in (("Current", [start]), ("Recent", self.catalog.recent),
                             ("Found", self.catalog.projects)):
            for path in paths:
                if path not in seen:
                    items.append((path, f"{label:<8} {short_path(path)}"))
                    seen.add(path)
        if allow_global:
            items.insert(1, ("global", "Global   All projects"))
        items.insert(2 if allow_global else 1, ("browse", "+ Browse directory"))
        if isinstance(selected, Path) and selected not in seen:
            items.insert(1, (selected, f"Selected {short_path(selected)}"))
        prompt = "Where should this hook apply?" if allow_global else "Where should the session start?"
        while True:
            selected = await self.picker(title, items, project_prompt=prompt, selected=selected)
            if selected == "browse":
                directory = await self.browse(start)
                if directory is None:
                    continue
                return directory
            if not isinstance(selected, Path):
                return selected
            try:
                return hooks.resolve_search_root(selected)
            except (ValueError, OSError, RuntimeError) as error:
                await self.show_information("Cannot open directory", safe_text(error))

    async def settings(self):
        roots = list(self.catalog.roots)
        auto, remember = self.catalog.auto_scan, self.catalog.remember
        original = hooks.history_settings()
        settings = original.copy()
        can_clear = hooks.has_history()
        feedback = ""
        selected = "add"
        while True:
            options = [
                ("add", "+ Add scan directory"),
                ("auto", f"[{'x' if auto else ' '}] Auto scan on startup"),
                ("remember", f"[{'x' if remember else ' '}] Remember selection and filter"),
                ("history", f"[{'x' if settings['history'] else ' '}] Record approval history"),
                ("details", f"[{'x' if settings['details'] else ' '}] Include commands and target paths"),
                ("retention-days", f"Keep history for {settings['retention-days']} days"),
            ]
            if can_clear:
                options.append(("clear", "Clear all history…"))
            options.extend((root, "Scan  " + compact_path(root, max(1, self.content_width - 10))) for root in roots)
            changed = (roots != self.catalog.roots or settings != original or
                       auto != self.catalog.auto_scan or remember != self.catalog.remember)
            choices = choice_list(options, selected, menu=True)
            available = self.content_height + (0 if changed else 2)
            choices.show_scrollbar = len(options) > available - (1 + bool(changed or feedback)) * (
                2 if self.content_height >= 12 else 1)

            def setting_hint():
                key = choices.current_value
                if key == "details":
                    return [("class:caution", "Commands can contain secrets.")]
                if key == "clear":
                    return [("class:caution", "Deletes history for all hooks.")]
                if isinstance(key, Path):
                    return [("class:hint", "Stop scanning this folder. Keep its hooks.")]
                hints = {"history": "Turning off keeps existing events.",
                         "retention-days": "Enter cycles through 1, 7, 30, 90 days."}
                return [("class:hint", hints.get(key, ""))]

            def setting_action():
                key = choices.current_value
                if isinstance(key, Path):
                    return "Exclude"
                return {"add": "Browse", "clear": "Review", "retention-days": "Change"}.get(key, "Toggle")

            heading = " · ".join(item for item in (feedback, "Unsaved changes" if changed else "") if item)
            parts = [Label(heading, style="class:section"), self.section_gap(12)] if heading else []
            body = HSplit([*parts, choices, self.section_gap(12), Label(setting_hint)])
            action = await self.ask("Settings", body, lambda: choices.current_value, focus=choices,
                                    lists=(choices,), accept=setting_action, save=changed,
                                    escape="Cancel" if changed else "Back")
            if action is None:
                return
            if action == "Save":
                changes = {k: v for k, v in settings.items() if original[k] != v}
                if changes:
                    hooks.update_settings(changes)
                changed = roots != self.catalog.roots
                if changed:
                    self.stop_scan()
                    self.catalog.roots = roots
                    self.catalog.projects = {p: names for p, names in self.catalog.projects.items()
                                             if self.catalog.covers(p)}
                    self.set_rows([row for row in self.all_rows if row.location.scope == "global"
                                   or self.catalog.covers(row.location.directory.parent)])
                self.catalog.auto_scan, self.catalog.remember = auto, remember
                self.settings_error = ""
                self.notice = "Settings saved."
                self.save()
                if changed:
                    self.start_scan()
                return
            feedback = ""
            selected = action if isinstance(action, str) else "add"
            if action in ("history", "details"):
                settings[action] = not settings[action]
            elif action == "retention-days":
                days = hooks.RETENTION_DAYS
                settings[action] = days[(days.index(settings[action]) + 1) % len(days)]
            elif action == "clear":
                feedback = await self.clear_history(None)
                if feedback:
                    can_clear = False
                    selected = "history"
            elif action == "auto":
                auto = not auto
            elif action == "remember":
                remember = not remember
            elif action == "add":
                directory = await self.browse(Path.home())
                if directory and directory not in roots:
                    roots.append(directory)
            else:
                roots.remove(action)

    async def add_hook(self):
        project = None
        while True:
            project = await self.choose_project("Add hook", allow_global=True, selected=project)
            if project is None:
                return
            agent, mode = None, True
            while True:
                result = await self.registration_form(project, agent, mode)
                if result is None:
                    break
                row, mode = result
                agent = row.location.agent
                if row.error:
                    await self.show_information("Cannot read hook settings", safe_text(row.error))
                    continue
                if row.registered or row.cleanup_pending:
                    outcome = await self.manage_hook(row)
                else:
                    outcome = await self.edit_hook(row, "register", mode)
                if outcome != "back":
                    return

    def agent_mode_fields(self, agents, modes, *, show_mode=None):
        fields = HSplit([self.section_gap(11), Label("Approval mode", style="class:section"),
                         modes, self.section_gap(11), mode_help(modes)])
        if show_mode is not None:
            fields = ConditionalContainer(fields, filter=Condition(show_mode))
        return [self.section_gap(11), Label("Agent", style="class:section"), agents, fields]

    async def registration_form(self, project, selected, mode):
        choices, locations, unavailable = [], [], {}
        for agent, name in AGENT_CHOICES:
            if project == "global":
                location = hooks.HookLocation(agent, "global", agent.home())
            else:
                location = project_location(project, agent)
                if location.scope == "global":
                    name += " (global only)"
                    unavailable[agent] = "Go back and select Global."
                elif agent is not hooks.CODEX and not location.directory.is_dir():
                    name += f" (needs {agent.directory})"
                    unavailable[agent] = "Choose another agent or change folders."
            if agent not in unavailable:
                locations.append(location)
            choices.append((agent, name))

        # Inspect once per visit. The confirmation rechecks this snapshot before writing.
        rows = {row.location.agent: row for row in hooks.inspect_installations(locations, include_empty=True)}
        found = self.catalog.projects.get(project, [])
        default = selected or next((agent for agent in rows if agent.directory in found), next(iter(rows), hooks.CODEX))
        agents = choice_list(choices, default)
        modes = choice_list(MODE_CHOICES, mode)

        def new_hook():
            row = rows.get(agents.current_value)
            return row is not None and not (row.registered or row.cleanup_pending or row.error)

        def status():
            agent = agents.current_value
            if agent in unavailable:
                return [("class:caution", unavailable[agent])]
            row = rows[agent]
            if row.error:
                return [("class:danger", "Cannot read settings.")]
            if row.cleanup_pending:
                return [("class:caution", "Hook removal is incomplete.")]
            return [("class:hint", "Hook already registered.")]

        def action():
            row = rows[agents.current_value]
            if row.error:
                return "Details"
            return "Manage" if row.registered else "Review"

        def tab_hint():
            if new_hook():
                return "to mode" if self.app.layout.has_focus(agents) else "to agent"

        context = Label("Global", style="class:caution") if project == "global" else self.path_label(project)
        body = HSplit([context, *self.agent_mode_fields(agents, modes, show_mode=new_hook),
                       ConditionalContainer(Label(status), filter=Condition(lambda: not new_hook()))])
        return await self.ask("Register hook", body, lambda: (rows[agents.current_value], modes.current_value),
                              focus=agents, lists=(agents, modes), enabled=lambda: agents.current_value in rows,
                              accept=action, escape="Back", tab_hint=tab_hint)

    async def select_row(self):
        if self.show_start:
            action = self.launch if START_CHOICES[self.start_index][0] == "l" else self.add_hook
            await action()
        elif self.rows:
            await self.open_location(self.rows[self.index].location)

    async def selected_history(self):
        if self.rows and self.rows[self.index].managed:
            await self.open_location(self.rows[self.index].location, history=True)

    async def open_location(self, location, *, history=False):
        row = next(hooks.inspect_installations([location], include_empty=True))
        if row.error:
            await self.show_information("Cannot read hook settings", safe_text(row.error))
        elif not row.registered and not row.cleanup_pending:
            self.recheck_locations()
            self.notice = "This hook is no longer registered."
        elif history and row.managed:
            await self.history(row)
        else:
            return await self.manage_hook(row)

    async def toggle_pause(self, row):
        verb = "Resume" if row.paused else "Pause"
        location = row.location
        lines = [f"{location.agent.name} / {location.scope}", short_path(location.config_path),
                 MODE_NAMES[row.workspace_only]]
        if not row.paused:
            warning = hooks.pause_warning(row)
            if warning:
                lines.append(("class:caution", warning))
        confirmed = await self.confirm(verb + " hook", lines, accept=verb, back=True)
        if not confirmed:
            return "back" if confirmed is None else None
        self.prepare_change([row])
        try:
            self.notice = await self.work(verb + " hook…", lambda: hooks.set_paused(row, not row.paused))
        finally:
            self.recheck_locations([location])
            self.save()

    async def clear_history(self, row):
        target = short_path(row.location.config_path) if row else "All hooks, including removed hooks"
        message = "Delete all events for this hook?" if row else "Delete all events now?"
        if await self.confirm("Clear history", [target, ("class:danger", message)], accept="Clear", destructive=True):
            if row:
                self.verify([row])
            count = await self.work("Clearing history…", lambda: hooks.clear_history(row))
            self.notice = f"Cleared {count} events."
            return self.notice
        return ""

    async def history(self, row):
        location = row.location
        caption = f"{location.agent.name} · {location.scope}"
        project = location.scope == "project"
        page = HISTORY_PAGE_SIZE
        index = offset = 0
        feedback = ""
        query = ""
        while True:
            events, total, counts = await self.work("Reading history…", lambda: hooks.read_history(
                row, limit=page, offset=offset, query=query))
            if offset and not events:
                offset = index = 0
                continue
            index = min(index, max(0, len(events) - 1))
            summary = hooks.history_summary(counts)
            keys = KeyBindings()

            @keys.add("up")
            @keys.add("down")
            def move(event):
                nonlocal index
                delta = 1 if event.key_sequence[-1].key == "down" else -1
                index = max(0, min(len(events) - 1, index + delta))

            def line(stamp, tool, decision, info):
                width = self.content_width
                if width >= HISTORY_FULL_WIDTH:
                    values = (stamp, tool, decision, info)
                    widths = (*HISTORY_COLUMNS, width - HISTORY_PREFIX)
                else:
                    values = (stamp, tool, decision)
                    widths = (8, max(4, width - 16 - 2 * len(COLUMN_GAP)), 8)
                return COLUMN_GAP.join(column(value, w) for value, w in zip(values, widths))

            info_label = "Reason" if project else "Project"

            def event_info(event, width):
                if project:
                    return safe_text(event["reason"])
                return compact_path(Path(event["project"]), max(3, width))

            def selected_info():
                return info_label + "  " + event_info(events[index], self.content_width - len(info_label) - 2)

            def listing():
                if not events:
                    if feedback:
                        return feedback
                    return "No matching events." if query else "No recorded events yet."
                lines = []
                wide = self.content_width >= HISTORY_FULL_WIDTH
                fmt = "%m-%d %H:%M:%S" if wide else "%H:%M:%S"
                for i, event in enumerate(events):
                    stamp = time.strftime(fmt, time.localtime(event["ts"]))
                    info = event_info(event, self.content_width - HISTORY_PREFIX) if wide else ""
                    text = line(stamp, event["tool"], event["decision"], info)
                    lines.extend([(self.list_style(control) if i == index else "", text), ("", "\n")])
                return lines[:-1]

            control = FormattedTextControl(listing, focusable=True, key_bindings=keys,
                                           get_cursor_position=lambda: Point(0, index))
            recording = hooks.history_settings()["history"]
            parts = [Label(caption, style="class:section")]
            extra_lines = bool(query) + (not recording)
            parts.append(ConditionalContainer(
                self.path_label(location.directory.parent if project else location.directory),
                filter=Condition(lambda: self.content_height >= 6 + extra_lines or not events)))
            if not recording:
                parts.append(Label("Recording off · Enable in Settings", style="class:caution"))
            if query:
                parts.append(Label(lambda: column("Filter: " + query, self.content_width)))
            if events:
                parts.extend([
                    ConditionalContainer(Label(summary, style="class:hint"),
                                         filter=Condition(lambda: self.content_height >= 8 + extra_lines)),
                    self.section_gap(12),
                    Label(lambda: line("Time", "Tool", "Decision", info_label), style="class:section"),
                ])
            parts.append(Window(control, wrap_lines=False, always_hide_cursor=True,
                                height=Dimension(min=1, preferred=min(10, max(len(events), 1)))))
            if events:
                parts.append(ConditionalContainer(Label(selected_info),
                                                  filter=Condition(lambda: self.content_width < HISTORY_FULL_WIDTH)))
            parts.append(self.section_gap(12))

            shortcuts = {"r": "refresh"}
            commands = ["r Refresh"]
            if events or query:
                commands.insert(0, "/ Filter")
                shortcuts["/"] = "filter"
            if query:
                commands.append("x Reset filter")
                shortcuts["x"] = "reset"
            elif events:
                commands.append("c Clear history")
                shortcuts["c"] = "clear"
            if total > page:
                shortcuts.update(pageup="previous", pagedown="next")

            def history_hint():
                if not events:
                    return "   ".join(commands)
                count = f"{offset + index + 1}/{total}"
                if total > page:
                    count += "   PgUp/PgDn"
                return count + "\n" + "   ".join(commands)

            parts.append(Label(history_hint, style="class:hint"))
            action = await self.ask("Approval history", HSplit(parts), lambda: "detail" if events else "back",
                                    focus=control, accept="Details" if events else "Back",
                                    escape="Back" if events else None, shortcuts=shortcuts)
            if action in (None, "back"):
                self.notice = ""
                return
            feedback = ""
            if action == "detail":
                await self.confirm("Approval details", hooks.history_detail(row, events[index]),
                                   accept="Close", show_cancel=False)
            elif action == "filter":
                field = TextArea(text=query, multiline=False, height=1, prompt="Search: ")
                body = HSplit([field, Label("Search by tool, decision, reason or path.", style="class:hint")])
                result = await self.ask("Filter history", body, lambda: field.text, focus=field,
                                        accept=lambda: "Apply" if field.text.strip() else "Reset",
                                        enabled=lambda: field.text.strip() != query)
                if result is not None:
                    query, index, offset = result.strip(), 0, 0
            elif action == "reset":
                query, index, offset = "", 0, 0
            elif action == "clear":
                feedback = await self.clear_history(row)
            elif action == "next" and offset + page < total:
                offset, index = offset + page, 0
            elif action == "previous":
                offset, index = max(0, offset - page), 0

    async def hook_menu(self, row, target, selected):
        location = row.location
        choices = [("mode", f"Switch to {MODE_NAMES[not row.workspace_only]}"), ("remove", "Remove hook")]
        if row.managed:
            choices.insert(0, ("history", "View approval history"))
            choices.insert(2, ("pause", "Resume hook" if row.paused else "Pause hook"))
        else:
            choices.insert(0, ("repair", "Reinstall script with the current mode"))
        actions = choice_list(choices, selected, menu=True)
        parts = [self.path_label(location.config_path), self.section_gap(), actions]
        if not row.managed:
            parts.append(Label("Reinstall to enable history and pause.", style="class:hint"))
        return await self.ask(target, HSplit(parts), lambda: actions.current_value, focus=actions,
                              lists=(actions,), escape="Back",
                              accept=lambda: "Open" if actions.current_value == "history" else "Review")

    async def manage_hook(self, row):
        if not row.registered:
            return await self.edit_hook(row, "remove")
        location = row.location
        target = f"{location.agent.name} / {location.scope}"
        selected = None
        while True:
            selected = await self.hook_menu(row, target, selected)
            if selected is None:
                return "back"
            if selected == "history":
                await self.history(row)
                continue
            if selected == "pause":
                result = await self.toggle_pause(row)
            else:
                mode = not row.workspace_only if selected == "mode" else row.workspace_only
                result = await self.edit_hook(row, selected, mode)
            if result != "back":
                return result

    async def edit_hook(self, row, action, mode=None):
        location = row.location
        agent = location.agent
        target = f"{agent.name} / {location.scope}"
        if location.scope == "global":
            target += " · All projects"
        path = safe_text(short_path(location.config_path))
        project = None if location.scope == "global" else location.directory.parent
        with_message = []
        reviewed = [row]
        if action == "remove":
            title = "Finish removing hook" if row.cleanup_pending else "Remove hook"
            confirmed = await self.confirm(title, [target, path], accept="Remove", destructive=True, back=True)
            if not confirmed:
                return "back" if confirmed is None else None

            def change():
                hooks.uninstall_registration(location.scope, location.directory, agent, report=with_message.append)
        else:
            if action == "mode":
                description = f"{MODE_NAMES[row.workspace_only]} → {MODE_NAMES[mode]}"
            elif action == "repair":
                description = f"Reinstall script · {MODE_NAMES[mode]}"
            else:
                description = MODE_NAMES[mode]
            summary = [("class:section", target), path,
                       ("class:section" if mode else "class:caution", description)]
            if not mode:
                summary.append(("class:caution", "Includes paths outside the workspace."))
            if row.paused:
                summary.append("This hook will stay paused.")
            if project is not None:
                global_location = hooks.HookLocation(agent, "global", agent.home())
                reviewed.extend(review_related_hooks([global_location], mode, summary))
            if project and not self.catalog.covers(project):
                summary.append("Also add this project to scan directories.")
            confirmed = await self.confirm("Apply hook settings", summary, accept="Apply", back=True)
            if not confirmed:
                return "back" if confirmed is None else None

            def change():
                hooks.install_hook(project, workspace_only=mode, agent=agent, report=lambda _: None)
                with_message.append({"register": "Hook registered.", "repair": "Hook script reinstalled.",
                                     "mode": "Approval mode updated."}[action])
                if row.paused:
                    with_message.append("This hook is still paused.")
        self.prepare_change(reviewed)
        try:
            await self.work("Updating hook settings…", change)
        except (OSError, RuntimeError, ValueError):
            self.recheck_locations([location])
            raise
        if project and action != "remove":
            self.catalog.visit(project)
            if not self.catalog.covers(project):
                self.catalog.roots.append(project)
            names = self.catalog.projects.setdefault(project, [])
            if agent.directory not in names:
                names.append(agent.directory)
        if action == "register":
            self.clear_filter()
        await self.after_change([location], with_message)

    def prepare_change(self, rows):
        self.verify(rows)
        if self.scanning is not None:
            # Discard the pre-edit snapshot and finish discovery with fresh data.
            self.rescan_after_change = True
            self.stop_scan()

    def verify(self, rows):
        for row in rows:
            location = row.location
            if location.scope == "project":
                project = location.directory.parent
                if (location.directory != project / location.agent.directory
                        or project_location(project, location.agent).scope == "global"
                        or hooks.resolve_search_root(project) != project
                        or not hooks.within_workspace(location.directory, project)
                        or not hooks.within_workspace(location.config_path, project)):
                    raise ValueError(f"Configuration resolves outside {short_path(project)}.")
            elif location.directory != location.agent.home():
                raise ValueError("Global configuration directory changed. Refresh before continuing.")
        actual = list(hooks.inspect_installations([row.location for row in rows], include_empty=True))
        if actual != rows:
            self.recheck_locations([row.location for row in rows])
            raise ValueError("Hook settings changed. Review the updated list and try again.")

    async def after_change(self, locations, messages):
        if any(location.agent is hooks.CODEX for location in locations):
            if await self.work("Checking for a running Codex app server…", hooks.reload_running_codex):
                messages.append("Requested a Codex hook configuration reload.")
        self.recheck_locations(locations)
        if len(locations) == 1:
            self.restore_selection(location_key(locations[0]))
        self.notice = " ".join(messages)
        self.save()

    def removable(self, row):
        return (row.registered or row.cleanup_pending) and not row.error

    async def bulk_remove(self):
        if self.marked:
            rows = [row for row in self.rows if row.location in self.marked and self.removable(row)]
        else:
            rows = [self.rows[self.index]] if self.rows and self.removable(self.rows[self.index]) else []
        if self.marked and len(rows) != len(self.marked):
            self.notice = "Some marks are hidden or unavailable. Clear the filter or refresh first."
            return
        if not rows:
            self.notice = "Select a removable hook first."
            return
        self.verify(rows)
        count = len(rows)
        if count == 1:
            row = rows[0]
            location = row.location
            target = f"{location.agent.name} / {location.scope}"
            if location.scope == "global":
                target += " · All projects"
            title = "Finish removing hook" if row.cleanup_pending else "Remove selected hook"
            confirmed = await self.confirm(title, [target, short_path(location.config_path)],
                                           accept="Remove", destructive=True)
        else:
            confirmed = await self.review_removal(rows)
        if not confirmed:
            return
        self.prepare_change(rows)
        failures = []

        def remove():
            for row in rows:
                location = row.location
                root = location.directory if location.scope == "global" else location.directory.parent
                hooks.remove_discovered([row], root, report=lambda _: None, report_error=failures.append)

        await self.work("Removing hooks…", remove)
        messages = ["Hook removed." if count == 1 and not failures else
                    f"Removed {count - len(failures)} of {count} hooks."] + failures
        self.marked.clear()
        await self.after_change([row.location for row in rows], messages)

    async def review_removal(self, rows):
        count = len(rows)
        globals_count = sum(row.location.scope == "global" for row in rows)
        summary = f"{count} selected · {globals_count} global · {count - globals_count} project"
        targets = []
        for row in rows:
            location = row.location
            path = safe_text(short_path(location.config_path))
            targets.append(f"{location.agent.name} · {location.scope} · {path}")
        index = 0

        def move(delta):
            nonlocal index
            index = max(0, min(count - 1, index + delta))

        def target_list():
            return [("class:selected" if i == index else "", line + ("\n" if i + 1 < count else ""))
                    for i, line in enumerate(targets)]

        parts = [Label(summary, style="class:caution" if globals_count else "class:section"),
                 Label(lambda: f"↑↓ Review targets  {index + 1}/{count}"),
                 Window(FormattedTextControl(target_list, get_cursor_position=lambda: Point(0, index)),
                        wrap_lines=True, height=Dimension(min=1, max=8), dont_extend_height=True)]
        return await self.ask("Remove marked hooks", HSplit(parts), lambda: True, accept=f"Remove {count}",
                              move=move, destructive=True)

    async def launch(self):
        location = self.rows[self.index].location if self.rows else None
        agent = location.agent if location else hooks.CODEX
        if agent is hooks.AGY:
            await self.show_information("Launch session", "Launch supports Codex and Claude Code only.")
            return
        directory = location.directory.parent if location and location.scope == "project" else Path.cwd()
        mode = True
        while True:
            directory = hooks.resolve_search_root(directory)
            agents = choice_list(AGENT_CHOICES[:2], agent)
            modes = choice_list(MODE_CHOICES, mode)
            body = HSplit([self.path_label(directory), Label("p Change project", style="class:hint"),
                           *self.agent_mode_fields(agents, modes)])
            result = await self.ask("Launch session", body, lambda: (agents.current_value, modes.current_value),
                                    accept="Review", focus=agents, lists=(agents, modes), shortcuts={"p": "project"},
                                    tab_hint=lambda: "to mode" if self.app.layout.has_focus(agents) else "to agent")
            if result is None:
                return
            if result == "project":
                agent, mode = agents.current_value, modes.current_value
                directory = await self.choose_project("Launch in project", initial=directory) or directory
                continue
            agent, mode = result
            summary = [("class:section", f"{agent.name} · One session"), short_path(directory),
                       ("class:section" if mode else "class:caution", MODE_NAMES[mode])]
            reviewed = review_related_hooks(hooks.current_hook_locations(directory, agent), mode, summary)
            confirmed = await self.confirm("Start session", summary, accept="Start", back=True)
            if confirmed is None:
                continue
            if not confirmed:
                return
            self.verify(reviewed)
            launch = hooks.launch_claude if agent is hooks.CLAUDE else hooks.launch_codex
            self.busy = True
            try:
                status = await run_in_terminal(lambda: launch(workspace_only=mode, directory=directory), in_executor=True)
            finally:
                self.busy = False
            self.catalog.visit(directory)
            self.notice = f"{agent.name} session exited with status {status}."
            self.save()
            return

    async def show_help(self):
        lines = [
            ("class:section", "Hooks"),
            "● Active   Ⅱ Paused   ! Needs attention",
            "↑↓      Move between choices or hooks",
            "Enter   Select a choice or manage a hook",
            "h       View this hook's approval history",
            "a       Add a persistent hook",
            "l       Launch Codex or Claude Code once",
            "/       Filter hooks · Enter keeps filter",
            "Space   Mark or unmark a hook",
            "A       Mark shown hooks or clear marks",
            "b       Review removal of marked hooks",
            "        or the current hook if unmarked",
            ("class:section", "Navigation"),
            "Tab     Next field or button",
            "← →     Move between buttons",
            "Esc     Go back, cancel or clear filter",
            ",       Settings",
            "r       Refresh hooks",
            "q       Quit",
        ]
        await self.confirm("Keyboard help", lines, accept="Close", show_cancel=False)


def run():
    return TerminalUI().app.run()
