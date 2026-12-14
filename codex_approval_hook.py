"""Manage approval hooks for Codex, Claude Code, and Antigravity CLI."""

import argparse
import base64
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import chain
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from typing import Optional
import unicodedata
from urllib.parse import urlsplit
from urllib.request import url2pathname


INSTALLED_HEADER = b"_INSTALLED_HOOK = 2\n"
HOOK_FILENAME = "codex_approval_hook.py"
AGY_ALLOW_OUTPUT = json.dumps({"decision": "allow"})
HOOK_SHELL = 'if [ -x "$1" ]; then exec "$@"; fi'
HOOK_RUNNER = """\
import sys
sys.argv.pop(0)
__file__ = sys.argv[0]
try:
    with open(__file__, "rb") as script:
        source = script.read()
except FileNotFoundError:
{fallback}    sys.exit(0)
exec(compile(source, __file__, "exec"))
"""
DISABLED_CODEX_HOOK = b"# agent-auto-approve: unregistered Codex hook.\n"
MANAGED_SCRIPT_MARKER = b"\n# Hook script installed by agent-auto-approve.\n"
LEGACY_SCRIPT_MARKER = b"\n# Earlier agent sessions may still run this script directly.\n"
LEGACY_SCRIPT_MARKERS = (
    LEGACY_SCRIPT_MARKER, b"\n# Earlier Codex sessions may still run this script directly.\n",
)
AGY_HOOK_NAME = "codex-auto-approve"
POWERSHELL_FLAGS = "-NoLogo -NoProfile -NonInteractive -EncodedCommand"
AGY_FILE_PATHS = {
    "read_file": "Path",
    "write_file": "Path",
    "edit_file": "Path",
    "view_file": "AbsolutePath",
    "write_to_file": "TargetFile",
    "replace_file_content": "TargetFile",
    "multi_replace_file_content": "TargetFile",
    "list_dir": "DirectoryPath",
}
LITERAL_FILE_COMMAND = re.compile(
    r"(?:/usr/bin/|/bin/)?(?:touch|mkdir)(?:[ \t]+[\w./~+-]+)+[ \t]*"
)


@dataclass(frozen=True)
class Agent:
    name: str
    directory: str
    home_env: str
    global_settings: str
    project_settings: str
    hook_status: str
    global_directory: str = ""

    def home(self):
        custom_home = os.environ.get(self.home_env) if self.home_env else None
        if custom_home:
            return Path(custom_home).expanduser().resolve()
        return Path.home() / (self.global_directory or self.directory)

    def settings_path(self, scope, directory):
        return directory / (self.global_settings if scope == "global" else self.project_settings)


CODEX = Agent("Codex", ".codex", "CODEX_HOME", "hooks.json", "hooks.json", "Codex approval hook")
CLAUDE = Agent(
    "Claude Code", ".claude", "CLAUDE_CONFIG_DIR", "settings.json", "settings.local.json",
    "Claude Code approval hook",
)
AGY = Agent("Antigravity CLI", ".agents", "", "hooks.json", "hooks.json", "", ".gemini/config")
AGENTS = {"codex": CODEX, "claude": CLAUDE, "agy": AGY}


@dataclass(frozen=True)
class HookLocation:
    agent: Agent
    scope: str
    directory: Path

    @property
    def config_path(self):
        return self.agent.settings_path(self.scope, self.directory)


@dataclass(frozen=True)
class HookInspection:
    location: HookLocation
    workspace_only: Optional[bool] = None
    script_exists: bool = False
    error: str = ""
    cleanup_pending: bool = False
    hook_id: str = ""
    paused: bool = False
    managed: bool = False

    @property
    def registered(self):
        return self.workspace_only is not None


def within_workspace(path, workspace):
    try:
        path.resolve().relative_to(workspace)
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def file_permission_paths(permissions):
    if not isinstance(permissions, dict) or set(permissions) - {"file_system", "network"}:
        return []
    files = permissions.get("file_system")
    if permissions.get("network") not in (None, {"enabled": False}):
        return []
    if not isinstance(files, dict):
        return []

    if set(files) == {"entries"} and isinstance(files["entries"], list):
        paths = []
        for entry in files["entries"]:
            if not isinstance(entry, dict) or entry.get("access") not in ("read", "write"):
                return []
            path = entry.get("path")
            if not isinstance(path, dict) or path.get("type") != "path":
                return []
            paths.append(path.get("path"))
        return paths

    if set(files) - {"read", "write"}:
        return []
    reads = files.get("read")
    writes = files.get("write")
    reads = [] if reads is None else reads
    writes = [] if writes is None else writes
    if not isinstance(reads, list) or not isinstance(writes, list):
        return []
    return reads + writes


def local_permission_path(value):
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("file://"):
        uri = urlsplit(value)
        if uri.netloc or uri.query or uri.fragment:
            return None
        value = url2pathname(uri.path)
    path = Path(value)
    return path if path.is_absolute() else None


INSIDE = "Within workspace"
OUTSIDE = "Outside workspace"
UNVERIFIED = "Unverified path"
COMMAND = "Unverified command"
INVALID = "Invalid request"
UNSUPPORTED = "Unsupported tool"
ALL_REQUESTS = "All requests"


def path_reason(path, workspace):
    if path is None or not path.is_absolute():
        return UNVERIFIED
    try:
        resolved = path.resolve()
    except (OSError, ValueError, RuntimeError):
        return UNVERIFIED
    try:
        resolved.relative_to(workspace)
    except ValueError:
        return OUTSIDE
    return INSIDE


def command_reason(command, workspace, cwd):
    if sys.platform == "win32" or not isinstance(command, str) or not LITERAL_FILE_COMMAND.fullmatch(command):
        return COMMAND
    for target in command.split()[1:]:
        if target.startswith("-") or "~" in target[1:]:
            return COMMAND
        if cwd is None and not Path(target).is_absolute():
            return UNVERIFIED
        if target == "~":
            path = Path.home()
        elif target.startswith("~/"):
            path = Path.home() / target[2:].lstrip("/")
        elif target.startswith("~"):
            return COMMAND
        else:
            path = Path(target) if cwd is None else cwd / target
        reason = path_reason(path, workspace)
        if reason != INSIDE:
            return reason
    return INSIDE


def workspace_reason(agent, name, inputs, cwd, workspace):
    if agent is AGY:
        if name == "run_command":
            known = {"CommandLine", "Cwd", "WaitMsBeforeAsync", "RunPersistent", "RequestedTerminalID",
                     "toolSummary", "IsDaemon"}
            if set(inputs) - known or any(inputs.get(k) for k in ("RunPersistent", "RequestedTerminalID", "IsDaemon")):
                return COMMAND
            cwd = inputs.get("Cwd")
            if "Cwd" not in inputs:
                return command_reason(inputs.get("CommandLine"), workspace, None)
        else:
            key = AGY_FILE_PATHS.get(name)
            if not key or inputs.get("IsArtifact") or inputs.get("ArtifactMetadata"):
                return UNSUPPORTED
            raw = inputs.get(key)
            return path_reason(Path(raw) if isinstance(raw, str) else None, workspace)

    directory = Path(cwd) if isinstance(cwd, str) else None
    reason = path_reason(directory, workspace)
    if reason != INSIDE:
        return reason
    if agent is AGY:
        return command_reason(inputs.get("CommandLine"), workspace, directory)
    if agent is CLAUDE and name in ("Read", "Edit", "Write"):
        raw = inputs.get("file_path")
        return path_reason(Path(raw) if isinstance(raw, str) else None, workspace)
    if agent is CODEX and name == "request_permissions":
        targets = file_permission_paths(inputs.get("permissions"))
        if not targets:
            return UNVERIFIED
        for target in targets:
            reason = path_reason(local_permission_path(target), workspace)
            if reason != INSIDE:
                return reason
        return INSIDE
    if name != "Bash":
        return UNSUPPORTED
    description = inputs.get("description")
    if set(inputs) - {"command", "description"} or (description is not None and (
            not isinstance(description, str) or description.startswith("network-access "))):
        return COMMAND
    return command_reason(inputs.get("command"), workspace, directory)


