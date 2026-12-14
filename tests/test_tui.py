import asyncio
import io
import json
import subprocess
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import ColorDepth, DummyOutput

import agent_auto_approve_tui as tui
import codex_approval_hook as hooks


class TerminalEntryTests(unittest.TestCase):
    def test_console_opens_tui_only_for_interactive_no_argument_invocation(self):
        terminal = mock.Mock()
        terminal.isatty.return_value = True
        with mock.patch.dict(os.environ, {"TERM": "xterm"}), \
                mock.patch.object(sys, "stdin", terminal), mock.patch.object(sys, "stdout", terminal), \
                mock.patch.object(sys, "argv", ["agent-auto-approve"]), mock.patch.object(tui, "run", return_value=0) as run, \
                mock.patch.object(hooks, "cli", return_value=7) as cli:
            self.assertEqual(hooks.console_cli(), 0)
            run.assert_called_once()
            cli.assert_not_called()
            with mock.patch.object(sys, "argv", ["agent-auto-approve", "hooks"]):
                self.assertEqual(hooks.console_cli(), 7)
            with mock.patch.object(sys, "stdin", io.StringIO()):
                self.assertEqual(hooks.console_cli(), 7)
            run.assert_called_once()


class TerminalFlowTests(unittest.TestCase):
    def run_keyboard(self, exercise, size=None):
        async def run(root, pipe):
            output = DummyOutput()
            if size:
                output.get_size = lambda: size
            ui = tui.TerminalUI(input=pipe, output=output)
            errors = []
            asyncio.get_running_loop().set_exception_handler(lambda _loop, context: errors.append(context))
            app = asyncio.create_task(ui.app.run_async(set_exception_handler=False))

            async def press(keys, done):
                pipe.send_text(keys)
                # Short sleeps can finish early on Windows. Give the terminal
                # time to distinguish a standalone Esc from a key sequence.
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 3
                while loop.time() < deadline:
                    if isinstance(done, str):
                        # Tab traversal needs the dialog's focusable controls in the rendered layout.
                        if ui.dialog and ui.dialog.title == done and f"| {done} |" in screen_text(ui):
                            return
                    elif done():
                        return
                    if app.done():
                        await app
                        break
                    await asyncio.sleep(0.01)
                self.fail(f"Input {keys!r} did not complete: {ui.notice}\n{screen_text(ui)}")

            try:
                await press("", lambda: ui.app.is_running and ui.scanning is None and ui.notice.startswith("Scanned"))
                await exercise(root, ui, press)
                await press("q", app.done)
                self.assertEqual(await app, 0)
                self.assertFalse(errors)
            finally:
                if not app.done():
                    ui.app.exit(result=1)
                    await app

        with tempfile.TemporaryDirectory() as temporary, create_pipe_input() as pipe:
            root = Path(temporary).resolve()
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(root / "codex-home"),
                                               "CLAUDE_CONFIG_DIR": str(root / "claude-home")}), \
                    mock.patch.object(hooks.Path, "home", return_value=root), \
                    mock.patch.object(hooks.Path, "cwd", return_value=root), \
                    mock.patch.object(hooks, "reload_running_codex", return_value=False):
                asyncio.run(run(root, pipe))

    def test_marks_and_filter_limit_removal_to_reviewed_hooks(self):
        async def exercise(root, ui, press):
            for name in ("alpha", "beta", "gamma", "delta"):
                (root / name).mkdir()
                hooks.install_hook(root / name, workspace_only=True, report=lambda _: None)
            await press("r", lambda: len(ui.rows) == 4 and not ui.scanning)
            await press(" \x1b[B ", lambda: len(ui.marked) == 2)
            await press("/GAMMA", lambda: ui.filtering and len(ui.rows) == 1)
            await press("\r", lambda: not ui.filtering)
            await press("b", lambda: "hidden" in ui.notice)
            self.assertIsNone(ui.dialog)
            await press("\x1b", lambda: len(ui.rows) == 4)
            await press("b", "Remove marked hooks")
            await press("\t\r", lambda: not ui.busy and len(ui.rows) == 2)
            self.assertEqual({r.location.directory.parent.name for r in ui.rows}, {"delta", "gamma"})
            self.assertFalse(ui.marked)
            await press("/gamma\r", lambda: not ui.filtering and len(ui.rows) == 1)
            await press("b", "Remove selected hook")
            await press("\t\r", lambda: not ui.busy and not ui.rows)
            await press("\x1b", lambda: len(ui.rows) == 1)
            self.assertEqual(ui.rows[0].location.directory, root / "delta" / ".codex")

        self.run_keyboard(exercise)

    def test_dialog_colors_button_order_and_safe_default(self):
        async def exercise(root, ui, press):
            def rendered_attrs(fragment):
                screen = ui.app.renderer.last_rendered_screen
                cell = next(c for line in screen.data_buffer.values() for c in line.values()
                            if fragment in c.style and "dialog.body" in c.style)
                return ui.app.renderer.style.get_attrs_for_style_str(cell.style)

            await press("a", "Add hook")
            self.assertFalse(ui.dialog_buttons)
            self.assertIn("Enter Select", screen_text(ui))
            panel = rendered_attrs("frame.border")
            field = rendered_attrs("text-area")
            selected = rendered_attrs("class:selected")
            for attrs in (panel, field, selected):
                self.assertFalse(attrs.reverse)
                self.assertLess(max(bytes.fromhex(attrs.bgcolor)), 128)
            self.assertEqual(len({panel.bgcolor, field.bgcolor, selected.bgcolor}), 3)
            self.assertNotIn("Type to filter", screen_text(ui))
            await press("\r", "Register hook")
            self.assertIn("● Codex", screen_text(ui))
            self.assertIn("● Workspace only", screen_text(ui))
            self.assertIn("Tab to mode", screen_text(ui))
            self.assertIn("Enter Review", screen_text(ui))
            self.assertFalse(ui.dialog_buttons)
            await press("\r", "Apply hook settings")
            self.assertEqual([b.text for b in ui.dialog_buttons], ["Apply", "Cancel"])
            self.assertTrue(ui.app.layout.has_focus(ui.dialog_buttons[-1]))
            focused = rendered_attrs("button.focused")
            self.assertEqual(focused.bgcolor, selected.bgcolor)
            self.assertTrue(focused.underline)
            await press("\x1b[D", lambda: "Enter Apply" in screen_text(ui))
            await press("\x1b[C", lambda: "Enter Cancel" in screen_text(ui))
            await press("\r", lambda: not ui.working)
            self.assertFalse((root / ".codex" / "hooks.json").exists())

        with mock.patch.object(DummyOutput, "get_default_color_depth", return_value=ColorDepth.DEPTH_8_BIT):
            self.run_keyboard(exercise)

    def test_no_results_hide_selection_and_keep_search_open(self):
        async def exercise(root, ui, press):
            await press("a", "Add hook")
            await press("nothing-matches", lambda: "No matches" in screen_text(ui))
            self.assertNotIn("Enter Select", screen_text(ui))
            self.assertNotIn("Auto-approve for one session", screen_text(ui))
            self.assertIn("Esc Cancel", screen_text(ui))
            self.assertNotIn("Tab Move", screen_text(ui))
            self.assertFalse(ui.dialog_buttons)
            await press("\r!", lambda: "nothing-matches!" in screen_text(ui))
            self.assertEqual(ui.dialog.title, "Add hook")
            await press("\x1b", lambda: not ui.working)
            self.assertFalse(ui.rows)
        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_small_screen_settings_retain_selection_and_help_scrolls(self):
        async def exercise(root, ui, press):
            await press(",", "Settings")
            self.assertFalse(ui.dialog_buttons)
            self.assertNotIn("Save", screen_text(ui))
            await press("\x1b[B" * 4, lambda: "contain secrets" in screen_text(ui))
            await press("\r", lambda: "Unsaved changes" in screen_text(ui))
            self.assertIn("› [x] Include commands", screen_text(ui))
            await press("\x1b[B\r", lambda: "Keep history for 30 days" in screen_text(ui))
            self.assertIn("Enter Change", screen_text(ui))
            self.assertIn("Tab to Save", screen_text(ui))
            self.assertEqual([b.text for b in ui.dialog_buttons], ["Save", "Cancel"])
            await press("\x1b", lambda: not ui.working)
            self.assertEqual(hooks.history_settings(), hooks.HISTORY_DEFAULTS)
            await press("?", "Keyboard help")
            self.assertIn("↑↓ Review", screen_text(ui))
            self.assertFalse(ui.dialog_buttons)
            await press("\x1b[B" * 22, lambda: "Quit" in screen_text(ui))
            self.assertIn("Enter Close", screen_text(ui))
            await press("\r", lambda: not ui.working)
        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_settings_only_offer_available_actions(self):
        async def exercise(root, ui, press):
            await press(",", "Settings")
            self.assertNotIn("Clear all history", screen_text(ui))
            self.assertFalse((hooks.data_dir() / "history.db").exists())
            await press("\x1b[B\r", lambda: "Tab to Save" in screen_text(ui))
            await press("\r", lambda: "Esc Back" in screen_text(ui))
            self.assertFalse(ui.dialog_buttons)
            await press("\x1b", lambda: not ui.working)
            hooks.install_hook(root, report=lambda _: None)
            await press("r", lambda: not ui.scanning and "h History" in screen_text(ui))
            row = ui.rows[0]
            hooks.record_request(row.location, row.hook_id, False, {}, "test", {}, "Approved", "All requests")
            await press(",", "Settings")
            self.assertIn("Clear all history", screen_text(ui))
            await press("\x1b[B" * 6 + "\r", "Clear history")
            self.assertIn("All hooks", screen_text(ui))
            await press("\r", "Settings")
            self.assertTrue(hooks.has_history())
            await press("\r", "Clear history")
            await press("\t\r", "Settings")
            self.assertFalse(hooks.has_history())
            self.assertNotIn("Clear all history", screen_text(ui))
            await press("\x1b", lambda: not ui.working)

        self.run_keyboard(exercise)

    def test_typeahead_updates_the_approval_mode_before_review(self):
        async def exercise(root, ui, press):
            await press("l", "Launch session")
            await press("\ta", lambda: "Includes paths outside" in screen_text(ui))
            await press("\t\r", "Start session")
            self.assertIn("All requests", screen_text(ui))
            await press("\r", lambda: not ui.working)
        self.run_keyboard(exercise)

    def test_only_one_launch_group_is_focused(self):
        async def exercise(root, ui, press):
            def active_choices():
                screen = ui.app.renderer.last_rendered_screen
                return [c for line in screen.data_buffer.values() for c in line.values()
                        if c.char == "●" and "choice-focus" in c.style]
            await press("l", "Launch session")
            self.assertEqual(len(active_choices()), 1)
            self.assertIn("Tab to mode", screen_text(ui))
            self.assertIn("p Change project", screen_text(ui))
            self.assertFalse(ui.dialog_buttons)
            await press("\t\x1b[B", lambda: "Includes paths outside" in screen_text(ui))
            self.assertEqual(len(active_choices()), 1)
            self.assertIn("Tab to agent", screen_text(ui))
            await press("p", "Launch in project")
            await press("\x1b", "Launch session")
            self.assertIn("Includes paths outside", screen_text(ui))
            await press("\r", "Start session")
            self.assertIn("Tab to Start", screen_text(ui))
            self.assertIn("Enter Cancel", screen_text(ui))
            await press("\r", lambda: not ui.working)
        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_empty_history_has_one_exit_and_no_clear_action(self):
        async def exercise(root, ui, press):
            hooks.install_hook(root, workspace_only=True, report=lambda _: None)
            await press("r", lambda: ui.rows and not ui.scanning)
            await press("\r", "Codex / project")
            await press("\r", "Approval history")
            text = screen_text(ui)
            self.assertIn("No recorded events", text)
            self.assertIn("Enter Back", text)
            self.assertFalse(ui.dialog_buttons)
            for label in ("Clear", "Cancel", "PgUp", "Reading history", "0/0", "Filter"):
                self.assertNotIn(label, text)
            await press("\r", "Codex / project")
            await press("\x1b", lambda: not ui.working)
        self.run_keyboard(exercise)

    def test_first_run_and_project_requirements(self):
        async def exercise(root, ui, press):
            await press("", lambda: "Enter Select" in screen_text(ui))
            self.assertEqual(screen_text(ui).count("Run once"), 1)
            self.assertIn("› Run once", screen_text(ui))
            self.assertIn("until you remove it", screen_text(ui))
            await press("\r", "Launch session")
            await press("\r", "Start session")
            self.assertIn("One session", screen_text(ui))
            self.assertIn("Enter Cancel", screen_text(ui))
            await press("\t", lambda: "Enter Start" in screen_text(ui))
            await press("\t", lambda: "Enter Cancel" in screen_text(ui))
            await press("\r", lambda: not ui.working)
            await press("\x1b[B", lambda: "› Add a hook" in screen_text(ui))
            self.assertIn("› Add a hook", screen_text(ui))
            await press("\r", "Add hook")
            await press("\r", "Register hook")
            self.assertIn("needs .claude", screen_text(ui))
            self.assertIn("needs .agents", screen_text(ui))
            await press("\x1b[B", lambda: "Choose another agent" in screen_text(ui))
            self.assertNotIn("Enter Review", screen_text(ui))
            self.assertNotIn("Approval mode", screen_text(ui))
            self.assertNotIn("Tab to mode", screen_text(ui))
            await press("\r\t\x1b[A", lambda: "Enter Review" in screen_text(ui))
            await press("\x1b", "Add hook")
            await press("\x1b", lambda: not ui.working)
            self.assertFalse(ui.rows)

        self.run_keyboard(exercise)

    def test_back_retains_project_agent_and_pending_mode(self):
        async def exercise(root, ui, press):
            (root / "service" / ".claude").mkdir(parents=True)
            await press("r", lambda: not ui.scanning and root / "service" in ui.catalog.projects)
            await press("a", "Add hook")
            await press("service\r", "Register hook")
            await press("\t\x1b[B\r", "Apply hook settings")
            self.assertIn("Esc Back", screen_text(ui))
            await press("\x1b", "Register hook")
            self.assertIn("● All requests", screen_text(ui))
            self.assertIn("● Claude Code", screen_text(ui))
            await press("\x1b", "Add hook")
            await press("\r", "Register hook")
            self.assertIn(str(Path("~") / "service"), screen_text(ui))
            await press("\r", "Apply hook settings")
            await press("\r", lambda: not ui.working)
            self.assertFalse(list(root.rglob("settings.local.json")))
            self.assertFalse(ui.rows)

        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_back_from_launch_review_preserves_choices(self):
        async def exercise(root, ui, press):
            await press("\r", "Launch session")
            await press("\x1b[B\t\x1b[B\r", "Start session")
            await press("\x1b", "Launch session")
            self.assertIn("● Claude Code", screen_text(ui))
            self.assertIn("● All requests", screen_text(ui))
            await press("\x1b", lambda: not ui.working)

        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_workspace_filter_ignores_substrings_in_paths(self):
        async def exercise(root, ui, press):
            for name, limited in (("node-app", True), ("yesterday", False)):
                project = root / name
                project.mkdir()
                hooks.install_hook(project, workspace_only=limited, report=lambda _: None)
            await press("r", lambda: len(ui.rows) == 2 and not ui.scanning)
            for query, name in (("No", "yesterday"), ("YES", "node-app"), ("node", "node-app")):
                await press("/" + query + "\r", lambda: not ui.filtering and len(ui.rows) == 1)
                self.assertEqual(ui.rows[0].location.directory.parent.name, name)
                await press("\x1b", lambda: len(ui.rows) == 2)

        self.run_keyboard(exercise)

    def test_unmarked_removal_only_affects_current_row(self):
        async def exercise(root, ui, press):
            hooks.install_hook(report=lambda _: None)
            for name in ("alpha", "beta"):
                (root / name).mkdir()
                hooks.install_hook(root / name, workspace_only=True, report=lambda _: None)
            await press("r", lambda: len(ui.rows) == 3 and not ui.scanning)
            self.assertEqual(ui.table_text()[0][1].split()[3], "All")
            await press("/No\r", lambda: not ui.filtering and len(ui.rows) == 1)
            self.assertEqual(ui.rows[0].location.scope, "global")
            self.assertNotIn("All requests", str(ui.detail_text()))
            self.assertIn("hooks.json", str(ui.detail_text()))
            await press("\x1b", lambda: len(ui.rows) == 3)
            await press("/all requests\r", lambda: not ui.filtering and len(ui.rows) == 1)
            self.assertEqual(ui.rows[0].location.scope, "global")
            await press("\x1b", lambda: len(ui.rows) == 3)
            await press("\x1b[B", lambda: "outside this workspace" in screen_text(ui))
            await press("l", "Launch session")
            await press("\r", "Start session")
            self.assertIn("May also approve outside this workspace", screen_text(ui))
            await press("\r", lambda: not ui.working)
            await press("b", "Remove selected hook")
            self.assertNotIn("0 global", screen_text(ui))
            self.assertIn("Codex / project", screen_text(ui))
            self.assertIn("alpha", screen_text(ui))
            self.assertEqual([b.text for b in ui.dialog_buttons], ["Remove", "Cancel"])
            await press("\t\r", lambda: not ui.working and len(ui.rows) == 2)
            self.assertEqual(ui.rows[0].location.scope, "global")
            self.assertEqual(ui.rows[1].location.directory.parent, root / "beta")

        self.run_keyboard(exercise)

    def test_mark_shown_review_scroll_and_clear(self):
        async def exercise(root, ui, press):
            hooks.install_hook(report=lambda _: None)
            for index in range(10):
                project = root / f"site{index}"
                project.mkdir()
                hooks.install_hook(project, workspace_only=True, report=lambda _: None)
            await press("r", lambda: len(ui.rows) == 11 and not ui.scanning)
            await press("/site\r", lambda: not ui.filtering and len(ui.rows) == 10)
            await press("A", lambda: len(ui.marked) == 10)
            await press("b", "Remove marked hooks")
            self.assertIn("10 selected · 0 global", screen_text(ui))
            await press("\x1b[B" * 9, lambda: "10/10" in screen_text(ui))
            self.assertIn("site9", screen_text(ui))
            await press("\r", lambda: not ui.working)
            await press("A", lambda: not ui.marked)
            self.assertEqual(len(ui.all_rows), 11)
            await press("b", "Remove selected hook")
            await press("\t\r", lambda: not ui.working and len(ui.rows) == 9)
            self.assertEqual(len(ui.all_rows), 10)

        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_management_cli_and_keyboard_share_state(self):
        from test_approval_hook import hook_argv

        async def exercise(root, ui, press):
            env = dict(os.environ, HOME=str(root), USERPROFILE=str(root))

            def cli(*args):
                return subprocess.run([sys.executable, hooks.__file__, *args], cwd=root, env=env, check=True,
                                      capture_output=True, text=True).stdout

            cli("install", ".", "--workspace-only")
            cli("pause", ".")
            cli("config", "set", "retention-days", "30")
            await press("r", lambda: ui.rows and not ui.scanning)
            self.assertTrue(ui.rows[0].paused)
            await press("/paused\r", lambda: not ui.filtering and len(ui.rows) == 1)
            await press("\x1b", lambda: not ui.filter_input.text)
            await press("\r", "Codex / project")
            await press("\x1b[B\x1b[B\r", "Resume hook")
            await press("\t\r", lambda: not ui.working and not ui.rows[0].paused)
            self.assertIn("project\tactive", cli("hooks", "--current", "--status"))
            await press(",", "Settings")
            self.assertIn("30 days", screen_text(ui))
            await press("\x1b[B" * 4 + "\r", lambda: "[x] Include commands" in screen_text(ui))
            await press("\t\r", lambda: not ui.working)
            self.assertIn("details\ton", cli("config"))
            config = hooks.hook_config(ui.rows[0].location.config_path)
            cmd = hook_argv(config["hooks"]["PermissionRequest"][0]["hooks"][0])
            data = dict(hook_event_name="PermissionRequest", tool_name="Bash",
                        cwd=str(root), tool_input=dict(command="echo test"))
            subprocess.run(cmd, cwd=root, env=env, input=json.dumps(data), text=True, check=True)
            await press("\r", "Codex / project")
            await press("\r", "Approval history")
            self.assertIn("Passed", screen_text(ui))
            await press("/", "Filter history")
            self.assertNotIn("Enter Apply", screen_text(ui))
            await press("bash\r", "Approval history")
            await press("\r", "Approval details")
            self.assertIn("echo test", screen_text(ui))
            await press("\r", "Approval history")
            self.assertIn("x Reset filter", screen_text(ui))
            self.assertNotIn("c Clear", screen_text(ui))
            await press("cx", lambda: "c Clear history" in screen_text(ui))
            await press("c", "Clear history")
            self.assertIn("Enter Cancel", screen_text(ui))
            await press("\r", "Approval history")
            self.assertIn("Passed", screen_text(ui))
            await press("c", "Clear history")
            await press("\t\r", "Approval history")
            self.assertIn("No matching", cli("history", "."))
            await press("\x1b", "Codex / project")
            await press("\x1b[B\x1b[B\r", "Pause hook")
            await press("\t\r", lambda: not ui.working and ui.rows[0].paused)
            self.assertIn("(paused)", cli("hooks", "--current"))

        self.run_keyboard(exercise)

    def test_history_paging_in_small_terminal(self):
        async def exercise(root, ui, press):
            hooks.install_hook(report=lambda _: None)
            await press("r", lambda: not ui.scanning and "h History" in screen_text(ui))
            row = ui.rows[0]
            # Keep wrapping independent of the runner's temporary directory.
            short_project = Path(root.anchor) / "demo"
            long_project = short_project / "team-service-production" / "reports"
            for i in range(51):
                project = long_project if i == 0 else short_project
                hooks.record_request(row.location, row.hook_id, False, {"cwd": str(project)}, f"tool{i}", {},
                                     "Approved", "All requests")
            self.assertIn("h History", screen_text(ui))
            await press("h", "Approval history")
            self.assertFalse(ui.dialog_buttons)
            self.assertIn("tool50", screen_text(ui))
            await press("\r", "Approval details")
            self.assertNotIn("↑↓ Review", screen_text(ui))
            self.assertIn(str(short_project), screen_text(ui))
            await press("\r", "Approval history")
            await press("\x1b[6~", lambda: "tool0 " in screen_text(ui))
            await press("\r", "Approval details")
            self.assertIn("↑↓ Review", screen_text(ui))
            self.assertIn("All requests", screen_text(ui))
            self.assertIn("Decision", screen_text(ui))
            self.assertNotIn("reports", screen_text(ui))
            await press("\x1b[B" * 10, lambda: "Project" in screen_text(ui))
            self.assertIn("reports", screen_text(ui))
            await press("\r", "Approval history")
            await press("\x1b[5~", lambda: "tool50" in screen_text(ui))
            await press("\x1b", lambda: not ui.working)

        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_add_review_change_and_remove(self):
        async def exercise(root, ui, press):
            expected = root / ".codex" / "hooks.json"
            self.assertFalse(ui.rows)
            self.assertEqual(ui.column_headers().split(), ["Agent", "Scope", "Mode", "Directory"])
            for apply in (False, True):
                await press("a", "Add hook")
                await press("\r", "Register hook")
                await press("\r", "Apply hook settings")
                if apply:
                    await press("\t\r", lambda: not ui.working and expected.exists())
                else:
                    await press("\r", lambda: not ui.working)
                    self.assertFalse(expected.exists())
            self.assertTrue(ui.rows[0].workspace_only)
            self.assertEqual(ui.table_text()[0][1].split(), ["●", "Codex", "Project", "Workspace", "~"])
            self.assertEqual(ui.catalog.recent, [root])
            await press("\r", "Codex / project")
            self.assertIn("Switch to All requests", screen_text(ui))
            await press("\x1b[B\r", "Apply hook settings")
            self.assertIn("Workspace only → All requests", screen_text(ui))
            self.assertIn("Includes paths outside", screen_text(ui))
            self.assertIn("Enter Cancel", screen_text(ui))
            await press("\x1b", "Codex / project")
            self.assertIn("› Switch to All requests", screen_text(ui))
            self.assertTrue(ui.rows[0].workspace_only)
            await press("\r", "Apply hook settings")
            await press("\t\r", lambda: not ui.working and ui.rows[0].workspace_only is False)
            await press("b", "Remove selected hook")
            await press("\t\r", lambda: not ui.working and not ui.rows)
            self.assertIsNone(hooks.installation_at(root / ".codex", "project", hooks.CODEX))

        self.run_keyboard(exercise)

    def test_registration_switches_between_existing_and_new_hooks(self):
        async def exercise(root, ui, press):
            (root / ".claude").mkdir()
            hooks.install_hook(root, workspace_only=True, report=lambda _: None)
            await press("a", "Add hook")
            await press("\r", "Register hook")
            self.assertIn("Enter Manage", screen_text(ui))
            self.assertNotIn("Approval mode", screen_text(ui))
            await press("\r", "Codex / project")
            await press("\x1b", "Register hook")
            await press("\x1b[B", lambda: "Tab to mode" in screen_text(ui))
            await press("\t\x1b[B\r", "Apply hook settings")
            self.assertIn("Claude Code / project", screen_text(ui))
            self.assertIn("All requests", screen_text(ui))
            await press("\t\r", lambda: not ui.working)
            self.assertTrue(hooks.inspect_hook(tui.project_location(root, hooks.CODEX)).workspace_only)
            self.assertIs(hooks.inspect_hook(tui.project_location(root, hooks.CLAUDE)).workspace_only, False)

        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_global_scope_and_default_launch_directory(self):
        async def exercise(root, ui, press):
            await press("a", "Add hook")
            await press("\x1b[B", lambda: "› Global" in screen_text(ui))
            self.assertEqual(screen_text(ui).count("All projects"), 1)
            await press("\r", "Register hook")
            self.assertNotIn("All projects", screen_text(ui))
            await press("\r", "Apply hook settings")
            self.assertIn("Codex / global · All projects", screen_text(ui))
            await press("\t\r", lambda: not ui.working and len(ui.rows) == 1)
            with mock.patch.object(hooks, "launch_codex", return_value=0) as start:
                await press("l", "Launch session")
                await press("\r", "Start session")
                self.assertIn("Global hook (Workspace only)", screen_text(ui))
                await press("\t\r", lambda: not ui.working and start.called)
                start.assert_called_once_with(workspace_only=True, directory=root)
            await press("b", "Remove selected hook")
            self.assertIn("global · All projects", screen_text(ui))
            self.assertNotIn("1 selected", screen_text(ui))
            await press("\r", lambda: not ui.working)
            self.assertEqual(len(ui.rows), 1)

        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_history_uses_event_mode_after_switch(self):
        async def exercise(root, ui, press):
            hooks.install_hook(root, workspace_only=False, report=lambda _: None)
            await press("r", lambda: not ui.scanning and "h History" in screen_text(ui))
            row = ui.rows[0]
            hooks.record_request(row.location, row.hook_id, False, {}, "test", {}, "Approved", "test reason")
            await press("\r", "Codex / project")
            self.assertIn("Switch to Workspace only", screen_text(ui))
            await press("\x1b[B\r", "Apply hook settings")
            self.assertIn("All requests → Workspace only", screen_text(ui))
            await press("\t\r", lambda: not ui.working and ui.rows[0].workspace_only)
            await press("h", "Approval history")
            self.assertNotIn("Workspace only", screen_text(ui))
            await press("\r", "Approval details")
            self.assertIn("Mode          all requests", screen_text(ui))
            await press("\r", "Approval history")
            await press("\x1b", lambda: not ui.working)

        self.run_keyboard(exercise)

    def test_find_project_and_launch_selected_or_relative_directory(self):
        async def exercise(root, ui, press):
            project = root / "service"
            (project / ".claude").mkdir(parents=True)
            (project / "src").mkdir()
            await press("r", lambda: project in ui.catalog.projects and not ui.scanning)
            await press("a", "Add hook")
            await press("service\r", "Register hook")
            await press("\r", "Apply hook settings")
            await press("\t\r", lambda: not ui.working and bool(ui.rows))
            self.assertEqual(ui.rows[0].location.directory, project / ".claude")
            for target in (project, project / "src"):
                with mock.patch.object(hooks, "launch_claude", return_value=0) as start:
                    await press("l", "Launch session")
                    if target != project:
                        await press("p", "Launch in project")
                        await press("browse\r", "Browse directory")
                        await press("enter path\r", "Enter path")
                        self.assertIn("Path:", screen_text(ui))
                        self.assertNotIn("Enter Open", screen_text(ui))
                        await press("src\r", "Browse directory")
                        await press("\r", "Launch session")
                    await press("\r", "Start session")
                    await press("\t\r", lambda: not ui.working and start.called)
                    start.assert_called_once_with(workspace_only=True, directory=target)

        self.run_keyboard(exercise)

    def test_settings_and_cached_state_across_launches(self):
        async def exercise(root, ui, press):
            project = root / "work"
            project.mkdir()
            hooks.install_hook(project, workspace_only=True, report=lambda _: None)
            hooks.install_hook(agent=hooks.CLAUDE, report=lambda _: None)
            hooks.install_hook(root, report=lambda _: None)
            await press(",", "Settings")
            self.assertIn("Scan  ~", screen_text(ui))
            await press("\x1b[B" * 6 + "\r", lambda: "Scan  ~" not in screen_text(ui))
            await press("\r", "Browse directory")
            await press("work\r", lambda: tui.short_path(project) in screen_text(ui))
            await press("\r", "Settings")
            await press("\x1b[B\r", lambda: "[ ] Auto scan" in screen_text(ui))
            await press("\t\r", lambda: not ui.working and not ui.scanning and len(ui.rows) == 2)
            self.assertEqual(ui.catalog.roots, [project])
            self.assertEqual(ui.rows[0].location.scope, "global")
            await press("/project\r", lambda: not ui.filtering and len(ui.rows) == 1)
            ui.save()
            with create_pipe_input() as pipe:
                restored = tui.TerminalUI(input=pipe, output=DummyOutput())
                self.assertTrue(restored.cached)
                self.assertEqual(restored.filter_input.text, "project")
                self.assertEqual(restored.rows[0].location.directory.parent, project)
                self.assertFalse(restored.catalog.auto_scan)
                hooks.uninstall_registration("project", project / ".codex", hooks.CODEX, report=lambda _: None)
                with mock.patch.object(hooks, "walk_directories") as walk:
                    restored.startup()
                    walk.assert_not_called()
                self.assertFalse(restored.rows)
                self.assertEqual(len(restored.all_rows), 1)
            self.assertIsNotNone(hooks.installation_at(root / ".codex", "project", hooks.CODEX))

        self.run_keyboard(exercise)

    def test_overlapping_roots_global_hooks_and_saved_selection(self):
        async def exercise(root, ui, press):
            project = root / "work"
            (project / ".claude").mkdir(parents=True)
            (project / ".agents").mkdir()
            for agent in hooks.AGENTS.values():
                hooks.install_hook(project, agent=agent, workspace_only=True, report=lambda _: None)
            hooks.install_hook(agent=hooks.CODEX, report=lambda _: None)
            ui.catalog.roots = [project, root]
            with mock.patch.object(hooks, "walk_directories", wraps=hooks.walk_directories) as walk:
                await press("r", lambda: not ui.scanning and len(ui.rows) == 4)
                self.assertEqual(walk.call_count, 1)
            self.assertEqual(set(ui.catalog.projects), {project})
            self.assertIn("4 hooks", ui.heading())
            await press("/project\r", lambda: not ui.filtering and len(ui.rows) == 3)
            await press("\x1b[B", lambda: ui.index == 1)
            ui.save()
            with create_pipe_input() as pipe:
                restored = tui.TerminalUI(input=pipe, output=DummyOutput())
                self.assertEqual(restored.index, 1)
                self.assertEqual(restored.rows[1], ui.rows[1])
                self.assertEqual(restored.catalog.projects, ui.catalog.projects)
            ui.catalog.remember = False
            ui.save()
            restored = tui.Catalog.load()
            self.assertEqual(restored.selected, [])
            self.assertEqual(restored.query, "")

        self.run_keyboard(exercise)

    def test_browse_project_outside_scan_directories(self):
        async def exercise(root, ui, press):
            ui.catalog.roots = []
            project = root / "new-project"
            project.mkdir()
            await press("a", "Add hook")
            await press("browse\r", "Browse directory")
            await press("new-project\r", lambda: tui.short_path(project) in screen_text(ui))
            await press("\r", "Register hook")
            await press("\r", "Apply hook settings")
            self.assertIn("scan directories", screen_text(ui))
            await press("\t\r", lambda: not ui.working and bool(ui.rows))
            self.assertEqual(ui.catalog.roots, [project])
            self.assertEqual(ui.rows[0].location.directory, project / ".codex")
            self.assertEqual(tui.Catalog.load().recent, [project])

        self.run_keyboard(exercise)

    def test_background_scan_animates_and_can_be_cancelled_without_losing_results(self):
        async def exercise(root, ui, press):
            hooks.install_hook(root, workspace_only=True, report=lambda _: None)
            await press("r", lambda: ui.rows and not ui.scanning)
            old = ui.rows[:]

            def walk(*args, progress, **kwargs):
                progress.update(root / "project")
                if not progress.cancelled.wait(10):
                    raise RuntimeError("Expected cancellation")
                progress.update(root / "next")
                yield root, []

            with mock.patch.object(hooks, "walk_directories", walk):
                await press("r", lambda: ui.scan_progress and ui.scan_progress.snapshot()[0])
                first = ui.scan_frame
                status = "".join(text for _, text in ui.notice_text())
                self.assertIn("1 dir", status)
                self.assertIn(tui.short_path(root / "project"), status)
                await press("/", lambda: ui.filtering and first != ui.scan_frame)
                await press("\r", lambda: not ui.filtering)
                await press("\x1b", lambda: not ui.scanning)
            self.assertEqual(ui.rows, old)
            self.assertIsNone(ui.scan_progress)
            self.assertIn("cancelled", ui.notice)

        self.run_keyboard(exercise)

    def test_review_detects_changes_to_global_and_project_hooks(self):
        async def exercise(root, ui, press):
            await press("a", "Add hook")
            await press("\r", "Register hook")
            await press("\r", "Apply hook settings")
            hooks.install_hook(workspace_only=False, report=lambda _: None)
            await press("\t\r", lambda: not ui.working and "settings changed" in ui.notice)
            self.assertFalse((root / ".codex" / "hooks.json").exists())
            self.assertEqual(len(ui.rows), 1)
            hooks.uninstall_registration("global", hooks.CODEX.home(), hooks.CODEX, report=lambda _: None)
            hooks.install_hook(root, workspace_only=False, report=lambda _: None)
            await press("r", lambda: not ui.scanning and ui.rows[0].location.scope == "project")
            with mock.patch.object(hooks, "launch_codex") as launch:
                await press("l", "Launch session")
                await press("\r", "Start session")
                self.assertIn("Project hook (All requests)", screen_text(ui))
                hooks.install_hook(root, workspace_only=True, report=lambda _: None)
                await press("\t\r", lambda: not ui.working and "settings changed" in ui.notice)
                launch.assert_not_called()
                self.assertTrue(ui.rows[0].workspace_only)

        self.run_keyboard(exercise)

    def test_small_terminal_can_review_both_scopes_before_launch(self):
        async def exercise(root, ui, press):
            for project in (root, None):
                hooks.install_hook(project, workspace_only=False, report=lambda _: None)
            await press("r", lambda: not ui.scanning and len(ui.rows) == 2)
            await press("\x1b[Bl", "Launch session")
            await press("\r", "Start session")
            self.assertIn("Global hook (All requests)", screen_text(ui))
            self.assertIn("↑↓ Review", screen_text(ui))
            await press("\x1b[B" * 10, lambda: "9/9" in screen_text(ui))
            self.assertIn(tui.short_path(root / ".codex" / "hooks.json"), screen_text(ui))
            await press("\r", lambda: not ui.working)

        self.run_keyboard(exercise, Size(rows=14, columns=48))

    def test_unreadable_project_is_rechecked_with_auto_scan_off(self):
        async def exercise(root, ui, press):
            config = root / "project" / ".codex" / "hooks.json"
            config.parent.mkdir(parents=True)
            config.write_text("{", encoding="utf-8")
            await press("r", lambda: not ui.scanning and ui.rows and ui.rows[0].error)
            ui.catalog.auto_scan = False
            ui.save()
            with create_pipe_input() as pipe:
                restored = tui.TerminalUI(input=pipe, output=DummyOutput())
                restored.startup()
                self.assertTrue(restored.rows[0].error)
                config.write_text("{}", encoding="utf-8")
                hooks.install_hook(root / "project", workspace_only=True, report=lambda _: None)
                restored.startup()
                self.assertTrue(restored.rows[0].workspace_only)

        self.run_keyboard(exercise)

    def test_removal_rechecks_settings_after_confirmation(self):
        async def exercise(root, ui, press):
            hooks.install_hook(root, workspace_only=True, report=lambda _: None)
            await press("r", lambda: ui.rows and not ui.scanning)
            await press("b", "Remove selected hook")
            hooks.install_hook(root, workspace_only=False, report=lambda _: None)
            await press("\t\r", lambda: "settings changed" in ui.notice)
            self.assertIs(ui.rows[0].workspace_only, False)
            self.assertIsNotNone(hooks.installation_at(root / ".codex", "project", hooks.CODEX))

        self.run_keyboard(exercise)

    def test_edit_during_scan_restarts_discovery(self):
        async def exercise(root, ui, press):
            project = root / "other"
            project.mkdir()
            hooks.install_hook(project, workspace_only=True, report=lambda _: None)
            original = hooks.walk_directories
            scans = []

            def walk(directory, *, progress, **kwargs):
                scans.append(progress)
                if len(scans) == 1:
                    if not progress.cancelled.wait(10):
                        raise RuntimeError("Old scan still running")
                    progress.check_cancelled()
                yield from original(directory, progress=progress, **kwargs)

            with mock.patch.object(hooks, "walk_directories", walk):
                await press("r", lambda: len(scans) == 1)
                await press("a", "Add hook")
                await press("\r", "Register hook")
                await press("\r", "Apply hook settings")
                await press("\t\r", lambda: not ui.scanning and len(ui.rows) == 2)
            self.assertEqual(len(scans), 2)
            self.assertTrue(scans[0].cancelled.is_set())
            self.assertEqual(ui.rows[ui.index].location.directory.parent, root)

        self.run_keyboard(exercise)

    def test_readable_columns_and_history_in_both_layouts(self):
        async def exercise(root, ui, press):
            project = root / "work" / "프로젝트" / "mobile" / "team-service-production"
            project.mkdir(parents=True)
            hooks.install_hook(project, workspace_only=True, report=lambda _: None)
            await press("r", lambda: not ui.scanning and "h History" in screen_text(ui))
            row = ui.rows[0]
            text = screen_text(ui)
            self.assertIn("Project  Workspace  ", text)
            self.assertIn("team-service-production", text)
            self.assertNotIn("A Mark shown", text)
            self.assertIn("? Help", text)
            for reason in ("Outside workspace", "Unverified command"):
                hooks.record_request(row.location, row.hook_id, True, {}, "request_permissions", {}, "Passed", reason)
            await press("\r", "Codex / project")
            await press("\r", "Approval history")
            text = screen_text(ui)
            self.assertIn("request_permissions", text)
            self.assertIn("Unverified command", text)
            if ui.width == 48:
                self.assertIn("Reason  Unverified command", text)
                await press("\x1b[B", lambda: "Reason  Outside workspace" in screen_text(ui))
            else:
                self.assertIn("Decision  Reason", text)
                self.assertIn("Passed    Outside workspace", text)
            await press("\x1b", "Codex / project")
            await press("\x1b", lambda: not ui.working)

        for size in (Size(rows=14, columns=48), Size(rows=24, columns=80)):
            with self.subTest(size=size):
                self.run_keyboard(exercise, size)

    def test_path_shortening_preserves_project_identity(self):
        parent = Path.home() / "development" / "projects" / "worktree"
        for name in ("alpha-production", "bravo-production", "결제시스템-운영프로젝트"):
            project = parent / name
            text = tui.compact_path(project / ".codex" / "hooks.json", 42)
            self.assertIn(name, text)
            for width in (8, 14, 16, 42):
                self.assertLessEqual(tui.get_cwidth(tui.compact_path(project, width)), width)
        self.assertNotEqual(tui.compact_path(parent / "alpha-production", 14),
                            tui.compact_path(parent / "bravo-production", 14))

    def test_long_paths_keep_distinct_project_names(self):
        root = Path.home() / "projects" / "개발" / "long-shared-directory"
        for width in (17, 40):
            for name in ("serviceA", "serviceB"):
                text = tui.compact_path(root / name / ".claude", width)
                self.assertLessEqual(tui.get_cwidth(text), width)
                self.assertIn(name, text)


def screen_text(ui):
    screen = ui.app.renderer.last_rendered_screen
    return "\n".join("".join(line[x].char for x in sorted(line)) for line in screen.data_buffer.values())
