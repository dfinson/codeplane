---
hide:
  - navigation
---

# Quick Start

Get CodePlane running and complete your first supervised agent job. No editor required — just a terminal and a browser.

## Install

```bash
pip install codeplane
```

Verify the installation:

```bash
cpl doctor
```

This checks that Python, Git, and your agent CLIs are installed and authenticated.

??? note "Prerequisites"
    | Requirement | Details |
    |-------------|---------|
    | **Python** | 3.11 or later |
    | **Git** | Any recent version |
    | **Agent CLI** | At least one installed and authenticated: [GitHub Copilot CLI](https://docs.github.com/en/copilot/managing-copilot/configure-personal-settings/using-github-copilot-in-the-cli) or [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) |

    You also need a **local Git repository** to run jobs against.

## Start the Server

```bash
cpl up
```

Open `http://localhost:8080` in your browser.

For remote access (phone, tablet, another machine):

```bash
cpl up --remote                    # auto-generates a password
cpl info                           # prints URL + QR code (grants decision authority)
```

A password is always required for remote access — one is generated automatically unless you set it with `--password` or the `CPL_PASSWORD` env var. See [Configuration > Remote Access](configuration.md#remote-access) for Cloudflare Tunnels and other options.

!!! note "Security"
    CodePlane is secure by default — localhost-only binding, password-protected remote access, and agents isolated in dedicated worktrees. See [Security](security.md) for the full threat model and best practices.

!!! tip "First-time setup"
    The first time `cpl up` is run, `cpl setup` will be triggered automatically — it walks you through registering your first repository and setting preferences.

## Register a Repository

Go to **Settings** (`Ctrl+,`) and add a local Git repository path. This tells CodePlane which codebases it can work against.

## Create Your First Job

1. Press `Alt+N` or click **New Job**
2. Write a prompt — e.g., *"Add input validation to the user registration endpoint"*
3. Select the repository, agent CLI, and model
4. Click **Create Job**

The agent starts working in an isolated Git worktree. Your working directory is never modified.

<!-- PLACEHOLDER: Create Job -->

<!-- PLACEHOLDER: Create Job — Mobile -->

## Watch It Run

The job detail view shows live updates:

- **Activity panel** — hierarchical view of what the agent is doing, grouped by task
- **Transcript** — the agent's reasoning and tool calls with per-turn intent
- **Plan** — the agent's planned steps and progress
- **Metrics** — token usage, live cost badge, and activity-based cost breakdown

<!-- PLACEHOLDER: Running Job -->

<!-- PLACEHOLDER: Running Job — Mobile -->

## Handle Approvals

Whether the agent pauses for approval depends on the **action policy preset**:

| Preset | Behavior |
|--------|----------|
| `autonomous` | Most actions proceed — only non-contained operations require approval |
| `supervised` | Contained, reversible actions proceed; writes and mutations require approval (default) |
| `locked` | All actions checkpoint or gate — maximum oversight |

You can set the preset per-job, globally in Settings → Policy, or via the API — see [Configuration](configuration.md).

When an approval prompt appears, choose:

- **Approve** — allow this action
- **Reject** — block it; the agent may try an alternative
- **Trust Session** — auto-approve all remaining actions for this job

## Review & Merge

When the agent finishes, review the diff:

<!-- PLACEHOLDER: Diff Viewer -->

<!-- PLACEHOLDER: Diff Viewer — Mobile -->

Then resolve the job:

| Option | What it does |
|--------|-------------|
| **Merge** | Cherry-pick only the agent's meaningful commits onto the base branch, skipping setup noise |
| **Create PR** | Push the branch and open a pull request |
| **Discard** | Delete the worktree and discard all changes |

## Remote Access

Access CodePlane from your phone or any other device:

```bash
cpl up --remote                              # Dev Tunnels (default)
cpl up --remote --provider cloudflare        # Cloudflare Tunnels
cpl up --phone                               # shortcut for --remote
```

The UI is fully responsive — monitor jobs, approve actions, and send messages from anywhere.

The tunnel connector runs as a child of the server: `cpl down` stops both, and an existing connector for the same origin is reused rather than duplicated. See [Configuration > Tunnel Lifecycle](configuration.md#tunnel-lifecycle) for details.

CodePlane is a Progressive Web App — on mobile browsers you can "Add to Home Screen" for a native-like experience with push notifications.

## What's Next

- [Usage Guide](guide.md) — the full workflow in detail
- [Configuration](configuration.md) — action policy presets, remote access, tunnels
- [CLI Reference](reference/cli.md) — all `cpl` commands