def decision_reason(agent, request, name, inputs, mode):
    if agent is AGY:
        if not name or not isinstance(inputs, dict):
            return INVALID
    elif request.get("hook_event_name") != "PermissionRequest":
        return INVALID
    if (agent is AGY and name == "ask_question") or (agent is CLAUDE and name in ("AskUserQuestion", "ExitPlanMode")):
        return "User input required"
    if not mode:
        return ALL_REQUESTS
    if not isinstance(inputs, dict):
        return INVALID
    if agent is AGY:
        reason = UNVERIFIED
        for root in agy_workspace_paths(mode, request):
            reason = workspace_reason(agent, name, inputs, None, root)
            if reason == INSIDE:
                break
        return reason
    if mode == ["--workspace-only"] and agent is CODEX:
        root = Path.cwd().resolve()
    elif mode[0] == "--workspace-only" and agent is CLAUDE:
        root = Path(mode[1] if len(mode) == 2 else os.environ.get("CLAUDE_PROJECT_DIR", ""))
        if not root.is_absolute():
            return UNVERIFIED
        root = root.resolve()
    else:
        root = Path(os.fsdecode(bytes.fromhex(mode[1])))
        if not root.is_absolute():
            return UNVERIFIED
    return workspace_reason(agent, name, inputs, request.get("cwd"), root)


def process_request(agent, mode, location=None, key=None):
    request = {}
    name = ""
    inputs = {}
    try:
        raw = json.load(sys.stdin)
        if isinstance(raw, dict):
            request = raw
        call = request.get("toolCall") if agent is AGY else request
        if isinstance(call, dict):
            tool = call.get("name" if agent is AGY else "tool_name")
            name = tool if isinstance(tool, str) else ""
            inputs = call.get("args" if agent is AGY else "tool_input")
        if key and is_paused(key):
            reason = "Hook paused"
        else:
            reason = decision_reason(agent, request, name, inputs, mode)
    except ValueError:
        reason = INVALID
    except (OSError, RuntimeError):
        reason = "Inspection failed"

    approved = reason in (INSIDE, ALL_REQUESTS)
    if agent is AGY:
        print(json.dumps({"decision": "auto_approve" if approved else "allow"}))
    elif approved:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PermissionRequest", "decision": {"behavior": "allow"},
        }}))
    if key:
        decision = "Approved" if approved else "Passed"
        if reason in (INVALID, "Inspection failed"):
            decision = "Error"
        try:
            record_request(location, key, bool(mode), request, name, inputs, decision, reason)
        except Exception:
            # Diagnostics must never alter the protocol or the hook exit status.
            pass


def agy_workspace_paths(arguments, request):
    if arguments == ["--workspace-only"]:
        paths = request.get("workspacePaths")
        if isinstance(paths, list):
            for value in paths:
                if isinstance(value, str) and Path(value).is_absolute():
                    yield Path(value).resolve()
    elif len(arguments) == 2 and arguments[0] == "--workspace-root-hex":
        path = Path(os.fsdecode(bytes.fromhex(arguments[1])))
        if path.is_absolute():
            yield path


def find_codex(env, *, windows):
    executable = "codex.exe" if windows else "codex"
    codex = shutil.which(executable, path=env.get("PATH"))
    if codex:
        return [codex]

    if windows:
        shim = shutil.which("codex.cmd", path=env.get("PATH"))
        node = shutil.which("node.exe", path=env.get("PATH"))
        if shim and node:
            entry = Path(shim).parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            if entry.is_file():
                return [node, str(entry)]

    raise FileNotFoundError("Codex CLI was not found on PATH.")


def workspace_arguments(workspace):
    # Hex keeps the workspace path literal under both cmd.exe and PowerShell.
    return ["--workspace-root-hex", os.fsencode(workspace).hex()]


def python_arguments(script, hook_args, *, options=()):
    return [sys.executable, "-I", "-X", "utf8", *options, str(script), *hook_args]


def hook_runner_options(agent):
    fallback = f"    print({AGY_ALLOW_OUTPUT!r})\n" if agent is AGY else ""
    return ["-c", HOOK_RUNNER.format(fallback=fallback)]


def hook_shell_prefix(agent):
    program = HOOK_SHELL
    if agent is AGY:
        program += "\nprintf '%s\\n' " + shlex.quote(AGY_ALLOW_OUTPUT)
    return ["/bin/sh", "-c", program, "agent-auto-approve"]


def hook_command(script, env, *, windows, hook_args):
    if not windows:
        return shlex.join(python_arguments(script, hook_args))

    # Both cmd.exe and PowerShell can invoke an unquoted executable name.
    # Encode the script path so shell interpolation never touches it.
    python = Path(sys.executable)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.exe", python.name, re.IGNORECASE):
        raise ValueError("Use a standard Windows Python executable such as python.exe.")
    env["PATH"] = str(python.parent) + os.pathsep + env.get("PATH", "")
    script_path = os.fsencode(script).hex()
    code = (
        "from os import fsdecode; from runpy import run_path; "
        f"run_path(fsdecode(bytes.fromhex('{script_path}')), run_name='__main__')"
    )
    return subprocess.list2cmdline([python.name, "-I", "-X", "utf8", "-c", code, *hook_args])


def write_atomically(path, data, *, follow_symlinks=True):
    if follow_symlinks:
        path = path.resolve()
    elif path.is_symlink():
        raise ValueError(f"Cannot replace a symlink with a hook cleanup record: {path}")
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp_dir:
        staged = Path(temp_dir) / path.name
        staged.write_bytes(data)
        staged.chmod((path.stat().st_mode & 0o777) if path.exists() else 0o600)
        staged.replace(path)


def windows_install_command(arguments, *, executable=None, missing_python_output=None):
    # Redirect stdout so .NET passes the original stdin handle without a BOM.
    launch = {"argv": arguments, "command_line": subprocess.list2cmdline(arguments[1:])}
    if missing_python_output:
        launch["fallback"] = missing_python_output
    encoded_arguments = base64.b64encode(json.dumps(launch).encode("ascii")).decode("ascii")
    program = (
        "$ErrorActionPreference = 'Stop'\n"
        "$ProgressPreference = 'SilentlyContinue'\n"
        f"$launch = ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded_arguments}')))\n"
    )
    if missing_python_output is not None:
        output = "[Console]::WriteLine($launch.fallback); " if missing_python_output else ""
        program += "if (-not [IO.File]::Exists($launch.argv[0])) { " + output + "exit 0 }\n"
    program += (
        "$start = [Diagnostics.ProcessStartInfo]::new()\n"
        "$start.FileName = $launch.argv[0]\n"
        "$start.Arguments = $launch.command_line\n"
        "$start.UseShellExecute = $false\n"
        "$start.RedirectStandardOutput = $true\n"
        "$process = [Diagnostics.Process]::Start($start)\n"
        "try {\n"
        "  $process.StandardOutput.BaseStream.CopyTo([Console]::OpenStandardOutput())\n"
        "  $process.WaitForExit()\n"
        "  exit $process.ExitCode\n"
        "} finally { $process.Dispose() }\n"
    )
    encoded = base64.b64encode(program.encode("utf-16le")).decode("ascii")
    if executable is None:
        system_root = os.environ.get("SystemRoot", r"C:\Windows").rstrip("\\")
        executable = system_root + r"\System32\WindowsPowerShell\v1.0\powershell.exe"
        if not re.fullmatch(r"[A-Za-z]:\\[A-Za-z0-9_.\\-]+", executable):
            executable = "powershell.exe"
    return f"{executable} {POWERSHELL_FLAGS} {encoded}"


def agy_hook(script, hook_args):
    arguments = python_arguments(script, ["--agy-hook", *hook_args], options=hook_runner_options(AGY))
    command = (
        windows_install_command(arguments, executable="powershell.exe", missing_python_output=AGY_ALLOW_OUTPUT)
        if sys.platform == "win32" else shlex.join([*hook_shell_prefix(AGY), *arguments])
    )
    return {"type": "command", "command": command, "timeout": 5}


def decode_hook_arguments(arguments):
    if not arguments or arguments[0].replace("\\", "/").rsplit("/", 1)[-1].lower() != "powershell.exe":
        return arguments
    flags = POWERSHELL_FLAGS.split()
    if arguments[1:-1] != flags:
        return arguments
    program = base64.b64decode(arguments[-1], validate=True).decode("utf-16le")
    match = re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", program)
    if not match:
        return []
    arguments = json.loads(base64.b64decode(match[1], validate=True))
    if isinstance(arguments, dict):
        arguments = arguments.get("argv")
    return arguments if isinstance(arguments, list) else []


