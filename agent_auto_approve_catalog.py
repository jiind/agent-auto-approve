"""Local inventory and display preferences for the terminal application."""

from dataclasses import dataclass, field
import json
from pathlib import Path

import codex_approval_hook as hooks


def global_locations():
    return [hooks.HookLocation(agent, "global", agent.home()) for agent in hooks.AGENTS.values()]


def project_location(project, agent):
    location = hooks.HookLocation(agent, "project", project / agent.directory)
    if location.config_path.resolve() == agent.settings_path("global", agent.home()).resolve():
        return hooks.HookLocation(agent, "global", agent.home())
    return location


def scan(roots, progress):
    """Inspect all agents in one pass, even when scan directories overlap."""
    directories = {agent.directory: agent for agent in hooks.AGENTS.values()}
    locations = global_locations()
    projects = {}
    errors = []
    visited_roots = []
    for root in sorted(roots, key=lambda path: len(path.parts)):
        if any(root == parent or parent in root.parents for parent in visited_roots):
            continue
        visited_roots.append(root)
        for directory, _ in hooks.walk_directories(root, progress=progress, on_error=errors.append):
            agent = directories.get(directory.name.casefold())
            if agent is None or directory == root:
                continue
            if directory != agent.home():
                projects.setdefault(directory.parent, []).append(agent.directory)
            locations.append(hooks.HookLocation(agent, "project", directory))

    def candidates():
        for location in locations:
            progress.check_cancelled()
            yield location

    rows = list(hooks.inspect_installations(candidates()))
    return rows, dict(sorted(projects.items())), errors


def location_key(location):
    return [location.agent.directory, location.scope, str(location.directory)]


def absolute_path(value):
    if not isinstance(value, str) or "\0" in value or not Path(value).is_absolute() or ".." in Path(value).parts:
        raise ValueError("Expected an absolute directory")
    return Path(value)


@dataclass
class Catalog:
    roots: list = field(default_factory=lambda: [Path.home().resolve()])
    recent: list = field(default_factory=list)
    auto_scan: bool = True
    remember: bool = True
    query: str = ""
    selected: list = field(default_factory=list)
    projects: dict = field(default_factory=dict)
    rows: list = field(default_factory=list)

    @staticmethod
    def path():
        return Path.home() / ".agent-auto-approve" / "tui.json"

    def covers(self, project):
        return any(root == project or root in project.parents for root in self.roots)

    def visit(self, project):
        self.recent = [project] + [path for path in self.recent if path != project][:9]

    @classmethod
    def load(cls):
        try:
            data = json.loads(cls.path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("Unknown TUI settings format")
        catalog = cls(roots=[absolute_path(value) for value in data["roots"]],
                      recent=[absolute_path(value) for value in data["recent"]][:10],
                      auto_scan=data["auto_scan"] is True, remember=data["remember"] is True)
        if catalog.remember and isinstance(data.get("filter"), str):
            catalog.query = data["filter"]
            catalog.selected = data.get("selected", [])
        agents = {agent.directory: agent for agent in hooks.AGENTS.values()}
        projects = data.get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError("Invalid project list")
        for value, names in projects.items():
            project = absolute_path(value)
            if catalog.covers(project):
                catalog.projects[project] = [name for name in names if name in agents]
        for key, scope, raw, mode, exists, pending, *state in data.get("hooks", []):
            identity, paused, managed = state or ("", False, False)
            agent = agents[key]
            directory = absolute_path(raw)
            if scope == "global":
                if directory != agent.home():
                    continue
            elif scope != "project" or directory.name.casefold() != key or not catalog.covers(directory.parent):
                continue
            if type(mode) is not bool and mode is not None:
                raise ValueError("Invalid cached approval mode")
            location = hooks.HookLocation(agent, scope, directory)
            error = "Previous read failed. Refresh to retry." if mode is None and not pending else ""
            catalog.rows.append(hooks.HookInspection(location, mode, exists is True, error,
                                                     cleanup_pending=mode is None and pending is True,
                                                     hook_id=identity, paused=paused is True, managed=managed is True))
        return catalog

    def save(self):
        data = {
            "version": 1,
            "roots": [str(path) for path in self.roots],
            "auto_scan": self.auto_scan,
            "remember": self.remember,
            "recent": [str(path) for path in self.recent],
            "filter": self.query if self.remember else "",
            "selected": self.selected if self.remember else [],
            "projects": {str(path): names for path, names in self.projects.items()},
            "hooks": [location_key(row.location) + [row.workspace_only, row.script_exists, row.cleanup_pending,
                                              row.hook_id, row.paused, row.managed]
                      for row in self.rows if row.error or row.registered or row.cleanup_pending],
        }
        hooks.write_atomically(self.path(), json.dumps(data, indent=2).encode("utf-8"), follow_symlinks=False)
