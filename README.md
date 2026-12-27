# Agent Auto Approve

**English** · [한국어](https://github.com/jiind/agent-auto-approve/blob/main/README.ko.md)

**Tired of approving the same tool requests over and over?**

`agent-auto-approve` keeps Codex CLI, Claude Code, and Antigravity CLI working by automatically approving tool requests within the scope you choose.

- **Workspace only** — Limit auto-approval to requests with verified paths inside your workspace.
- **Project or global** — Enable auto-approval for one project or across your user account.
- **Single session** — Run Codex or Claude Code with a temporary hook that lasts for one session.
- **Pause and resume** — Pause a hook from the terminal app or CLI and resume it with the same settings.
- **Approval history** — See which requests each hook approved and which it passed back to the agent.

![Active and paused hooks for Codex, Claude Code, and Antigravity CLI in the terminal, with the design-system project selected.](https://raw.githubusercontent.com/jiind/agent-auto-approve/main/docs/images/hooks.png)

## Installation

The CLI requires Python 3.8 or later. Both installation methods use `uv`. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

### From PyPI

Install using the package name. [PyPI package](https://pypi.org/project/agent-auto-approve/)

```sh
uv tool install agent-auto-approve
```

### From GitHub Releases

Download the wheel (`.whl`) from the release's **Assets**. Run the command below in your download directory and substitute the filename if you downloaded a different version. [GitHub Releases](https://github.com/jiind/agent-auto-approve/releases/latest)

```sh
uv tool install ./agent_auto_approve-0.2.1-py3-none-any.whl
```

Check that the CLI runs after installation.

```sh
agent-auto-approve --help
```

## Quick start

### Terminal app

Run `agent-auto-approve` in your project directory. With no registered hooks, use `↑` and `↓` to choose an action and press `Enter`.

- **Run once** enables auto-approval for one session. Its shortcut is `l` (lowercase L).
- **Add a hook** keeps auto-approval on until you pause or remove the hook. Its shortcut is `a`.

The app defaults to **Workspace only**, which auto-approves only verified paths inside the workspace. **All requests** also approves requests outside it. A global hook for the same agent may also apply.

**Run once** opens session settings directly. For **Add a hook**, first select a project or **Global**. Both forms let you switch between agent and approval mode with `Tab`. Use `↑` and `↓` to change a selection and press `Enter` to review. Selecting an existing hook opens its management menu.

Confirmations open on **Cancel** on the right. Press `Tab` to select **Start** or **Apply** on the left, then press `Enter`. When the footer shows **Esc Back**, press `Esc` to return to the previous step and edit your choice. Use `↑` and `↓` to scroll through long confirmations and keyboard help.

| Key | Action |
| --- | --- |
| `a` | Add a hook. **Global** applies to all projects. For one project, choose Current, a recent or discovered project, or Browse directory. Type to filter by project or agent directory. |
| `h` | Open approval history for the selected hook. |
| `↑` / `↓`, `Enter` | View history, change mode, pause, resume or remove a hook. Choose **Switch to** to review the current and proposed modes together. |
| `l` | Launch Codex or Claude Code in the selected project. Global rows and empty lists default to the directory where you opened the app. Press `p` to switch projects. |
| `/` | Filter by agent, scope, approval mode, or path. Use `active` or `paused` for status and `Workspace` or `All` for mode. The earlier `Yes` and `No` filters still work. Press `Enter` to keep the filter or `Esc` to clear it. |
| `b` | Review removal of **the current row only** when nothing is marked, or just the marked hooks. Use `↑` / `↓` to review paths, then `Tab` and `Enter` to remove. |
| `Space`, `A` | Press `Space` to toggle a mark on the current row. With no marks, uppercase `A` marks every removable hook in the current list, including global hooks. When any hooks are marked, `A` clears all marks. |
| `,` | Configure scan directories, startup behavior and history. **Save** and **Cancel** appear after an edit. Press `Tab` then `Enter` to save. |
| `r`, `Esc` | Refresh all agents or stop a running scan and keep the previous results. |
| `?`, `q` | Show help or quit. |

The app shows saved results immediately, then scans your home directory in the background by default. It checks global hooks separately, including agent homes outside the scan directories. The project picker shows the starting directory as Current.

Browse directory lets you navigate with arrow keys or enter a path relative to the displayed folder. Registering a project outside the scan directories also adds that project to the scan after confirmation. Removing a scan directory leaves its hooks installed.

The app stores settings, up to ten recent projects, discovered paths, hook status, and optionally the filter and selected row in `~/.agent-auto-approve/tui.json`. It rechecks hook settings before applying changes. With automatic scanning off, startup checks global and previously listed hooks. Press `r` to discover new projects.

### CLI

For a new CLI registration or session, add `--workspace-only` to limit automatic approval to the workspace. Without this option, the initial mode is `all requests`. Reinstalling an existing hook preserves its registered mode unless you choose `--workspace-only` or `--all-requests`.

Go to the root of the project you want to set up. Register a hook scoped to the workspace and check the registration. The installer creates `.codex` if needed.

```sh
agent-auto-approve install . --workspace-only
agent-auto-approve hooks --current
```

The installation message shows the agent, registration scope, approval mode, and settings file path.

Project installation and removal stop if the project and global settings resolve to the same file. For example, using your home directory as a Codex project with the default settings would target `~/.codex/hooks.json` for both. Omit `DIR` to manage the global hook.

Reinstall existing hooks once with the updated CLI to enable registration checks on each invocation. After a mode change or removal and reinstallation, cached commands from the previous registration no longer auto-approve requests. Start a new session if an open session cannot load the new command. Reinstalling also consolidates duplicate entries in the same file. Specify the desired mode explicitly if those entries disagree.

After registering a Codex hook, `install` asks the shared local app server to reload its configuration when available. Its existing chats can pick up the hook without restarting. For sessions running separately, open a new Codex chat to load the registration. Review new or changed hooks using `/hooks` in the CLI or Settings → Hooks in the desktop app. [Codex hook trust](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)

To try the hook in a single new Codex session, run this command from the project directory.

```sh
agent-auto-approve launch --workspace-only
```

`launch` looks for the selected agent's CLI on your PATH. On Windows, launching Claude Code requires the native `claude.exe`. Claude Code hooks require version 2.1.139 or later for `args` support. [Claude Code changelog](https://code.claude.com/docs/en/changelog)

Use `--claude` for Claude Code. From a project root containing `.claude`, register a hook scoped to the workspace and check the registration.

```sh
agent-auto-approve install --claude . --workspace-only
agent-auto-approve hooks --claude --current
```

Claude Code watches its settings files, so a running session can pick up hook changes without restarting. To apply the hook to a single new Claude Code session, run `agent-auto-approve launch --claude --workspace-only`. [Claude Code settings reload](https://code.claude.com/docs/en/settings#when-edits-take-effect)

Use `--agy` for Antigravity CLI. From a project root containing `.agents`, register the hook, check the registration, and then run `agy`. Use `/hooks` to see what the running session has loaded. [Antigravity hooks](https://antigravity.google/docs/hooks)

```sh
agent-auto-approve install --agy . --workspace-only
agent-auto-approve hooks --agy --current
agy
```

## Pause and review a hook

For hooks registered with an older version, run `install` again for the same target to update the script. Omit the mode to keep its current setting. These examples manage the current project's Codex hook. Omit the project path for the global hook. Add `--claude` for Claude Code or `--agy` for Antigravity.

```sh
agent-auto-approve pause .
agent-auto-approve hooks --current --status
agent-auto-approve history . --today
agent-auto-approve resume .
```

Starting with the next invocation, a paused hook leaves decisions to the agent's usual approval process. Other project, global or temporary hooks can still approve requests. Changing modes or reinstalling preserves the pause state and history. Removing and registering again starts an active hook with a separate history.

In the terminal app, `●` means active, `Ⅱ` means paused and `!` means the hook needs attention. Select a hook and press `Enter` for **Pause hook**, **Resume hook** or **View approval history**.

In history, use the arrow keys to select an event, `Enter` for details including the mode at the time of the request, `/` to filter, `x` to reset the filter, `r` to refresh and `PgUp` or `PgDn` to change pages. With the filter off, press `c` to review clearing all events for this hook.

### History and retention

```sh
agent-auto-approve history .
agent-auto-approve history . --summary
agent-auto-approve history . --passed --filter Bash --limit 20
agent-auto-approve history . --detail 42
agent-auto-approve config
agent-auto-approve config set retention-days 30
agent-auto-approve config set history off
```

Replace `42` with an event ID from the list. **Approved** means the hook issued automatic approval. **Passed** means it left the decision to the agent. **Error** indicates a parsing or inspection failure. The hook cannot report the user's eventual response or whether the command ran. Global hooks show the project or working directory when available.

Recording defaults to on, details to off and retention to seven days. The CLI and the app's **Settings** share `settings.json`, `state/` and `history.db` under `~/.agent-auto-approve/`. Events include the time, project, mode, tool name, decision and reason. Enabling `config set details on` also stores up to 4,096 characters of commands and target paths for future events. These may contain sensitive data. Turning off details or history leaves existing records intact.

Choose 1, 7, 30 or 90 days of retention. Expired events are removed on history reads and writes. Use `history . --clear` to clear this project's hook or `history --clear-all` to clear all agents' history, including removed hooks. Both ask for confirmation. Recording failures can leave gaps without affecting approval decisions. Pause and history apply only to persistent registrations.

## Commands

| Command | Behavior |
| --- | --- |
| `agent-auto-approve install [DIR] [--workspace-only | --all-requests]` | Registers a project hook when you supply an existing `DIR` and a global hook for your user account when you omit it. For Codex, creates `DIR/.codex` if needed. Claude Code requires `DIR/.claude` and Antigravity requires `DIR/.agents`. |
| `agent-auto-approve launch [--claude] [--workspace-only]` | Detects the operating system and starts a new session with the hook. Codex uses a temporary hook script and Claude Code uses a temporary settings file. The temporary file is removed when the session ends. |
| `agent-auto-approve find [DIR] [--agy] [--claude] [--codex]` | Prints absolute paths to `.agents`, `.claude`, and `.codex` directories, one per line. Combine agent flags to select specific directory types. With no flags, it searches for all supported types. |
| `agent-auto-approve hooks [DIR] [--current] [--status]` | Shows scope, mode and settings path. Add `--status` for a status column. Use `--current` to check the project root and the selected agent's global registration. |
| `agent-auto-approve pause [DIR]` | Pauses automatic approval for one hook. |
| `agent-auto-approve resume [DIR]` | Resumes automatic approval with the saved mode. |
| `agent-auto-approve history [DIR] [OPTIONS]` | Lists the latest 50 events for one hook. Use `--limit`, `--offset`, `--today`, `--approved`, `--passed` or `--error` to select events. |
| `agent-auto-approve config [set KEY VALUE]` | Shows shared settings or sets `history`, `details` or `retention-days`. |
| `agent-auto-approve uninstall [DIR] [--all]` | Removes the project hook when you supply `DIR` and the global hook when you omit it. `--all` searches recursively under `DIR` or under your home directory if you omit `DIR`. |

`install`, `hooks`, `pause`, `resume`, `history`, and `uninstall` accept one of `--agy`, `--claude`, and `--codex`. `launch` accepts `--claude` or `--codex`. These commands default to Codex.

| Agent | Global settings file | Project settings file |
| --- | --- | --- |
| Codex | `CODEX_HOME/hooks.json`, defaults to `~/.codex/hooks.json` | `DIR/.codex/hooks.json` |
| Claude Code | `CLAUDE_CONFIG_DIR/settings.json`, defaults to `~/.claude/settings.json` | `DIR/.claude/settings.local.json` |
| Antigravity CLI | `~/.gemini/config/hooks.json` | `DIR/.agents/hooks.json` |

The Antigravity CLI, app, and IDE read the same hook settings files. [Antigravity hook settings](https://antigravity.google/docs/hooks)

`hooks --current` uses the current directory as the project root. Supply `DIR` to check a different project root. This checks the two registration locations directly.

`hooks` and `uninstall --all` report settings they cannot read and return a nonzero exit status if any inspection fails. They continue processing accessible registrations.

`find` and `hooks` without `--current` search the specified directory and its descendants. When you omit `DIR`, the search starts in your home directory. In that case, `hooks` also checks the selected agent's global configuration directory if it is set outside your home directory. The commands skip inaccessible directories.

In a terminal, the progress line shows `directory...` and changes to `directory... found` when it finds a match. In terminals that support color, only `found` appears in green. The command clears the progress line before printing the results.

Run `agent-auto-approve --help` to list commands. Add `--help` to a command, as in `agent-auto-approve find --help`, to see its arguments and options. You can also use `-h`.

## Automatic approval scope

By default, the hook automatically approves tool approval requests it receives. Claude Code and Antigravity questions that require a user response use their usual prompt flow. With `--workspace-only`, the hook approves a request only when it can verify that the target path and, where applicable, the command's working directory are within the boundary below.

| Setup command | Workspace boundary |
| --- | --- |
| `agent-auto-approve install --workspace-only` | Codex uses the session's working directory. Claude Code uses the project root where the session started. Antigravity uses the working directories supplied in the hook's `workspacePaths`. |
| `agent-auto-approve install DIR --workspace-only` | The specified project root `DIR` |
| `agent-auto-approve launch --workspace-only` | The directory where you ran `launch` |

Path checks support simple POSIX `touch` and `mkdir` commands, explicit Codex filesystem permission requests, and basic Claude Code and Antigravity file tools that receive absolute paths. For Antigravity, the hook checks explicit paths for file reads, creation, edits, and directory listings. If an Antigravity command request omits the working directory (`Cwd`), the hook can check the target only when it is an absolute path. Requests involving paths outside the workspace or paths the hook cannot verify go through the agent's usual approval flow. For example, if the boundary is `~/work/test`, `touch ~/note.txt` goes through the usual approval flow because it would create a file in your home directory.

Claude Code's explicit deny rules, managed hook settings, and workspace trust policies still apply. Network sandbox prompts are handled separately. A global hook and a project hook can both apply to the same session. Check the mode of each applicable registration if you need approval limited to the workspace. [Claude Code hook reference](https://code.claude.com/docs/en/hooks#permissionrequest)

If a global hook from this tool is active for the same agent, a project `install DIR` or `launch` shows the global settings path and approval mode and asks whether to continue. Enter `y` to continue. Enter `n` or press Enter without a response to cancel.

`launch --workspace-only` also warns if the current project has an `all requests` hook. The terminal app shows active global and project registrations before starting a session. Use `↑` / `↓` to review longer messages.

## Uninstall

To remove a project hook, run `agent-auto-approve uninstall .` from the project root. To remove a global hook, run `agent-auto-approve uninstall`. This also works when the global settings are outside your home directory. Add `--claude` for Claude Code or `--agy` for Antigravity. The tool removes only hooks it registered.

If removal stops after updating the configuration, `hooks` shows `cleanup pending`. Run the same `uninstall` command again to finish.

An open session that already loaded the removed hook can continue with its normal approval flow. Codex's shared local app server can reload the removal immediately. For older registrations, `uninstall` leaves a compatibility script for open sessions. Close sessions that loaded an older registration before removing the CLI, since their cached hook command still uses its Python interpreter.

After removing the registered hooks, uninstall the CLI.

```sh
uv tool uninstall agent-auto-approve
```

## Building the package

To install from source, clone the repository and run `uv tool install .` from the root directory containing `pyproject.toml`.

Run `uv build` from the repository root to create a wheel and a source distribution in `dist/`.

## Contributing and reporting security issues

- [Contributing guide](https://github.com/jiind/agent-auto-approve/blob/main/CONTRIBUTING.md)
- [Reporting security issues](https://github.com/jiind/agent-auto-approve/blob/main/SECURITY.md)