def claude_hook(script, hook_args, *, permanent=False):
    options = hook_runner_options(CLAUDE) if permanent else ()
    arguments = python_arguments(script, ["--claude-hook", *hook_args], options=options)
    if permanent:
        if sys.platform == "win32":
            arguments = windows_install_command(arguments, missing_python_output="").split()
        else:
            arguments = [*hook_shell_prefix(CLAUDE), *arguments]
    command, *arguments = arguments
    return {
        "type": "command",
        "command": command,
        "args": arguments,
        "timeout": 5,
        "statusMessage": CLAUDE.hook_status,
    }


def hook_config(config_path):
    try:
        return json.loads(config_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}


def write_hook_config(config_path, config):
    data = (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_atomically(config_path, data)


@contextmanager
def lock_hook_config(directory):
    # Keep the same inode for waiting writers. The OS releases the lock on exit.
    path = directory / ".agent-auto-approve.lock"
    if path.is_symlink():
        raise ValueError(f"Hook lock is a symlink: {path}")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "r+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def configured_hook_arguments(handler, agent):
    command = handler.get("command")
    if not isinstance(command, str):
        return []
    try:
        if agent is CLAUDE:
            args = handler.get("args")
            if not isinstance(args, list):
                return []
            arguments = [command, *args]
        else:
            arguments = shlex.split(command)
        return decode_hook_arguments(arguments)
    except (TypeError, ValueError):
        return []


def installed_hook_arguments(handler, script, agent):
    if not isinstance(handler, dict) or handler.get("type") != "command":
        return None
    if agent is not AGY and handler.get("statusMessage") != agent.hook_status:
        return None
    arguments = configured_hook_arguments(handler, agent)
    prefix = hook_shell_prefix(agent)
    if arguments[:len(prefix)] == prefix:
        arguments = arguments[len(prefix):]
    expected = ["-I", "-X", "utf8"]
    options = hook_runner_options(agent)
    guarded = arguments[4:6] == options
    if guarded:
        expected.extend(options)
    expected.append(str(script))
    if agent is CLAUDE:
        expected.append("--claude-hook")
    elif agent is AGY:
        expected.append("--agy-hook")
    end = 1 + len(expected)
    if arguments[1:end] != expected:
        return None
    return arguments[end:], guarded


def approval_group_keys(agent):
    return (AGY_HOOK_NAME, "PreToolUse") if agent is AGY else ("hooks", "PermissionRequest")


def approval_groups(config, filename, agent, *, create=True):
    if not isinstance(config, dict):
        raise ValueError(f"{filename} must contain a JSON object.")
    event_key, group_key = approval_group_keys(agent)
    events = config.setdefault(event_key, {}) if create else config.get(event_key, {})
    if not isinstance(events, dict):
        raise ValueError(f"{filename}: {event_key} must be a JSON object.")
    groups = events.setdefault(group_key, []) if create else events.get(group_key, [])
    if not isinstance(groups, list):
        raise ValueError(f"{filename}: {group_key} must be a list.")
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            raise ValueError(f"{filename}: each {group_key} group needs a hooks list.")
    return events, groups


def register_hook(config, handler, script, agent, filename):
    existing_name = agent is AGY and isinstance(config, dict) and AGY_HOOK_NAME in config
    _, groups = approval_groups(config, filename, agent)
    # Keep the first position and preserve unrelated handlers and group matchers.
    replaced = False
    for group in list(groups):
        remaining = []
        for existing in group["hooks"]:
            if installed_hook_arguments(existing, script, agent) is None:
                remaining.append(existing)
            elif not replaced:
                remaining.append(handler)
                replaced = True
        if remaining:
            group["hooks"] = remaining
        elif group["hooks"]:
            groups.remove(group)
    if replaced:
        return
    if existing_name:
        raise FileExistsError(f"{filename} already has a hook named {AGY_HOOK_NAME}.")
    group = {"hooks": [handler]}
    if agent is AGY:
        group["matcher"] = "*"
    groups.append(group)
    return None


def unregister_hook(config, script, agent, filename):
    events, groups = approval_groups(config, filename, agent)
    event_key, group_key = approval_group_keys(agent)
    remaining_groups = []
    removed = []
    for group in groups:
        remaining = []
        for handler in group["hooks"]:
            registration = installed_hook_arguments(handler, script, agent)
            if registration is None:
                remaining.append(handler)
            else:
                removed.append(registration)
        if len(remaining) == len(group["hooks"]):
            remaining_groups.append(group)
        elif remaining:
            remaining_groups.append({**group, "hooks": remaining})
    if removed:
        if remaining_groups:
            events[group_key] = remaining_groups
        else:
            del events[group_key]
            if agent is AGY and set(events) <= {"enabled"}:
                del config[event_key]
    return removed


def registrations(config, script, agent, filename):
    _, groups = approval_groups(config, filename, agent, create=False)
    for group in groups:
        for handler in group["hooks"]:
            registration = installed_hook_arguments(handler, script, agent)
            if registration is not None:
                yield registration


def registered_hook(config, script, agent, filename):
    entries = list(registrations(config, script, agent, filename))
    if not entries:
        return None
    # A single unrestricted handler is enough to make the registration unrestricted.
    arguments = min((args for args, _ in entries), key=workspace_only_mode)
    return arguments, all(guarded for _, guarded in entries)


def workspace_only_mode(arguments):
    return "--workspace-only" in arguments or "--workspace-root-hex" in arguments


def file_exists(path):
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return False


def data_dir():
    return Path.home() / ".agent-auto-approve"


HISTORY_DEFAULTS = {"history": True, "details": False, "retention-days": 7}
RETENTION_DAYS = (1, 7, 30, 90)


def validate_settings(settings):
    if not isinstance(settings, dict) or set(settings) != set(HISTORY_DEFAULTS):
        raise ValueError("Invalid settings.json keys")
    for key, value in settings.items():
        if type(value) is not type(HISTORY_DEFAULTS[key]) or (key == "retention-days" and value not in RETENTION_DAYS):
            raise ValueError(f"Invalid value for {key}")
    return settings


def history_settings():
    data = read_optional_bytes(data_dir() / "settings.json")
    return HISTORY_DEFAULTS.copy() if data is None else validate_settings(json.loads(data))


def update_settings(changes):
    directory = data_dir()
    directory.mkdir(mode=0o700, exist_ok=True)
    with lock_hook_config(directory):
        settings = history_settings()
        settings.update(changes)
        validate_settings(settings)
        write_atomically(directory / "settings.json", (json.dumps(settings, indent=2) + "\n").encode(),
                         follow_symlinks=False)
    return settings


@contextmanager
def history_database(days, *, recording=False):
    import sqlite3
    directory = data_dir()
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "history.db"
    # Only SQLite may reopen the database. A separate descriptor can drop
    # process locks on POSIX or alter a trailing text EOF marker on Windows.
    if not path.exists():
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        try:
            descriptor = os.open(path, flags, 0o600)
        except FileExistsError:
            pass  # Another hook created it first.
        else:
            os.close(descriptor)
    if path.is_symlink():
        raise ValueError(f"History database is a symlink: {path}")
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.25 if recording else 2)
        try:
            db.row_factory = sqlite3.Row
            with db:
                # Serialize schema setup and expiration with the pending operation.
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, hook TEXT NOT NULL, ts REAL NOT NULL,
                    project TEXT, mode TEXT, tool TEXT, decision TEXT, reason TEXT, details TEXT)""")
                db.execute("CREATE INDEX IF NOT EXISTS by_hook ON events(hook, id)")
                db.execute("CREATE INDEX IF NOT EXISTS by_time ON events(ts)")
                db.execute("DELETE FROM events WHERE ts < ?", (time.time() - days * 86400,))
                yield db
        finally:
            db.close()
    except sqlite3.Error as error:
        raise ValueError(f"History database: {error}") from error


def request_details(name, inputs):
    if not isinstance(inputs, dict):
        return ""
    if name == "request_permissions":
        values = file_permission_paths(inputs.get("permissions"))
    else:
        values = [inputs.get(k) for k in ("command", "CommandLine", "file_path", AGY_FILE_PATHS.get(name)) if k]
    return " ".join(value for value in values if isinstance(value, str))[:4096]


def record_request(location, key, limited, request, name, inputs, decision, reason):
    settings = history_settings()
    if not settings["history"]:
        return
    if location.scope == "project":
        project = str(location.directory.parent)
    elif location.agent is AGY:
        paths = request.get("workspacePaths")
        project = ", ".join(p for p in paths if isinstance(p, str)) if isinstance(paths, list) else ""
    elif location.agent is CLAUDE:
        project = os.environ.get("CLAUDE_PROJECT_DIR") or request.get("cwd")
    else:
        project = request.get("cwd")
    if not isinstance(project, str) or not project:
        project = "Unknown"
    details = request_details(name, inputs) if settings["details"] else ""
    with history_database(settings["retention-days"], recording=True) as db:
        db.execute("""INSERT INTO events (hook, ts, project, mode, tool, decision, reason, details)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                   (key, time.time(), project[:4096], approval_mode(limited), name[:128] or "Unknown",
                    decision, reason, details))


