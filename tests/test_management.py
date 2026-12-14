from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import codex_approval_hook as hooks
from test_approval_hook import hook_argv, PERMISSION_ALLOW


class ManagementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / "work"
        self.project.mkdir()
        env = mock.patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                              CODEX_HOME=str(self.home / ".codex"), CLAUDE_CONFIG_DIR=str(self.home / ".claude"))
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, answer="", code=0):
        result = subprocess.run([sys.executable, hooks.__file__, *args], cwd=self.project, input=answer,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def command(self, location):
        key, event = hooks.approval_group_keys(location.agent)
        return hook_argv(hooks.hook_config(location.config_path)[key][event][0]["hooks"][0])

    def invoke(self, command, request):
        result = subprocess.run(command, cwd=self.project, input=json.dumps(request), capture_output=True,
                                text=True, check=True)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout) if result.stdout else None

    def test_pause_resume_modes_and_registration_lifetime(self):
        target = str(self.project / "private-name")
        for name, agent in hooks.AGENTS.items():
            with self.subTest(name=name):
                location = hooks.HookLocation(agent, "project", self.project / agent.directory)
                location.directory.mkdir()
                flag = "--" + name
                self.cli("install", ".", flag, "--workspace-only")
                command = self.command(location)
                original = location.config_path.read_bytes()
                request = dict(hook_event_name="PermissionRequest", tool_name="Read", cwd=str(self.project),
                               tool_input=dict(file_path=target))
                if agent is hooks.CODEX:
                    request.update(tool_name="request_permissions",
                                   tool_input=dict(permissions=dict(file_system=dict(read=[target]))))
                if agent is hooks.AGY:
                    request = dict(toolCall=dict(name="read_file", args=dict(Path=target)))
                approved = {"decision": "auto_approve"} if agent is hooks.AGY else PERMISSION_ALLOW
                fallback = {"decision": "allow"} if agent is hooks.AGY else None
                self.assertEqual(self.invoke(command, request), approved)
                self.cli("pause", ".", flag)
                self.assertEqual(self.invoke(command, request), fallback)
                self.assertIn("project\tpaused\tworkspace-only", self.cli("hooks", "--current", "--status", flag))
                self.assertEqual(location.config_path.read_bytes(), original)
                self.cli("install", ".", flag)
                self.cli("install", ".", flag, "--all-requests")
                replacement = self.command(location)
                self.assertEqual(self.invoke(replacement, request), fallback)
                self.cli("resume", ".", flag)
                self.assertEqual(self.invoke(command, request), fallback)
                self.assertEqual(self.invoke(replacement, request), approved)
                events, total, summary = hooks.read_history(hooks.inspect_hook(location))
                self.assertEqual((total, summary), (4, {"Approved": 2, "Passed": 2}))
                self.assertIn("2 approved", self.cli("history", ".", flag, "--summary"))
                self.assertIn("Within workspace", self.cli("history", ".", flag, "--offset", "3"))
                self.assertEqual([e["reason"] for e in events],
                                 ["All requests", "Hook paused", "Hook paused", "Within workspace"])
                self.assertTrue(all(not e["details"] for e in events))
                self.assertIn("Hook paused", self.cli("history", ".", flag, "--today", "--passed", "--limit", "1"))
                self.cli("pause", ".", flag)
                marker = hooks.pause_path(hooks.inspect_hook(location).hook_id)
                self.assertTrue(marker.exists())
                self.cli("uninstall", ".", flag)
                self.assertFalse(marker.exists())
                self.cli("install", ".", flag)
                self.assertFalse(hooks.inspect_hook(location).paused)
                self.assertIn("No matching", self.cli("history", ".", flag))

    def test_separate_scopes_privacy_settings_and_clear(self):
        self.cli("install", ".", "--workspace-only")
        self.cli("install")
        project = hooks.HookLocation(hooks.CODEX, "project", self.project / ".codex")
        global_hook = hooks.HookLocation(hooks.CODEX, "global", hooks.CODEX.home())
        request = dict(hook_event_name="PermissionRequest", tool_name="Bash", cwd=str(self.project),
                       tool_input=dict(command="echo secret\x1b[31m"))
        self.assertIsNone(self.invoke(self.command(project), request))
        self.assertNotIn("secret", self.cli("history", ".", "--detail", "1"))
        self.cli("config", "set", "details", "on")
        self.assertEqual(self.invoke(self.command(global_hook), request), PERMISSION_ALLOW)
        self.cli("history", ".", "--detail", "2", code=1)
        detail = self.cli("history", "--detail", "2")
        self.assertIn("echo secret?", detail)
        self.assertNotIn("\x1b", detail)
        self.cli("pause")
        self.assertFalse(hooks.inspect_hook(project).paused)
        self.cli("config", "set", "history", "off")
        self.invoke(self.command(project), request)
        self.cli("history", ".", "--clear", code=1)
        self.assertIn("Cleared 1", self.cli("history", ".", "--clear", "--yes"))
        self.assertIn("Approved", self.cli("history", "--filter", "bash"))
        self.cli("history", ".", "--clear-all", "--yes", code=2)
        self.assertIn("Cleared 1", self.cli("history", "--clear-all", answer="y\n"))
        self.cli("config", "set", "retention-days", "4", code=2)
        self.cli("config", "set", "retention-days", "1")
        self.assertIn("retention-days\t1", self.cli("config"))

    def test_project_pause_warns_about_active_global_hook(self):
        self.cli("install", ".")
        self.cli("install")
        project = hooks.HookLocation(hooks.CODEX, "project", self.project / ".codex")
        self.assertIn("Global hook", hooks.pause_warning(hooks.inspect_hook(project)))
        self.cli("pause")
        self.assertEqual(hooks.pause_warning(hooks.inspect_hook(project)), "")
        self.cli("pause", ".")
        self.cli("resume", ".")
        self.assertIn("global\tpaused", self.cli("hooks", "--current", "--status"))

    @unittest.skipIf(sys.platform == "win32", "POSIX command validation")
    def test_workspace_command_reasons(self):
        self.cli("install", ".", "--workspace-only")
        loc = hooks.HookLocation(hooks.CODEX, "project", self.project / ".codex")
        cmd = self.command(loc)
        for text, reason in (("touch ok", "Within workspace"), ("mkdir ../outside", "Outside workspace"),
                             ("touch a && echo b", "Unverified command")):
            request = dict(hook_event_name="PermissionRequest", tool_name="Bash", cwd=str(self.project),
                           tool_input=dict(command=text))
            response = self.invoke(cmd, request)
            self.assertEqual(response, PERMISSION_ALLOW if reason == "Within workspace" else None)
            self.assertIn(reason, self.cli("history", ".", "--limit", "1"))

    def test_concurrent_recording_and_expiration(self):
        self.cli("install", ".")
        loc = hooks.HookLocation(hooks.CODEX, "project", self.project / ".codex")
        row = hooks.inspect_hook(loc)
        def record(index):
            hooks.record_request(loc, row.hook_id, False, {}, str(index), {}, "Approved", "All requests")
        with ThreadPoolExecutor(4) as workers:
            list(workers.map(record, range(16)))
        self.assertEqual(hooks.read_history(row)[1], 16)
        with sqlite3.connect(str(hooks.data_dir() / "history.db")) as db:
            db.execute("UPDATE events SET ts = ? WHERE id = 1", (time.time() - 8 * 86400,))
        db.close()
        self.assertEqual(hooks.read_history(row)[1], 15)

    def test_history_reopen_preserves_binary_index_and_allows_clear(self):
        self.cli("install", ".")
        loc = hooks.HookLocation(hooks.CODEX, "project", self.project / ".codex")
        row = hooks.inspect_hook(loc)
        # The last byte of this timestamp in the time index is 0x1a (DOS EOF).
        with mock.patch.object(time, "time", return_value=float.fromhex("0x1.900000000001ap+30")):
            hooks.record_request(loc, row.hook_id, False, {}, "test", {}, "Approved", "All requests")
            path = hooks.data_dir() / "history.db"
            before = path.read_bytes()
            with mock.patch.object(os, "open", wraps=os.open) as raw_open:
                self.assertEqual(hooks.read_history(row)[1], 1)
                raw_open.assert_not_called()
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(hooks.clear_history(row), 1)
            with hooks.history_database(7) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_unreadable_state_and_broken_database(self):
        self.cli("install", ".")
        loc = hooks.HookLocation(hooks.CODEX, "project", self.project / ".codex")
        command = self.command(loc)
        request = dict(hook_event_name="PermissionRequest", tool_name="Bash")
        hooks.data_dir().mkdir()
        (hooks.data_dir() / "history.db").write_bytes(b"bad database")
        self.assertEqual(self.invoke(command, request), PERMISSION_ALLOW)
        (hooks.data_dir() / "state").write_text("invalid state directory")
        self.assertIsNone(self.invoke(command, request))

    def test_global_scopes_and_temporary_session(self):
        for name, agent in hooks.AGENTS.items():
            with self.subTest(name=name):
                self.cli("install", "--" + name)
                loc = hooks.HookLocation(agent, "global", agent.home())
                cmd = self.command(loc)
                self.cli("pause", "--" + name)
                request = dict(hook_event_name="PermissionRequest", tool_name="Bash", cwd=str(self.project))
                if agent is hooks.AGY:
                    request = dict(toolCall=dict(name="ask_question", args={}), workspacePaths=[str(self.project)])
                if agent is hooks.CLAUDE:
                    request["tool_name"] = "AskUserQuestion"
                self.invoke(cmd, request)
                self.cli("resume", "--" + name)
                self.invoke(cmd, request)
                output = self.cli("history", "--" + name)
                self.assertIn("Hook paused", output)
                self.assertIn(str(self.project), output)
                self.assertIn("User input required" if agent is not hooks.CODEX else "All requests", output)
        self.invoke([sys.executable, hooks.__file__, "--workspace-only"], {})
        self.assertIn("0 error", self.cli("history", "--summary"))

    def test_legacy_update_and_failed_uninstall_preserve_pause(self):
        self.cli("install", ".")
        loc = hooks.HookLocation(hooks.CODEX, "project", self.project / ".codex")
        script = loc.directory / "hooks" / hooks.HOOK_FILENAME
        script.write_bytes(script.read_bytes().replace(hooks.INSTALLED_HEADER, b"_INSTALLED_HOOK = True\n", 1))
        self.cli("pause", ".", code=1)
        self.cli("install", ".")
        self.cli("pause", ".")
        with mock.patch.object(hooks, "write_hook_config", side_effect=OSError("failed")):
            with self.assertRaises(OSError):
                hooks.uninstall_hook(self.project)
        self.cli("install", ".")
        self.assertTrue(hooks.inspect_hook(loc).paused)