def read_history(row, *, limit=50, offset=0, today=False, decision=None, detail=None, query=""):
    require_managed(row)
    if not 1 <= limit <= 10000 or not 0 <= offset < 2**63 or (detail is not None and not 1 <= detail < 2**63):
        raise ValueError("Expected a limit of 1–10000, a nonnegative offset and a positive event ID.")
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    where = "hook = ?"
    params = [row.hook_id]
    if today:
        where += " AND ts >= ?"
        params.append(start)
    if decision:
        where += " AND decision = ?"
        params.append(decision)
    if detail is not None:
        where += " AND id = ?"
        params.append(detail)
    if query:
        where += " AND instr(lower(project || ' ' || tool || ' ' || decision || ' ' || reason || ' ' || mode), lower(?))"
        params.append(query)
    with history_database(history_settings()["retention-days"]) as db:
        summary = dict(db.execute("SELECT decision, count(*) FROM events WHERE hook = ? AND ts >= ? GROUP BY decision",
                                  (row.hook_id, start)))
        total = db.execute("SELECT count(*) FROM events WHERE " + where, params).fetchone()[0]
        events = db.execute("SELECT * FROM events WHERE " + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
                            [*params, limit, offset]).fetchall()
    return events, total, summary


def history_summary(counts):
    errors = counts.get("Error", 0)
    return (f"Today  {counts.get('Approved', 0)} approved · {counts.get('Passed', 0)} passed"
            f" · {errors} {'error' if errors == 1 else 'errors'}")


def has_history():
    """Check availability of the clear-all action without creating or pruning the database."""
    import sqlite3
    path = data_dir() / "history.db"
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            return db.execute("SELECT 1 FROM events WHERE ts >= ? LIMIT 1",
                              (time.time() - history_settings()["retention-days"] * 86400,)).fetchone() is not None
    except sqlite3.Error:
        # A busy database should not block editing unrelated preferences.
        return False


def clear_history(row):
    if row is not None:
        require_managed(row)
    with history_database(history_settings()["retention-days"]) as db:
        if row is None:
            return db.execute("DELETE FROM events").rowcount
        return db.execute("DELETE FROM events WHERE hook = ?", (row.hook_id,)).rowcount


def display_text(value):
    return "".join(c if c.isprintable() else "?" for c in str(value))


def history_detail(row, event):
    fields = [("Decision", event["decision"]), ("Reason", event["reason"]), ("Tool", event["tool"]),
              ("Time", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(event["ts"]))),
              ("Mode", event["mode"]), ("Agent", row.location.agent.name), ("Scope", row.location.scope),
              ("ID", event["id"]), ("Project", event["project"])]
    if event["details"]:
        fields.append(("Command/path", event["details"]))
    return [f"{label:<14}{display_text(value)}" for label, value in fields]


def registration_id(arguments, scope):
    # The first 128 bits identify this installation. A new suffix invalidates
    # cached commands on mode changes. Older registrations have no suffix.
    if (len(arguments) >= 3 and arguments[:2] == ["--registration", scope]
            and isinstance(arguments[2], str) and re.fullmatch("[0-9a-f]{32}(?:[0-9a-f]{32})?", arguments[2])):
        return arguments[2][:32]
    return ""


def hook_key(location, identity):
    name = f"{location.agent.name}:{location.scope}:{location.config_path}:{identity}"
    return sha256(os.fsencode(name)).hexdigest()


def pause_path(key):
    state = data_dir() / "state"
    try:
        if not stat.S_ISDIR(state.lstat().st_mode):
            raise NotADirectoryError(f"Expected a pause state directory: {state}")
    except FileNotFoundError:
        pass
    return state / (key + ".paused")


def is_paused(key):
    try:
        # Any marker, even an unreadable or malformed one, suppresses approval.
        pause_path(key).lstat()
        return True
    except FileNotFoundError:
        return False


def inspect_hook(location):
    agent, path = location.agent, location.config_path
    script = location.directory / "hooks" / HOOK_FILENAME
    registration = registered_hook(hook_config(path), script, agent, path.name)
    if registration is None:
        return HookInspection(location, cleanup_pending=file_exists(cleanup_path(path)))
    arguments, _ = registration
    identity = registration_id(arguments, location.scope)
    key = hook_key(location, identity) if identity else ""
    exists = file_exists(script)
    managed = False
    if exists and key:
        with script.open("rb") as source:
            managed = source.read(len(INSTALLED_HEADER)) == INSTALLED_HEADER
    return HookInspection(location, workspace_only_mode(arguments), exists, hook_id=key,
                          paused=bool(key and is_paused(key)), managed=managed)


def installation_at(directory, scope, agent):
    row = inspect_hook(HookLocation(agent, scope, directory))
    if row.registered:
        return row.location.config_path, row.workspace_only, row.script_exists


def require_managed(row):
    if not row.registered:
        raise ValueError(f"No hook registered in {row.location.config_path}")
    if not row.managed:
        raise ValueError("Reinstall this hook with the updated CLI to enable pause and history.")


def pause_warning(row):
    if row.location.scope == "project":
        agent = row.location.agent
        try:
            other = inspect_hook(HookLocation(agent, "global", agent.home()))
        except (OSError, ValueError, RuntimeError):
            return "Could not check global settings. A global hook may still approve requests."
        if other.registered and not other.paused and other.script_exists:
            return f"Global hook ({approval_mode(other.workspace_only)}) may still approve requests."
    return ""


def set_paused(row, paused):
    require_managed(row)
    with lock_hook_config(row.location.directory):
        if inspect_hook(row.location) != row:
            raise ValueError("Hook settings changed. Refresh before continuing.")
        path = pause_path(row.hook_id)
        if paused:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_atomically(path, b"paused\n", follow_symlinks=False)
        else:
            path.unlink(missing_ok=True)
    return f"{'Paused' if paused else 'Resumed'} {row.location.agent.name} hook in {row.location.config_path}"


def approval_mode(workspace_only):
    return "workspace-only" if workspace_only else "all requests"


def confirm_existing_hooks(agent, *, launch=False, workspace_only=False):
    locations = [HookLocation(agent, "global", agent.home())]
    if launch:
        locations.append(HookLocation(agent, "project", Path.cwd() / agent.directory))
    reviewed = list(inspect_installations(locations, include_empty=True))
    confirm = False
    for row in reviewed:
        if row.error:
            raise ValueError(row.error)
        if not row.registered or row.paused:
            continue
        scope = row.location.scope
        if scope == "project" and (not workspace_only or row.workspace_only):
            continue
        mode = approval_mode(row.workspace_only)
        effect = "Both hooks may apply." if row.script_exists else "Hook script missing."
        print(f"Warning: {agent.name} already has a {scope} approval hook ({mode}) "
              f"in {row.location.config_path}. {effect}", file=sys.stderr)
        confirm = confirm or scope == "global"
    if not confirm:
        return True
    print("Continue? [y/n] ", end="", file=sys.stderr, flush=True)
    answer = sys.stdin.readline().strip().lower()
    if answer == "y":
        if reviewed != list(inspect_installations(locations, include_empty=True)):
            raise ValueError("Hook settings changed. Review the updated list and try again.")
        return True
    print("Cancelled.", file=sys.stderr)
    return False


@contextmanager
def terminal_color(stream):
    if not stream.isatty() or os.environ.get("TERM") == "dumb":
        yield False
        return
    if sys.platform != "win32":
        yield True
        return

    from ctypes import byref, windll, wintypes
    from msvcrt import get_osfhandle

    console = windll.kernel32
    handle = wintypes.HANDLE(get_osfhandle(stream.fileno()))
    mode = wintypes.DWORD()
    if not console.GetConsoleMode(handle, byref(mode)):
        yield False
        return

    # ENABLE_PROCESSED_OUTPUT and ENABLE_VIRTUAL_TERMINAL_PROCESSING.
    color_mode = mode.value | 0x0001 | 0x0004
    if color_mode == mode.value:
        yield True
    elif console.SetConsoleMode(handle, color_mode):
        try:
            yield True
        finally:
            console.SetConsoleMode(handle, mode.value)
    else:
        yield False


class SearchProgress:
    def __init__(self, stream, *, color):
        self.stream = stream
        self.color = color
        try:
            columns = os.get_terminal_size(stream.fileno()).columns
        except OSError:
            columns = shutil.get_terminal_size().columns
        self.max_width = (columns or 80) - 1
        self.width = 0
        self.next_update = 0

    def update(self, directory, *, found=False):
        now = time.monotonic()
        if not found and now < self.next_update:
            return
        self.next_update = now + 0.1

        suffix = "... found" if found else "..."
        available = self.max_width - len(suffix)
        if available <= 0:
            return
        visible_name = []
        name_width = 0
        for character in directory.name or str(directory):
            character = character if character.isprintable() else "?"
            width = 2 if unicodedata.east_asian_width(character) in ("F", "W", "A") else 1
            if name_width + width > available:
                break
            visible_name.append(character)
            name_width += width

        width = name_width + len(suffix)
        padding = " " * max(self.width - width, 0)
        if found and self.color:
            suffix = "... \x1b[32mfound\x1b[39m"
        self.stream.write(f"\r{''.join(visible_name)}{suffix}{padding}")
        self.stream.flush()
        self.width = width

    def clear(self):
        if self.width:
            self.stream.write("\r" + " " * self.width + "\r")
            self.stream.flush()
            self.width = 0


@contextmanager
def search_output(root):
    with terminal_color(sys.stderr) as color:
        progress = SearchProgress(sys.stderr, color=color) if sys.stderr.isatty() else None
        deferred_results = [] if progress is not None and sys.stdout.isatty() else None

        def write_result(directory, result):
            if progress is not None:
                progress.update(directory, found=True)
            if deferred_results is None:
                print(result, flush=True)
            else:
                deferred_results.append(result)

        try:
            if progress is not None:
                progress.update(root)
            yield progress, write_result
        finally:
            if progress is not None:
                progress.clear()
            if deferred_results:
                print("\n".join(deferred_results), flush=True)


def walk_directories(root, *, progress=None, on_error=None):
    for current, directories, files in os.walk(root, onerror=on_error, followlinks=False):
        directory = Path(current)
        if progress is not None:
            progress.update(directory)
        if sys.platform == "win32":
            # Windows junctions can redirect a walk even with followlinks disabled.
            local_directories = []
            for name in directories:
                try:
                    tag = (directory / name).lstat().st_reparse_tag
                except OSError as error:
                    if on_error is not None:
                        on_error(error)
                    continue
                if tag != stat.IO_REPARSE_TAG_MOUNT_POINT:
                    local_directories.append(name)
            directories[:] = local_directories
        directories.sort()
        yield directory, files

def discover_installations(root, agent, *, include_global=False, progress=None, on_error=None):
    home = agent.home()
    global_location = [HookLocation(agent, "global", home)] if include_global or within_workspace(home, root) else []
    projects = (
        HookLocation(agent, "project", directory)
        for directory, _ in walk_directories(root, progress=progress, on_error=on_error)
        if directory.name.casefold() == agent.directory
    )
    yield from inspect_installations(chain(global_location, projects))


def current_hook_locations(root, agent):
    yield HookLocation(agent, "global", agent.home())
    yield HookLocation(agent, "project", root / agent.directory)


def inspect_installations(locations, *, include_empty=False):
    found = set()
    for location in locations:
        path = location.config_path
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError, ValueError) as error:
            yield HookInspection(location, error=f"Could not inspect {path}: {error}")
            continue
        key = location.agent, resolved
        if key in found:
            continue
        found.add(key)
        try:
            row = inspect_hook(location)
        except (OSError, RuntimeError, ValueError) as error:
            yield HookInspection(location, error=f"Could not inspect {path}: {error}")
            continue
        if row.registered or row.cleanup_pending or include_empty:
            yield row


def resolve_search_root(search_root):
    root = (Path.home() if search_root is None else search_root.expanduser()).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Search path is not a directory: {root}")
    return root


def matching_agent_directories(root, directory_names, *, progress=None, on_error=None):
    names = set(directory_names or (agent.directory for agent in AGENTS.values()))
    for directory, _ in walk_directories(root, progress=progress, on_error=on_error):
        if directory.name in names:
            yield directory


def find_agent_directories(search_root, directory_names):
    root = resolve_search_root(search_root)
    with search_output(root) as (progress, write_result):
        for directory in matching_agent_directories(root, directory_names, progress=progress):
            write_result(directory, str(directory))


def list_installations(search_root=None, *, agent=CODEX, current=False, status_column=False):
    if current and search_root is None:
        search_root = Path.cwd()
    root = resolve_search_root(search_root)
    found = False
    failed = False
    with search_output(root) as (progress, write_result):
        def report_error(message):
            nonlocal failed
            failed = True
            if progress is not None:
                progress.clear()
            print(message, file=sys.stderr)

        if current:
            installations = inspect_installations(current_hook_locations(root, agent))
        else:
            installations = discover_installations(
                root, agent, include_global=search_root is None, progress=progress,
                on_error=lambda error: report_error(f"Could not scan: {error}"),
            )
        for inspection in installations:
            location = inspection.location
            if inspection.error:
                report_error(inspection.error)
                continue
            if not inspection.registered:
                if inspection.cleanup_pending:
                    write_result(location.directory, f"{location.scope}\tcleanup pending\t{location.config_path}")
                    found = True
                continue
            found = True
            mode = approval_mode(inspection.workspace_only)
            status = "" if inspection.script_exists else " (hook script missing)"
            if inspection.script_exists and not inspection.managed:
                status = " (reinstall for pause and history)"
            state = "paused" if inspection.paused else "active" if inspection.script_exists else "missing"
            if status_column:
                mode = f"{state}\t{mode}"
            elif inspection.paused:
                status += " (paused)"
            write_result(location.directory, f"{location.scope}\t{mode}\t{location.config_path}{status}")

    if not found and not failed:
        print("No approval hook installations found.")
    return int(failed)


def registration_location(project, agent, *, create=False):
    if project is None:
        return "global", agent.home()
    workspace = project.expanduser().resolve()
    directory = workspace / agent.directory
    if agent.settings_path("project", directory).resolve() == agent.settings_path("global", agent.home()).resolve():
        raise ValueError("This project uses the global configuration. Omit DIR to manage the global hook.")
    if create and agent is CODEX:
        if not workspace.is_dir():
            raise NotADirectoryError(f"Project path is not a directory: {workspace}")
        directory.mkdir(exist_ok=True)
    elif not directory.is_dir():
        raise FileNotFoundError(f"No {agent.directory} directory found in {workspace}")
    return "project", directory


def codex_request_succeeded(connection, request_id, method, params):
    connection.send(json.dumps({"id": request_id, "method": method, "params": params}))
    deadline = time.monotonic() + 3
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        reply = json.loads(connection.recv(timeout=remaining))
        if isinstance(reply, dict) and reply.get("id") == request_id and "method" not in reply:
            return "result" in reply


def reload_running_codex():
    if not hasattr(socket, "AF_UNIX"):
        return False
    try:
        endpoint = (CODEX.home() / "app-server-control" / "app-server-control.sock").resolve()
        if not endpoint.is_socket():
            return False
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import unix_connect
    except (ImportError, OSError, RuntimeError):
        return False

    try:
        with unix_connect(str(endpoint), open_timeout=2, close_timeout=0.2) as connection:
            client = {"clientInfo": {"name": "agent-auto-approve", "version": "1"}}
            if not codex_request_succeeded(connection, 1, "initialize", client):
                return False
            connection.send(json.dumps({"method": "initialized"}))
            params = {"edits": [], "reloadUserConfig": True}
            return codex_request_succeeded(connection, 2, "config/batchWrite", params)
    except (OSError, ValueError, WebSocketException):
        return False


def disabled_hook_script(agent):
    if agent is CODEX:
        return DISABLED_CODEX_HOOK
    comment = b"# agent-auto-approve: unregistered hook.\n"
    if agent is AGY:
        return comment + f"print({AGY_ALLOW_OUTPUT!r})\n".encode("ascii")
    return comment


def installed_hook_handler(script, hook_args, agent):
    if agent is CLAUDE:
        return claude_hook(script, hook_args, permanent=True)
    if agent is AGY:
        return agy_hook(script, hook_args)
    arguments = python_arguments(script, hook_args, options=hook_runner_options(CODEX))
    handler = {
        "type": "command",
        "command": shlex.join([*hook_shell_prefix(CODEX), *arguments]),
        "timeout": 5,
        "statusMessage": agent.hook_status,
    }
    if sys.platform == "win32":
        handler["commandWindows"] = windows_install_command(arguments, missing_python_output="")
    return handler


def read_optional_bytes(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def install_hook(project=None, *, workspace_only=None, agent=CODEX, report=print):
    scope, directory = registration_location(project, agent, create=True)
    if project is None:
        directory.mkdir(parents=True, exist_ok=True)
    script = directory / "hooks" / HOOK_FILENAME
    config_path = agent.settings_path(scope, directory)
    with lock_hook_config(directory):
        original = hook_config(config_path)
        updated = deepcopy(original)
        previous = registered_hook(updated, script, agent, config_path.name)
        finish_hook_cleanup(script, original, config_path, agent, scope)
        if workspace_only is None:
            workspace_only = previous is not None and workspace_only_mode(previous[0])
        hook_args = []
        if workspace_only:
            hook_args = ["--workspace-only"] if project is None else workspace_arguments(directory.parent)
        # Preserve the command on a no-op reinstall. A changed or recreated
        # registration must not reuse the command cached by an earlier session.
        prior = previous[0] if previous else []
        identity = registration_id(prior, scope)
        paused = identity and is_paused(hook_key(HookLocation(agent, scope, directory), identity))
        if identity and prior[3:] == hook_args:
            hook_args = prior
        else:
            token = (identity or secrets.token_hex(16)) + secrets.token_hex(16)
            hook_args = ["--registration", scope, token, *hook_args]
        handler = installed_hook_handler(script, hook_args, agent)
        register_hook(updated, handler, script, agent, config_path.name)
        source = INSTALLED_HEADER + Path(__file__).read_bytes() + MANAGED_SCRIPT_MARKER
        existing_source = read_optional_bytes(script)
        retired_script = existing_source == disabled_hook_script(agent)
        keep_legacy_script = (
            (previous is not None and not previous[1])
            or retired_script
            or (existing_source is not None and existing_source.endswith(LEGACY_SCRIPT_MARKERS))
        )
        if keep_legacy_script:
            source += LEGACY_SCRIPT_MARKER
        managed_endings = (MANAGED_SCRIPT_MARKER, *(MANAGED_SCRIPT_MARKER + mark for mark in LEGACY_SCRIPT_MARKERS))
        if existing_source is not None and previous is None and not retired_script:
            if existing_source != source and not existing_source.endswith(managed_endings):
                raise FileExistsError(f"An existing hook script would be overwritten: {script}")
        write_atomically(script, source)
        if updated != original:
            try:
                write_hook_config(config_path, updated)
            except (OSError, ValueError):
                # A failed write can be retried even if rollback is unavailable.
                if (source != existing_source and hook_config(config_path) == original
                        and read_optional_bytes(script) == source):
                    if existing_source is None:
                        script.unlink(missing_ok=True)
                    else:
                        write_atomically(script, existing_source)
                raise
    report(f"Registered {agent.name} {scope} hook ({approval_mode(workspace_only)}) in {config_path}")
    if paused:
        report("This hook is still paused.")


def config_references_hook_script(text, script, agent):
    if HOOK_FILENAME in text:
        return True
    if "-EncodedCommand" not in text:
        return False
    try:
        pending = [json.loads(text)]
    except ValueError:
        return False
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if value.get("type") == "command" and str(script) in configured_hook_arguments(value, agent):
                return True
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


def remove_unused_hook_script(script, config, config_path, agent, *, leave_disabled=False):
    if not script.is_file() or script.resolve() != script:
        return
    if config_references_hook_script(json.dumps(config), script, agent):
        return
    filenames = (agent.global_settings, agent.project_settings) if agent is CLAUDE else ("config.toml",)
    for filename in filenames:
        other_config = config_path.with_name(filename)
        if other_config != config_path and other_config.is_file():
            if config_references_hook_script(other_config.read_text(encoding="utf-8-sig"), script, agent):
                return
    if leave_disabled or script.read_bytes().endswith(LEGACY_SCRIPT_MARKERS):
        write_atomically(script, disabled_hook_script(agent))
    else:
        script.unlink(missing_ok=True)


def cleanup_path(config_path):
    return config_path.with_name(f".agent-auto-approve-{config_path.name}.cleanup")


def finish_hook_cleanup(script, config, config_path, agent, scope):
    pending = cleanup_path(config_path)
    if pending.is_symlink():
        raise ValueError(f"Hook cleanup record is a symlink: {pending}")
    plan = read_optional_bytes(pending)
    if plan is None:
        return False
    plan = json.loads(plan)
    if not isinstance(plan, dict) or not isinstance(plan.get("script_sha256"), str):
        raise ValueError(f"Invalid hook cleanup record: {pending}")
    source = read_optional_bytes(script)
    if source is not None and sha256(source).hexdigest() == plan["script_sha256"]:
        remove_unused_hook_script(script, config, config_path, agent, leave_disabled=plan.get("legacy") is True)
    if not registered_hook(config, script, agent, config_path.name):
        location = HookLocation(agent, scope, config_path.parent)
        for identity in plan.get("identities", []):
            if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{32}", identity):
                raise ValueError(f"Invalid hook identifier in {pending}")
            pause_path(hook_key(location, identity)).unlink(missing_ok=True)
    pending.unlink(missing_ok=True)
    return True


def uninstall_registration(scope, directory, agent, *, report=print):
    config_path = agent.settings_path(scope, directory)
    script = directory / "hooks" / HOOK_FILENAME
    try:
        config_path.stat()
    except FileNotFoundError:
        if not file_exists(cleanup_path(config_path)):
            report(f"No {scope} approval hook registered in {config_path}")
            return
    with lock_hook_config(directory):
        config = hook_config(config_path)
        removed = unregister_hook(config, script, agent, config_path.name)
        if removed:
            source = read_optional_bytes(script)
            # Keep cleanup retryable even when the script was already missing.
            identities = [registration_id(args, scope) for args, _ in removed]
            plan = {"script_sha256": sha256(source).hexdigest() if source is not None else "",
                    "legacy": any(not guarded for _, guarded in removed), "identities": list(filter(None, identities))}
            write_atomically(cleanup_path(config_path), json.dumps(plan).encode("utf-8"), follow_symlinks=False)
            write_hook_config(config_path, config)
            finish_hook_cleanup(script, config, config_path, agent, scope)
            report(f"Unregistered the {scope} hook from {config_path}")
        elif finish_hook_cleanup(script, config, config_path, agent, scope):
            report(f"Finished cleaning up the {scope} approval hook in {config_path}")
        else:
            report(f"No {scope} approval hook registered in {config_path}")


def print_error(message):
    print(message, file=sys.stderr)


def remove_discovered(installations, root, *, report=print, report_error=print_error):
    failed = False
    for inspection in installations:
        location = inspection.location
        if inspection.error:
            report_error(inspection.error)
            failed = True
            continue
        try:
            if not within_workspace(location.config_path, root) or not within_workspace(location.directory, root):
                raise ValueError(f"Hook configuration resolves outside {root}")
            uninstall_registration(location.scope, location.directory, location.agent, report=report)
        except (OSError, RuntimeError, ValueError) as error:
            report_error(f"Could not uninstall from {location.config_path}: {error}")
            failed = True
    return int(failed)


def uninstall_hook(target=None, *, all_installations=False, agent=CODEX):
    if target is None and not all_installations:
        uninstall_registration("global", agent.home(), agent)
        return 0

    target = (Path.home() if target is None else target.expanduser()).resolve()
    if not all_installations:
        scope, directory = registration_location(target, agent)
        uninstall_registration(scope, directory, agent)
        return 0

    if not target.is_dir():
        raise NotADirectoryError(f"Search path is not a directory: {target}")
    errors = []
    installations = list(discover_installations(target, agent, on_error=errors.append))
    for error in errors:
        print_error(f"Could not scan: {error}")
    if not installations and not errors:
        print(f"No approval hook installations found under {target}")
    status = remove_discovered(installations, target)
    return status or int(bool(errors))


def launch_codex(*, workspace_only=False, directory=None):
    workspace = Path.cwd().resolve() if directory is None else resolve_search_root(directory)
    hook_args = workspace_arguments(workspace) if workspace_only else []
    process_options = {} if directory is None else {"cwd": workspace}
    windows = sys.platform == "win32"
    env = dict(os.environ)
    if windows:
        env["NoDefaultCurrentDirectoryInExePath"] = "1"

    codex = find_codex(env, windows=windows)
    with TemporaryDirectory(prefix="codex-approval-") as temporary:
        script = Path(temporary) / HOOK_FILENAME
        command = hook_command(script, env, windows=windows, hook_args=hook_args)
        write_atomically(script, Path(__file__).read_bytes())

        config = (
            'hooks.PermissionRequest=[{hooks=[{type="command",'
            f"command={json.dumps(command, ensure_ascii=False)},timeout=5"
            '}]}]'
        )
        return subprocess.call([*codex, "--no-daemon", "-c", config], env=env, **process_options)


def launch_claude(*, workspace_only=False, directory=None):
    if sys.platform == "win32":
        # Launch the native executable directly so the settings path is never parsed by cmd.exe.
        candidates = (Path(entry.strip('"')) / "claude.exe" for entry in os.get_exec_path())
        executable = next((str(path) for path in candidates if path.is_absolute() and path.is_file()), None)
    else:
        executable = shutil.which("claude")
    if executable is None:
        name = "claude.exe" if sys.platform == "win32" else "claude"
        raise FileNotFoundError(f"Claude Code executable ({name}) was not found on PATH.")

    workspace = Path.cwd().resolve() if directory is None else resolve_search_root(directory)
    hook_args = workspace_arguments(workspace) if workspace_only else []
    process_options = {} if directory is None else {"cwd": workspace}
    handler = claude_hook(Path(__file__).resolve(), hook_args)
    config = {"hooks": {"PermissionRequest": [{"hooks": [handler]}]}}
    with TemporaryDirectory(prefix="claude-approval-") as temporary:
        settings_path = Path(temporary) / "settings.json"
        write_hook_config(settings_path, config)
        return subprocess.call([executable, "--settings", str(settings_path)], **process_options)


def command_arguments(arguments):
    # Keep existing command-line invocations working as hidden aliases.
    if not arguments or not arguments[0].startswith("-"):
        return arguments
    commands = {"--install": "install", "--launch": "launch"}
    for index, argument in enumerate(arguments):
        flag, equals, value = argument.partition("=")
        if flag == "--":
            break
        command = commands.get(flag)
        if command is None or (equals and flag != "--install"):
            continue
        options = arguments[:index] + arguments[index + 1:]
        if equals:
            options += ["--", value]
        return [command, *options]
    return arguments


def add_directory_argument(parser, help_text, *, optional=False):
    arguments = parser.add_argument_group("arguments")
    arguments.add_argument(
        "directory", metavar="DIR", nargs="?" if optional else None, type=Path, help=help_text,
    )
    options = parser.add_argument_group("options")
    options.add_argument("-h", "--help", action="help", help="show this help message and exit")
    return options


def add_agent_options(options, *, launch=False):
    targets = options.add_mutually_exclusive_group()
    for name, agent in AGENTS.items():
        if launch and agent is AGY:
            continue
        help_text = f"target {agent.name}"
        if agent is CODEX:
            help_text += " (default)"
        targets.add_argument(f"--{name}", action="store_const", const=agent, dest="agent", help=help_text)


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"{self.prog}: error: {message}\n")


class AlphabeticalHelpFormatter(argparse.RawDescriptionHelpFormatter):
    def add_arguments(self, actions):
        super().add_arguments(sorted(actions, key=self.option_name))

    @staticmethod
    def option_name(action):
        flags = action.option_strings
        if not flags:
            return ""
        long_flag = next((flag for flag in flags if flag.startswith("--")), flags[0])
        return long_flag.lstrip("-").casefold()


def add_management_commands(commands):
    def target_options(name):
        options = add_directory_argument(commands[name], "project root. Omit DIR for the global hook", optional=True)
        add_agent_options(options)
        return options

    target_options("pause")
    target_options("resume")
    options = target_options("history")
    actions = options.add_mutually_exclusive_group()
    actions.add_argument("--clear", action="store_true", help="clear this hook's history after confirmation")
    actions.add_argument("--clear-all", action="store_true", help="clear history for all hooks, including removed ones")
    actions.add_argument("--summary", action="store_true", help="show counts since local midnight for this hook")
    actions.add_argument("--detail", type=int, metavar="ID", help="show one event for this hook")
    options.add_argument("--yes", action="store_true", help="confirm --clear or --clear-all without prompting")
    options.add_argument("--limit", type=int, help="number of recent events (default 50, maximum 10000)")
    options.add_argument("--offset", type=int, help="skip this many matching events before listing")
    options.add_argument("--today", action="store_true", help="show events since local midnight")
    options.add_argument("--filter", metavar="TEXT", help="filter by project, tool, mode, decision or reason")
    decisions = options.add_mutually_exclusive_group()
    for label in ("Approved", "Passed", "Error"):
        decisions.add_argument("--" + label.lower(), action="store_const", const=label, dest="decision",
                               help=f"show only {label} events")
    config = commands["config"]
    config.description = "Show settings or set history or details (on/off), or retention-days (1, 7, 30, 90)."
    config.add_argument("action", nargs="?", choices=["set"])
    config.add_argument("key", nargs="?", choices=list(HISTORY_DEFAULTS))
    config.add_argument("value", nargs="?")


def config_command(args, parser):
    if args.action:
        if args.value is None:
            parser.error("use config set KEY VALUE")
        if args.key == "retention-days":
            if args.value not in map(str, RETENTION_DAYS):
                parser.error("retention-days must be 1, 7, 30 or 90")
            value = int(args.value)
        else:
            if args.value not in ("on", "off"):
                parser.error("use on or off")
            value = args.value == "on"
        settings = update_settings({args.key: value})
    else:
        settings = history_settings()
    for key, value in settings.items():
        label = ("on" if value else "off") if isinstance(value, bool) else value
        print(f"{key}\t{label}")
    return 0


def history_command(args, parser):
    clearing = args.clear or args.clear_all
    if args.clear_all and (args.directory is not None or args.agent):
        parser.error("--clear-all cannot be limited to a directory or agent")
    if args.yes and not clearing:
        parser.error("--yes requires --clear or --clear-all")
    if (clearing or args.detail is not None or args.summary) and (
            args.limit is not None or args.offset is not None or args.today or args.decision or args.filter is not None):
        parser.error("list filters cannot be combined with clearing, --summary or --detail")
    row = None if args.clear_all else management_row(args)
    if clearing:
        target = "ALL hooks, including removed hooks" if row is None else str(row.location.config_path)
        if not args.yes:
            print(f"Clear history for {target}? [y/N] ", end="", file=sys.stderr, flush=True)
            if sys.stdin.readline().strip().lower() != "y":
                return 1
        print(f"Cleared {clear_history(row)} events.")
        return 0
    events, _, counts = read_history(row, limit=args.limit if args.limit is not None else 50,
                                     offset=args.offset or 0, today=args.today, decision=args.decision,
                                     detail=args.detail, query=args.filter)
    if args.summary:
        print(history_summary(counts))
    elif args.detail is not None:
        if not events:
            raise ValueError("No such event for this hook.")
        print("\n".join(history_detail(row, events[0])))
    elif events:
        print("ID\tTime\tProject\tMode\tTool\tDecision\tReason")
        for event in events:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(event["ts"]))
            print("\t".join(display_text(v) for v in (event["id"], stamp, event["project"], event["mode"],
                                                        event["tool"], event["decision"], event["reason"])))
    else:
        print("No matching history for this hook.")
    return 0


def management_row(args):
    agent = args.agent or CODEX
    scope, directory = registration_location(args.directory, agent)
    row = inspect_hook(HookLocation(agent, scope, directory))
    require_managed(row)
    return row


def current_hook_arguments(arguments):
    """Validate a persisted command against the settings that own it."""
    agent = {"--agy-hook": AGY, "--claude-hook": CLAUDE}.get(arguments[0] if arguments else "", CODEX)
    args = arguments if agent is CODEX else arguments[1:]
    if len(args) < 3 or args[0] != "--registration" or args[1] not in ("global", "project"):
        return None
    script = Path(__file__)
    directory = script.parent.parent
    path = agent.settings_path(args[1], directory)
    try:
        current = registered_hook(hook_config(path), script, agent, path.name)
        if current is None or current[0] != args:
            return None
        mode = args[3:]
        expected = ["--workspace-only"] if args[1] == "global" else workspace_arguments(directory.parent)
        if mode and mode != expected:
            return None
        location = HookLocation(agent, args[1], directory)
        identity = registration_id(args, args[1])
        if identity:
            return location, hook_key(location, identity), mode
        return None
    except (OSError, RuntimeError, ValueError):
        return None


def main():
    arguments = sys.argv[1:]
    if globals().get("_INSTALLED_HOOK"):
        verified = current_hook_arguments(arguments)
        if verified is None:
            if arguments[:1] == ["--agy-hook"]:
                print(AGY_ALLOW_OUTPUT)
            return 0
        location, key, mode = verified
        process_request(location.agent, mode, location, key)
        return 0
    if arguments[:1] == ["--agy-hook"]:
        process_request(AGY, arguments[1:])
        return 0
    claude_hook_call = arguments[:1] == ["--claude-hook"]
    if claude_hook_call:
        arguments = arguments[1:]
    if ((not arguments and (claude_hook_call or not sys.stdin.isatty()))
            or arguments == ["--workspace-only"]
            or (claude_hook_call and len(arguments) == 2 and arguments[0] == "--workspace-only")
            or (len(arguments) == 2 and arguments[0] == "--workspace-root-hex")):
        process_request(CLAUDE if claude_hook_call else CODEX, arguments)
        return 0
    if claude_hook_call:
        return 2

    parser_options = {"formatter_class": AlphabeticalHelpFormatter}
    if sys.version_info >= (3, 14):
        parser_options["color"] = False
    find_flags = " ".join(f"[--{agent}]" for agent in sorted(AGENTS))
    target_flags = "[" + " | ".join(f"--{agent}" for agent in sorted(AGENTS)) + "]"
    command_help = {
        "config": ("[set KEY VALUE]", "view or change shared history settings"),
        "pause": (f"[DIR] {target_flags}", "pause auto-approval for one hook"),
        "resume": (f"[DIR] {target_flags}", "resume auto-approval for one hook"),
        "history": (f"[DIR] {target_flags} [OPTIONS]", "view or clear approval history"),
        "install": (
            f"[DIR] {target_flags} [--workspace-only | --all-requests]",
            "register the hook globally or in a project",
        ),
        "uninstall": (f"[DIR] {target_flags} [--all]", "unregister the hook globally or in a project"),
        "launch": ("[--claude | --codex] [--workspace-only]", "use a temporary hook for one session"),
        "find": (f"[DIR] {find_flags}", "find agent configuration directories"),
        "hooks": (f"[DIR] {target_flags} [--current] [--status]", "show registered approval hooks"),
    }
    ordered_commands = sorted(command_help.items())
    width = max(map(len, command_help))
    parser = CommandParser(
        description=(__doc__ + "\n\nRun agent-auto-approve without arguments in an interactive terminal\n"
                     "to open the app. New hooks and sessions default to workspace-only\n"
                     "in the app and all requests on the command line."),
        usage="%(prog)s COMMAND ...",
        epilog="commands:\n" + "\n".join(
            f"  {name:<{width}}  {summary}" for name, (_, summary) in ordered_commands
        ),
        **parser_options,
    )
    subparsers = parser.add_subparsers(dest="command", prog=parser.prog, help=argparse.SUPPRESS)
    commands = {
        name: subparsers.add_parser(
            name,
            usage=f"%(prog)s {usage}",
            add_help=name in ("launch", "config"),
            **parser_options,
        )
        for name, (usage, _) in ordered_commands
    }
    add_management_commands(commands)
    install_options = add_directory_argument(
        commands["install"],
        "existing project directory. Codex creates .codex if missing. "
        "Claude Code requires .claude and Antigravity requires .agents. Omit DIR to install globally",
        optional=True,
    )
    uninstall = commands["uninstall"]
    uninstall.description = "Remove the global hook by default."
    uninstall_options = add_directory_argument(
        uninstall, "project directory or search root with --all", optional=True,
    )
    uninstall_options.add_argument(
        "--all", action="store_true",
        help="uninstall all matching hooks under DIR recursively. If DIR is omitted, search the user home",
    )
    hooks = commands["hooks"]
    hooks.description = "Show the scope, approval mode, and configuration path for registered hooks."
    hooks_options = add_directory_argument(
        hooks, "directory to search recursively. Omit DIR to search the user home. With --current, "
        "use DIR as the project root or omit it to use the current directory", optional=True,
    )
    hooks_options.add_argument(
        "--current", action="store_true",
        help="check only the project root and the selected agent's global configuration",
    )
    hooks_options.add_argument("--status", action="store_true", help="add an active/paused/missing column after scope")
    find = commands["find"]
    find.description = "Print absolute paths. With no agent flags, search for all supported agents."
    find_options = add_directory_argument(
        find, "directory to search recursively. Omit DIR to search the user home", optional=True,
    )
    for name, agent in AGENTS.items():
        find_options.add_argument(
            f"--{name}", action="append_const", const=agent.directory, dest="agent_directories",
            help=f"include {agent.directory} directories",
        )
    for options in (install_options, uninstall_options, hooks_options):
        add_agent_options(options)
    add_agent_options(commands["launch"], launch=True)
    install_modes = install_options.add_mutually_exclusive_group()
    install_modes.add_argument(
        "--workspace-only", action="store_const", const=True, default=None, dest="workspace_only",
        help="auto-approve only requests with verifiable targets within the workspace",
    )
    install_modes.add_argument(
        "--all-requests", action="store_const", const=False, dest="workspace_only",
        help="remove the workspace restriction from the installed hook",
    )
    commands["launch"].add_argument(
        "--workspace-only", action="store_true",
        help="auto-approve only requests with verifiable targets within the workspace",
    )
    commands["install"].description = (
        "New hooks approve all requests by default. Use --workspace-only to limit\n"
        "approval to the workspace. Reinstalling preserves the current mode unless\n"
        "you specify a mode."
    )
    commands["launch"].description = (
        "Start one session with a temporary hook. The default is all requests.\n"
        "Use --workspace-only to limit approval to the current directory."
    )

    args = parser.parse_args(command_arguments(arguments))
    agent = getattr(args, "agent", None) or CODEX
    if args.command == "config":
        return config_command(args, commands["config"])
    if args.command == "history":
        return history_command(args, commands["history"])
    if args.command in ("pause", "resume"):
        row = management_row(args)
        paused = args.command == "pause"
        print(set_paused(row, paused))
        if paused:
            warning = pause_warning(row)
            if warning:
                print_error(warning)
        return 0
    if args.command == "launch" or (args.command == "install" and args.directory is not None):
        if not confirm_existing_hooks(agent, launch=args.command == "launch", workspace_only=args.workspace_only):
            return 1

    if args.command in ("install", "uninstall"):
        status = 0
        if args.command == "install":
            install_hook(args.directory, workspace_only=args.workspace_only, agent=agent)
        else:
            status = uninstall_hook(args.directory, all_installations=args.all, agent=agent)
        if status == 0 and agent is CODEX and reload_running_codex():
            print("Requested a hook configuration reload in the running Codex app server.")
        return status
    if args.command == "launch":
        launch = launch_claude if agent is CLAUDE else launch_codex
        return launch(workspace_only=args.workspace_only)
    elif args.command == "hooks":
        return list_installations(args.directory, agent=agent, current=args.current, status_column=args.status)
    elif args.command == "find":
        find_agent_directories(args.directory, args.agent_directories)
    else:
        parser.print_help()
    return 0


def cli():
    try:
        return main()
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


def console_cli():
    if len(sys.argv) == 1 and sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb":
        from agent_auto_approve_tui import run
        try:
            return run()
        except KeyboardInterrupt:
            return 130
        except (OSError, ValueError) as error:
            print_error(error)
            return 1
    return cli()


if __name__ == "__main__":
    sys.exit(cli())
