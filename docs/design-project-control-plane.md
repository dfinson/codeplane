# CodePlane as a Project Control Plane

**Status:** Proposed. Not accepted, not implemented.

**Date:** 2026-12-18

**Interactive prototype:** [`design-project-control-plane/prototype/index.html`](design-project-control-plane/prototype/index.html).
It is a self-contained page that uses representative multi-project data and runs at desktop and phone widths.

This document proposes a redesign of CodePlane's UX and architecture. It is based on an audit of the
current CodePlane source (worktree head `5b980ef3`), of CohortEX `main` (head `e1f8ddf`), on screenshots
of the running application at 1440x900 and 390x844, and on published evidence about agent harnesses
and multi-agent systems. Appendix A lists the evidence.

---

## 1. Summary

CodePlane becomes one application with one shell, built around five concepts:

| Concept | What it is | What it replaces |
|---|---|---|
| **Projects** | A scope that holds one or more repositories. Every view can be global or scoped to a project. | Separate global, project, and repository page trees |
| **Work** | A card on one board. Its state is derived from the jobs, pull requests, and decisions behind it. | Global Jobs columns, project board columns, post-start values of `task_links.state` |
| **Agents** | Persistent agent sessions you talk to directly, including an optional project coordinator. | Chats, chat-to-job launch, task chains as a separate launch path |
| **Decisions** | One attributable record type for everything that needs a human, shown in one inbox. | Approvals, recipe gates, board approvals, scattered "awaiting input" states |
| **Profiles** | A named execution policy (agent, model, tools, permissions, verification, limits, outcome). | The mandatory Recipe on every launch |

Deterministic multi-step Recipes do not go away. They become **Workflows**, an advanced capability you
opt into. They are no longer the default path for an ordinary coding task.

CohortEX plugs in through a small set of provider-agnostic **host capabilities** exposed over
CodePlane's MCP server: spawn and message sessions, report progress, request decisions, and declare
dependencies. CodePlane stores and displays the operational state. CohortEX keeps its methodology and
its standalone mode.

On the frontend, the plan adopts shadcn/ui primitives and TanStack Query. It builds about a dozen
application-level components that both global and project views compose. Assistant-ui, React Flow,
TanStack Table, and dnd-kit are each adopted only after a gate in section 9.

The plan deletes more than it adds. Section 12 lists the deletions.

---

## 2. What the current application does today

### 2.1 Observed in the running application

Screenshots of the running dev server (`cpl up --dev`, 4 projects, 3 jobs) show:

1. **Two boards that disagree.** `/` is a Jobs board with three columns: In Progress, Awaiting Input, Failed.
   `/projects/id/:id/board` has four columns: Ready/blocked, In Progress, Needs a decision, Failed.
   The project board header reads "0 tasks / 0 linked jobs / 1 standalone job / 0 in review". That
   exposes the internal task-versus-job split to the user.
2. **Three navigation layers.** Navigation uses a hamburger slideout with 9 destinations, then an inner
   Projects sidebar, then a 6-tab project strip (Overview, Board, Chats, Jobs, Cost, Settings). Repository
   pages (`/repos/:repoPath/jobs|cost|settings`) add a fourth layer.
3. **On a phone, the project tab strip overflows.** At 390px, "Settings" is clipped and has to be
   scrolled into view. Nothing tells you the strip scrolls. Every board column renders as a full-width
   stacked card, so four empty columns take about two screens of scrolling.
4. **There is no project context on the global board.** The global Jobs board has no project filter, no
   project chip on cards, and no count of how much work each project has.
5. **Chats are disconnected.** Chats are reached from both `/chats` and a project tab. A chat has a
   title, an "Unscoped" project picker, and a transcript. The chat cannot act. Work starts only through
   "launch job from chat", which copies the transcript into a new job prompt.
6. **Job detail drops the shell.** `/jobs/:id` replaces the header, so the search and command palette are
   gone and the only way back is browser navigation or the hamburger.
7. **The recipe editor is the most complex screen.** `/recipes` is a 2,487-line editor for step graphs,
   and the default launch path depends on it. The default "Standard" recipe runs a context-brief agent
   on a snapshot, then hands its output to a second implementation step.
8. **Launching ignores context.** `/jobs/new` is a full page. Its repository picker says "CodePlane will
   not select one automatically", even when you came from a project. Every launch asks for a preset,
   an execution mode (Standard: "gathers context, then implements", or Plan First), and a model.
9. **On a finished job, the composer starts a new job.** A failed job's composer reads "Start a
   follow-up job", so continuing the conversation creates a separate job instead of resuming the
   session.
10. **Test projects pollute the product.** Two "E2E history" projects appear in every project list and
   cannot be archived.

### 2.2 From the source

| Area | Finding | Location |
|---|---|---|
| Server state | One Zustand store holds server data. Components fetch it in effects with no cache, deduplication, or invalidation. SSE handlers write into the same store. | `frontend/src/store/index.ts`, `store/sseHandlers.ts`, `api/client.ts` (1,310 lines) |
| UI primitives | `components/ui` has 877 lines of primitives over 6 Radix packages. Design tokens already follow the shadcn convention (`--background`, `--primary`, `--radius`). | `frontend/src/index.css`, `tailwind.config.js` |
| Board duplication | `KanbanBoard` + `KanbanColumn` (298 lines) serve `/`. `RepoBoard` (215 lines) serves the project board with different columns and card logic. | `components/KanbanBoard.tsx`, `RepoBoard.tsx` |
| Project shell | `RepoLayout`, `RepoOverview`, `RepoJobs`, `RepoCost`, and `RepoSettings` total 1,365 lines and duplicate jobs, cost, and settings screens that exist globally. | `components/Repo*.tsx` |
| Chat | Each chat turn is one sidecar `complete()` call, not an agent session. Launching copies the transcript into a job prompt and sets `jobs.chat_id`. | `backend/services/chat/chat_service.py:105-216` |
| Task state copy | `task_links.state` (`waiting/ready/starting/running/completed/failed`) duplicates job state and has to be kept in sync with it. | `backend/models/db.py:1047-1100` |
| Recipe on every launch | Job creation requires a recipe selection. `resolve-default` publishes a compatibility recipe of context brief, then implement, with an optional plan step and gate. | `backend/services/recipe/compatibility.py:27`, `JobCreationScreen.tsx:293` |
| Approval attribution | `approvals` rows record resolution and notes but not who resolved them. | `backend/models/db.py:493-514`, `services/job/approval_service.py:120` |
| Agent self-approval | The `codeplane_approval` MCP tool can `resolve` approvals. MCP uses the same operator authentication as the UI, and localhost requests are trusted when remote access is off, so an agent cannot be told apart from the human. | `backend/mcp/server.py:545-600`, `services/auth/middleware.py:254-275` |
| Decision fragmentation | Human input is spread across `approvals`, recipe human runners plus `gate_bindings`, project board approvals, and the governance outbox. | `backend/models/db.py` |
| Event model | `EventKind` is already a provider-neutral dotted event taxonomy that both the Copilot and Claude adapters emit into. | `backend/models/events.py:32-159` |
| Name collision | "Profile" already means *integration profile* (`profile_contracts.py`, `profile_catalog.py`), which describes how an external agent is ingested. | `backend/services/adapters/` |

### 2.3 CohortEX today

CohortEX ships its own operational layer, and most of it duplicates what CodePlane already has or
should own.

| CohortEX component | Responsibility | Overlap with CodePlane |
|---|---|---|
| Foreman lane ledger `~/.cohortex/foreman/lanes/<repo>.json` | Tracks lanes (Factory sessions, reviews, leads), their dependencies, and recovery | Jobs, `parent_job_id`, task dependencies, startup recovery |
| Factory run record `~/.cohortex/factory/runs/.../<branch>.json` | Records stage, sizing tier, approval source and revision, base-branch baseline, findings with repair rounds, journey results, the pending decision, and the shadow-land verdict, so a run resumes from the record and not from chat | **Methodology state. Stays in CohortEX.** CodePlane shows the stage and pending decision it is told about, and never reads or writes the record. |
| Dashboard providers (`dashboard/providers/github.mjs`, `azure-devops.mjs`, `jira.mjs`) | Read PR checks, review threads, merges, and tracker items for the board and for `hold` wakes | PR state on cards and the PR attention signal. CodePlane's `PlatformAdapter` gains `pr_status` (section 3.4) and takes this over when hosted. |
| Dashboard SQLite (`lanes`, `events`, `held`, `phases`, `decisions`, `decision_log`, `moves`, `feed`) | Board, Inbox, Focus, Activity, Spend, Reviews, and phone pairing | Board, inbox, event feed, analytics, remote access |
| `foreman-lane-tools` MCP (`report`, `state`, `hold`, `wait`) | Lets lanes report phases, decisions, repairs, completion, and heartbeats | Job events, approvals, SSE |
| Decision lifecycle `recorded → authorized → dispatched → received → applied → confirmed`, plus `uncertain` when delivery cannot be confirmed | Gives exactly-once human decisions with revision binding | Approvals, which have no binding and no applied state. `uncertain` maps to "answered, not applied" with a retry action. |

Factory works with or without Foreman and the dashboard, and that standalone path has to survive.
Two of its rules shape the integration. Decisions use one channel, "the host's": Factory states each
one in its session and, when a coordinator is attached, sends it with purpose `needs_input`. The
lane tools only mirror it. And without the lane tools, a held run is woken by a session automation
on its own session. Both are host capabilities, which is exactly what CodePlane provides (section
5.2), so no Factory rule has to change for CodePlane to host it.

---

## 3. Domain model

### 3.1 Projects

A project keeps its current shape: `projects` with a `repo_paths` JSON list. Repositories stay
attributes of a project. They are not entities with their own pages.

- **Repository is a filter and a target, not a place.** Every scoped view accepts `?repo=` and every
  launch form has a repository picker. Repository-level jobs and cost pages are deleted. Their content
  is the project history and analytics views with `?repo=` (section 11).
- **Add `projects.archived_at`.** Archived projects drop out of the switcher, the boards, and the
  inbox, but their history stays. This fixes the E2E clutter without deleting data.
- **No repository table.** Per-repository settings stay in the existing project settings JSON. A
  normalized table would add a migration and joins and enable nothing the redesign needs.

### 3.2 Work

**A work item is a projection, not a new table.** The board shows one card per work item. A card is
one of two things:

- a **planned item**: a `task_links` row that may have dependencies and a tracker ticket and that has
  not finished, or
- a **standalone job**: a job with no task link.

The card's state is always computed from the jobs, PR columns, and open decisions behind it:

| Board column | Derived from |
|---|---|
| **Planned** | Task link with no job yet, or whose dependencies are unmet. The card shows "blocked by #x" from `task_link_dependencies`. |
| **Running** | Latest job is `preparing`, `queued`, or `running`. |
| **Needs you** | Latest job is `waiting_for_approval`, or the item has any open decision. |
| **In review** | Job is `review`, or its PR is open and not merged. |
| **Done** | Job `completed` and PR merged or no PR. Shows the last 7 days by default. |
| **Failed** | Latest job is `failed` and no newer job exists for the item. A `canceled` job goes to Done with a "Canceled" label, because canceling is a deliberate outcome, not an alert. |

`task_links.state` keeps exactly one job: it is the start claim. `TaskLinkRepository.claim_ready`
(`backend/persistence/task_link_repo.py:351`) moves a link from `ready` to `starting` only if it is
still `ready`, which is what stops two dispatchers starting the same task. Startup repair also
relies on it, through `list_legacy_unlinked_starting`. The column therefore stays, and so do its
pre-start values (`waiting`, `ready`, `starting`). What changes:

- The board, `GET /api/work`, and the project board API derive `running`, `completed` and `failed`
  from the attached job instead of reading them from the link.
- In the same change, `TaskExecutionService._refresh` stops writing those values, the remaining
  readers (`project_board_repo`, `api/projects.py`, `recipe_service`) move to the derived state, and
  the `TaskLinkState` literal narrows to the pre-start values. Migration 0100 maps existing
  post-start rows back to `starting` (they all have an attached job, so their displayed state comes
  from the job).

A double-claim concurrency test guards the claim. This removes the "manually
synchronized representation of execution" the brief calls out, without removing the concurrency
control that the stored state currently provides.

`GET /api/work?project=&repo=&status=&q=` returns `WorkItem` projections for both scopes. The global
board is the same endpoint without `project`.

Relationships stay where they already live:

- dependencies in `task_link_dependencies`
- lineage in `jobs.parent_job_id`
- PR state in the job's PR columns
- artifacts in the existing artifact store, keyed by job

### 3.3 Agents

An **agent session** is a job viewed as a conversation. CodePlane already runs persistent, resumable
agent sessions for every job. The redesign makes the conversation the primary interface to them and
removes the separate Chat concept.

| Need | How existing infrastructure covers it |
|---|---|
| Talk to an individual coding agent | Job detail's follow-up composer already sends to the live session. It becomes the conversation surface. |
| Persistent project coordinator | A job with `role = 'coordinator'`, `repo = NULL` (already nullable), and no worktree. It runs the Foreman profile and lives until the user ends it. |
| Session resumption and recovery | Existing terminal-state resume and startup recovery. Coordinators get `recovery: resume` from their profile. |
| Context-aware delegation | The coordinator calls `codeplane_session.spawn` (section 5). The child job gets `parent_job_id = coordinator`. |
| Dependencies | `codeplane_session.spawn` accepts `after: [{item, on}]`. This creates a task link with dependency edges, and the job starts when the prerequisites satisfy the rule. `on` defaults to today's rule, `pr_created` or `merged` (`_SUCCESSFUL_RESOLUTIONS`, `task_execution_service.py:58`), so existing chains behave as before. `on: merged` is an opt-in for stacked work that must build on merged code. |
| Communication between sessions | Existing `peer_messages` and `send_peer`, exposed as `codeplane_session.message`. |
| Visibility into delegated work | The Agents view shows the coordinator conversation beside its child sessions, built from `parent_job_id`. |

**Why there is no new "session" or "orchestrator" table.** Jobs already have identity, project scope,
state machine, events, resume, cost, artifacts, lineage, and peer messaging. A separate table would
duplicate every one of those and force the board to merge two lifecycles. The one addition is
`jobs.role TEXT NOT NULL DEFAULT 'worker' CHECK (role IN ('worker','coordinator'))`. It lets the shell
show coordinators separately and enforce one active coordinator per project.

Migration 0102 has to do two more things for this to work:

- **Relax the workspace constraint.** `ck_jobs_workspace_identity` (`backend/models/db.py:332-335`)
  only admits observation-only integration jobs or jobs with both `repo` and `base_ref`. The
  migration rebuilds it, in SQLite batch mode, with a third branch:
  `role = 'coordinator' AND repo IS NULL AND base_ref IS NULL`. Worker jobs keep the current rule.
- **Enforce one coordinator.** It adds a partial unique index on `jobs(project_id)`
  `WHERE role = 'coordinator' AND state NOT IN ('completed','failed','canceled')`. Two concurrent
  "Start a Foreman" requests then produce one coordinator and one conflict that the UI resolves by
  opening the existing one.

Tests insert a coordinator row, reject a coordinator with a repository, and reject a second active
coordinator.

**Orchestrators stay optional.** "New task" launches a worker job directly. A coordinator never sits
between the user and a single task.

**Chats are deleted, not converted.** Existing chats were stateless sidecar exchanges, so turning them
into sessions would invent context they never had. A migration drops `chats` and `chat_messages` and
their data. `/chats/*` routes render Not Found. The chat service, its API, and `ProjectChats.tsx`
(773 lines) are deleted.

### 3.4 Decisions

A **decision** is anything that blocks progress until a person answers. The inbox also shows derived
**attention signals**, which are states and not requests:

| Inbox row | Source | Resolved by |
|---|---|---|
| Tool or permission approval | decision `kind=tool_approval` | Approve or reject |
| Workflow gate | decision `kind=workflow_gate`, linked from `gate_bindings` | Approve or reject the bound step |
| Plan, brief, or spec approval | decision `kind=plan_review` with a revision binding (a spec revision hash, or the SHA-256 of a brief) | Approve this revision or request changes |
| Agent question | decision `kind=question`, from an agent | Answer, or choose one of the listed alternatives |
| Failed or interrupted session | signal: job `failed`, or interrupted and resumable | Resume, retry, or dismiss |
| PR needs attention | signal: review requested, changes requested, unanswered review threads, failed checks, or base branch ahead | Open the PR inspector |
| Unresolved review findings | signal: open Sparring Partner findings reported by a session | Send back to the session or dismiss |

**PR status source.** CodePlane can create a PR today but cannot read one back: `PlatformAdapter`
(`backend/services/adapters/platform_adapter.py:50`) has only `check_auth` and `create_pr`. It gains
`pr_status(pr_url) -> PRStatus` (checks, review decision, unresolved threads, base-ahead, merged),
implemented by the GitHub (`gh pr view --json`), Azure DevOps and GitLab adapters that already exist.
A poller refreshes it for every job with an open PR and emits an event when it changes. That event
feeds the PR attention signal, the card's checks badge, the `after ... on: merged` dependency rule,
and the wake of a held session (section 5.2). It replaces the CohortEX dashboard's providers for
hosted sessions.

**Idempotent requests.** `codeplane_decision.request` returns the existing open decision when the
same job asks again with the same `kind` and `binding`. An agent that both states a decision through
the host channel and mirrors it through the lane-tools adapter therefore creates one row, not two.

**Decision table.** Extend `approvals` instead of creating a fourth store, and rename it to
`decisions`. On SQLite 3.26 and later, `ALTER TABLE ... RENAME TO` rewrites the foreign keys that
point at it (checked on the bundled 3.49.1), so migration 0099 is a plain `op.rename_table` plus new
columns. The same change updates every reference to the old name: `__tablename__` and the two
`ForeignKey("approvals.id")` strings (`backend/models/db.py:240`, `:494`, `:1187`), the raw SQL in
`backend/services/story/service.py:599`, the table allowlist in
`backend/services/metrics/query_executor.py:44`, and tests that query the current schema.
`ApprovalRow`, `ApprovalRepository` and `ApprovalService` become `DecisionRow`,
`DecisionRepository` and `DecisionService` in the same change. Migration 0099 adds:

```text
kind            TEXT  NOT NULL DEFAULT 'tool_approval'  -- tool_approval | workflow_gate | plan_review | question
project_id      TEXT  NOT NULL                           -- backfilled from jobs.project_id
category        TEXT  NOT NULL DEFAULT 'authorization'  -- authorization | judgment | outside
question        TEXT                                     -- description stays for tool approvals
why             TEXT
recommendation  TEXT
alternatives    JSON  NOT NULL DEFAULT '[]'
binding         JSON                                     -- {revision, attempt, step_id} the answer applies to
requested_by    TEXT  NOT NULL                           -- 'agent:<job_id>' | 'runtime' | 'workflow:<run_id>'
resolved_by     TEXT                                     -- 'user:<principal>' | 'policy:<rule_id>' | 'trust:<grant_id>'
resolution_channel TEXT                                  -- 'web' | 'mobile' | 'mcp-operator' | 'policy'
applied_at      DATETIME                                 -- set when the requester acknowledges the answer
```

- Every historic row backfills `requested_by = 'legacy:unknown'`. Only rows with a non-null
  `resolution` backfill `resolved_by = 'legacy:unknown'`. Open rows keep `resolved_by` null, so
  they are not shown as answered. The migration does not invent an actor.
- `gate_bindings` gains a nullable `decision_id`, and recipe human runners create a decision row when
  they open. Existing open gates are backfilled.
- `applied_at` reproduces CohortEX's receipt-versus-applied distinction. A decision is answered when
  `resolution` is set and applied when the requester acknowledges it. The inbox keeps showing a
  decision as "answered, not yet applied" until then.

**Authorization rule.** A decision with `category = 'authorization'` can only be resolved by a human
principal or by an explicit policy or trust rule a human created. Rejecting agent tokens is not
enough. `is_request_authenticated` (`backend/services/auth/middleware.py:254-275`) accepts any
localhost request when remote access is off, and when auth is disabled, so an agent on the same
host could call the REST endpoint without its token. Resolving an authorization decision therefore
requires positive proof of a human session:

- an HttpOnly, SameSite=Strict session cookie issued to the served UI (or a paired phone), and
- a matching CSRF header on the resolve request.

The cookie is issued only by `/api/auth/csrf` in exchange for the launch token in
`CODEPLANE_HOME/ui-launch-token`, which reaches the browser through the `?ui_token=` URL that
`cpl up` prints and QR-codes. The SPA strips the token from the address bar on load. Request headers
such as `Sec-Fetch-*` are never trusted, because any local process can forge them.

A request with neither gets `403`, even from localhost with auth disabled. Agent tokens (section
5.3) get `403` on both REST and MCP. The operator's MCP client must present an operator token, which
records `resolution_channel = 'mcp-operator'`. This closes the self-approval gap in
`codeplane_approval`.

This is a boundary against agent tools calling the API. It is not a sandbox. A process running as the
same OS user can still read the browser's cookie store. Full isolation would need agents to run as a
separate OS user or in a container, which is out of scope here.

`cp_decision_outbox` (`backend/models/db.py:1413`) stays separate. It records automated governance
policy verdicts per action (`action_digest`, `decision`) for delivery. These are policy outcomes, not
requests for a human, so they neither enter the Inbox nor compete with the decisions table.

Migration 0101 drops the governance tables that only held state imported from the TraceForge ledger
(`cp_legacy_*`, `cp_retained_*`, `cp_governance_merge`, `cp_governance_orphans`) and the superseded
`cp_reason_grants`. On main those rows still fed budget totals, the cross-policy grant guard, reason
grants and the guard against recounting imported tool calls. All of that matters only while a job can
run. The upgrade therefore fails, listing the affected jobs, while any such row (or any pre-`cp-tool-v1`
tool identity) belongs to a job that is not completed, failed or canceled. For terminal jobs the rows
are history only. The author's database held 117 `cp_legacy_rows` and one `cp_legacy_budget` row. Each
belongs to a failed job or to a TraceForge session that never became a CodePlane job, so it upgrades
without losing live state.

### 3.5 Profiles

An **execution profile** is a named, revisioned launch policy. It decides *what an agent is allowed and
expected to do*, not *the order in which it reasons*.

```yaml
# Example: the built-in "Factory" profile
name: Factory
agent: factory                # optional CohortEX agent name. If absent, the provider default agent.
provider: copilot             # copilot | claude
model: claude-opus-5.5
reasoning_effort: high
skills: []                    # none forced. Factory loads its own skills and launches Spec Master and Sparring Partner itself.
tools:
  mcp: [codeplane]
  capabilities: [read, write, shell, delegate, external_access]
workspace:
  mode: worktree              # none | snapshot | worktree
  base: default-branch
context:
  memory: repository          # none | repository | global. The host binds this to its memory provider.
  instructions: repository
permissions:
  mode: auto-safe             # existing job permission modes
approvals:
  require: []                 # none. Factory decides its own gate by sizing (Direct, Brief, Spec).
verification:
  required: []                # none added. Factory already requires Sparring Partner and acceptance journeys.
limits:
  max_turns: 400
  budget_usd: 25
  wall_clock_minutes: 240
outcome: pull_request_held    # none | report | commit | pull_request | pull_request_held
recovery: resume              # resume | restart | none
phases: [Specify, Review spec, Implement, Spar, PR open, Done]   # display only. A Direct change skips the first two.
```

The Factory profile deliberately sets no approvals, skills or verification. Factory's sizing decides
whether a change needs no approval (Direct: the user's own request already states it), a chat brief,
or a served specification, and it already runs independent review and acceptance journeys in every
tier. A profile that added `plan_review` or a reviewer would force a spec gate on settled changes and
a second review on top of Factory's. Those fields exist for Direct and Custom profiles, which have no
methodology of their own.

Built-in profiles:

| Profile | Agent | Workspace | Outcome | Notes |
|---|---|---|---|---|
| **Direct** (default) | provider default | worktree | commit or PR, the user's choice | One continuous session. This replaces the Standard recipe. |
| **Factory** | CohortEX `factory` | worktree | `pull_request_held` | Gates, review and acceptance come from Factory itself. The profile adds none. |
| **Foreman** | CohortEX `foreman` | none | report | `role = coordinator`, `recovery = resume` |
| **Review** | CohortEX `sparring-partner` | snapshot | report | Read-only |
| **Investigation** | provider default | snapshot | report | Read-only, can run commands, cannot push |
| **Custom** | user-defined | | | Copies any built-in |

Agent-backed profiles (Factory, Foreman, Review) appear only when the named agent is installed for the
selected provider. CodePlane checks the provider's agent list and does not ship or hardcode CohortEX
behavior.

**Storage.** New `execution_profiles` and `execution_profile_revisions` tables. They copy the
recipe-revision pattern: immutable, checksummed revisions that jobs pin through
`jobs.profile_revision_id`. They are not new rows in `recipe_definitions`, because a profile has no
steps, routes, or bindings, and the recipe validator, run service, and editor all assume a step graph.
In code and API the name is always `execution_profile`, to avoid clashing with the existing
`IntegrationProfile`. The UI calls the existing one "Integrations".

**Direct replaces the compatibility recipe.** Plan First stops being a second agent step. The Direct
profile can declare `approvals.require: [plan_review]`. The same session writes the plan, requests a
`plan_review` decision bound to that plan revision, and continues in the same context after approval.
The gate survives and the handoff does not.

### 3.6 Workflows

Recipes become **Workflows**. The step-graph schema, runners (agent, command, human, block, map, loop),
gates, workspace leases, revisions, and runs are unchanged. What changes:

- Launch no longer requires a Workflow. `JobCreateRequest.recipe` is replaced by two optional fields,
  `profile_revision_id` and `workflow`, and a launch sets at most one. With neither, the project's
  default profile (Direct) applies. `JobCreationScreen`, the MCP launch tool and the API change in
  the same commit.
- Workflows sit under Settings, then Advanced, then Workflows (`/workflows/:id?`). `/recipes/*` is
  retired with no redirect.
- A Workflow's agent steps may reference a profile instead of inlining model, capabilities, and
  workspace. Inline fields stay valid.
- Existing revisions and runs are untouched. In-flight runs continue because each run pins its
  revision (`recipe_runs.revision_id`, `backend/models/db.py:87`) and the run service does not
  change. Profile launches pin `jobs.profile_revision_id` instead.
- Existing jobs that pinned the configured default recipe show "Standard (workflow)" in history.

---

## 4. Orchestration principles

The evidence (Appendix A) supports a default of **one strong model owning one change continuously**,
with independent verification bolted on where it measurably helps:

1. **Do not split one reasoning task across agents by default.** Freehand's minimal model-directed
   harness beat prescribed harnesses for frontier models (+5.1pp average, about 45% lower cost).
   Cognition's "Don't build multi-agents" reports context fragmentation as the main failure. MAST
   attributes many multi-agent failures to inter-agent misalignment and lost context.
2. **Handoffs must carry evidence.** When a handoff is unavoidable, structured context-bearing handoffs
   cut repeated events by 20-59% (Handoff Debt) and improved task success from 80% to 86.9% (Semantic
   Context Handoff). CodePlane's `codeplane_session.spawn` takes a brief plus artifact references, not
   a pasted transcript.
3. **Parallelize independent work, not one change.** Anthropic's multi-agent research system improved
   breadth-first research by about 90% at roughly 15x tokens. That fits independent lanes, not a single
   diff.
4. **Keep verification independent and actionable.** Diagnostic review feedback resolved 21% of issues
   versus 8% for verdict-only feedback (SWE-Review). Specialist reviewer panels did not beat a single
   strong judge. Executable acceptance checks and rubric-based selection add measurable gains.
5. **Fixed pipelines are a legitimate choice when the task is narrow** (Agentless). That is what
   Workflows are for.

**What this means for CodePlane.** The Direct profile removes the context-brief handoff. Profiles
express required outcomes and verification, never step order. Coordinators delegate only independent
work items.

**What this means for CohortEX.** Nothing needs to change. Checked against `cohortex` `origin/main`
at `e1f8ddf`, current Factory and Foreman already follow these principles:

| Factory or Foreman behavior (`agents/orchestration/factory.agent.md`, `foreman.agent.md`) | Principle it matches |
|---|---|
| Sizing by open intent before any spec: Direct (settled, the user's own words) skips specification and approval, Brief posts independent forks as a chat brief, Spec only when forks interact or someone else must comment | No artificial planning stage. Spec work only where the decision needs it. |
| One owner per change: Spec Master writes any specification and delivers the change under `spec-delivery` in every tier, and "a bounded change stays one owner and one patch" | Continuous ownership of one change |
| Sparring Partner reviews and runs the acceptance journeys in a separate session | Independent, diagnostic verification |
| At most 2 repair rounds per finding, a repeated failure signature means replan | Bounded, evidence-backed repair |
| Foreman launches each lane as a Factory session and adds no rules, delegates only independent lanes, queues dependents until the prerequisite merges, uses domain leads only at 3 or more lanes and at most 2 levels | Parallelize independent work, not one change |
| Neither Factory nor Foreman merges or approves its own work | Authorization boundary, also enforced in CodePlane by the authorization rule |

The only CohortEX change in this design is the optional CodePlane backend for `foreman-lane-tools`
(section 5.4).

---

## 5. CodePlane and CohortEX boundary

### 5.1 Responsibilities

```mermaid
flowchart LR
  subgraph CohortEX["CohortEX (methodology)"]
    A[Agents: Foreman, Factory, Spec Master, Sparring Partner]
    S[Skills, rules, gates, sizing]
    R[Factory run records]
    L[lane-tools adapter]
  end
  subgraph CodePlane["CodePlane (execution and operational state)"]
    M[MCP host capabilities]
    J[Jobs and sessions]
    D[Decisions and inbox]
    W[Work projection and dependencies]
    E[Events, cost, artifacts]
  end
  A --> L
  L -- "hosted: CODEPLANE_URL set" --> M
  L -- "standalone" --> X[(CohortEX dashboard SQLite)]
  M --> J & D & W & E
```

CodePlane owns: sessions, lifecycle, recovery, dependencies between work items, decisions and their
attribution, events, costs, artifacts, the board, the inbox, and remote access.

CohortEX owns: agent definitions, skills, rules, Factory stages and sizing, Spec Master and Sparring
Partner methods, Factory run records, and the standalone dashboard used when nothing hosts it.

### 5.2 Host capabilities

Three tools are added to CodePlane's MCP server. They are provider-agnostic and contain no CohortEX
vocabulary.

| Tool | Actions | Backed by |
|---|---|---|
| `codeplane_session` | `spawn {project, repo?, profile, brief, artifacts?, after?}`, `message {to, body}`, `status {id?}`, `list {project, parent?}`, `resume {id}`, `cancel {id}`, `hold {since?}` | Job service, `parent_job_id`, task-link dependencies, `peer_messages`, resume, PR status events |
| `codeplane_decision` | `request {kind, category, question, why?, recommendation?, alternatives?, binding?}`, `status {id}`, `wait {id, timeout}`, `ack {id}` (sets `applied_at`) | `decisions` |
| `codeplane_report` | `progress {phase?, summary, seq}`, `finding {severity, summary, ref}`, `outcome {kind, ref}` | Job events (`EventKind`) with idempotency by `(job_id, seq)` |

The existing `codeplane_job` and `codeplane_approval` stay. `codeplane_approval.resolve` follows the
authorization rule.

**The host's decision channel and wake.** Factory requires two things of its host and stops at that
stage without them: a decision channel and a way to be woken while it holds a PR. CodePlane provides
both and says so in the host note it adds to every hosted session's instructions:

- *Decision channel:* `codeplane_decision.request`. Factory's own "state it in the session" step
  still happens, and the conversation renders the decision card from the row, so the user sees it in
  the session and in the inbox, once.
- *Wake:* `codeplane_session.hold {since}` blocks until something the session must react to changes:
  one of its decisions is resolved, the user sends it a message, or the PR status of its job changes
  (checks, review threads, conflicts, base ahead, merge). It returns `{signature, changes}`, or
  `{signature, pending: true}` after 45s so the agent loops. The `since` signature makes a repeated
  call return immediately when something changed between calls. Without `hold`, a provider's own
  session automation still works, but `hold` reacts as soon as the change happens.

**Phases are opaque.** `progress.phase` is a string the agent chooses. A profile may declare an ordered
phase list for display (Factory declares Specify, Review spec, Implement, Spar, PR open, Done, and a
Direct-sized run reports from Implement), and the card shows the current phase. CodePlane never
interprets phase names.

### 5.3 Who may authorize

`authorization` decisions need positive proof of a human, not an agent identity:

- the served UI proves a human with the HttpOnly `cpl_ui` session cookie plus a matching `X-CSRF-Token`
  header, and records `resolved_by = 'user:<principal>'`, `resolution_channel = 'web'`. The cookie is
  minted only for a browser that presents the launch token from `CODEPLANE_HOME/ui-launch-token`;
- the operator's MCP client proves itself with the operator token stored in
  `CODEPLANE_HOME/operator-token`, and records `resolution_channel = 'mcp-operator'`.

Every other caller, including a hosted agent session calling the REST API or MCP from localhost, gets
`403`. Transport authentication trusts localhost when remote access is off, so it is not used as proof.
Hosted agents can still raise decisions and resolve `judgment` decisions their own session owns.

A session-scoped agent token was considered and dropped. The rule above already denies agents, and a
token that nothing issues or checks would only be dead code. It becomes worth adding when agents need
project-scoped read limits, which this change does not introduce.

### 5.4 CohortEX changes (in the CohortEX repository)

The `foreman-lane-tools` server gains a CodePlane backend. When `CODEPLANE_URL` is set, it maps:

| lane-tools | CodePlane |
|---|---|
| `report kind=phase/subagent/repair/completion/ended/recovery/applied` | `codeplane_report.progress/finding/outcome`, or `codeplane_decision.ack` for `applied` |
| `report kind=decision` | `codeplane_decision.request` (question, why, recommendation, alternatives, binding, category). Idempotent on `kind` and `binding`, so the mirror of a decision Factory already raised through the host channel finds the same row. |
| `hold` (blocks, returns on the user's decision, a user message, or a lane-state change) | `codeplane_session.hold` with the same `signature` and `since` contract |
| `wait` (long poll capped at 45s, `dashboard/store.mjs:19`) | `codeplane_decision.wait` with the same 45s cap, returning `pending` on timeout so the agent loops |
| `state` | `codeplane_session.status` and `list` |
| Foreman `report kind=register/move/hello` | Not needed when hosted. CodePlane already knows the session, its project and its parent. The adapter acknowledges them as no-ops. |
| Foreman `report kind=reply/taken` (dashboard chat with the lane) | Session messages: the human writes in the session conversation, and the agent's reply is an ordinary message event |
| 30s beat, 90s stopped | Not needed. CodePlane observes the live session directly. |
| Foreman lane ledger | `codeplane_session.list {parent}` plus dependencies. When hosted, the ledger is a read-only cache. |
| Dashboard PR providers | `PlatformAdapter.pr_status` (section 3.4) |

When `CODEPLANE_URL` is not set, lane-tools uses its current SQLite store unchanged. The dashboard is
documented as the standalone surface and not used when hosted. Factory run records stay where they are.

---

## 6. Application shell and navigation

### 6.1 Structure

```text
┌ Sidebar (collapsible) ─────┬ Header: scope ▸ view          ⌘K   ● Connected ┐
│ [Project switcher ▾]       ├─────────────────────────────────────────────────┤
│  Work            12        │ Filter bar: repo · status · profile · search   │
│  Inbox            4 ●      │                                                │
│  Agents           6        │        View (board / list / conversation)      │  Inspector
│  Insights                  │                                                │  (sheet, resizable)
│ ─ Projects ─               │                                                │
│  ● All projects            │                                                │
│  ● CodePlane      3 ●      │                                                │
│  ● NexusWealth    1 ●      │                                                │
│  ● CohortEX                │                                                │
│ ─────                      │                                                │
│  Settings                  │                                                │
└────────────────────────────┴────────────────────────────────────────────────┘
```

- **Four primary views, in every scope:** Work, Inbox, Agents, Insights. Global and project scopes use
  the same components. Only the `project` filter differs.
- **Scope is in the URL path.** `/all/work` and `/p/:projectId/work`. Changing project keeps the view and
  the non-project filters, so Inbox in CodePlane switches to Inbox in NexusWealth.
- **Filters persist in the URL** (nuqs) and, per scope and view, in local storage. Deep links reproduce
  exactly what the sender saw.
- **The inspector opens beside the view.** `?inspect=job:<id>`, `?inspect=decision:<id>` and
  `?inspect=work:<id>` open a resizable side
  sheet on desktop and a full-height sheet on phones.
  Closing it returns to the same scroll position and filters. `/jobs/:jobId` still opens the full-page
  session.
- **The command palette** (`⌘K`, cmdk) covers every project, view, session, and action, including "New
  task in …", "Open inbox", and "Switch to …".

### 6.2 Phone

- **Bottom tab bar:** Work, Inbox (badge), a center **+** for launch, Agents, and Insights. Settings
  is in the project switcher sheet.
- **The project switcher** is the header title. Tapping it opens a sheet with search, per-project
  attention counts, and an "All projects" entry.
- **The board** shows one column at a time with a segmented status control and counts. Cards keep the
  same anatomy as desktop. Moving a card uses the card menu, not drag.
- **Decision cards** have 44px Approve and Reject or answer targets, so the common inbox journey takes
  two taps.
- **The inspector** is a full-screen sheet with tabs (Conversation, Changes, Checks, Cost) and a
  persistent composer.

### 6.3 Interaction counts for common tasks

Counted by walking the current app's navigation (section 2.1) and the prototype, from a cold start on
the default route. Typing is not counted.

| Task | Current (desktop / phone) | Proposed (desktop / phone) |
|---|---|---|
| See everything that needs me across 3 projects | 1 + 3 × 3 = 10 / 10 (Awaiting Input tab, then each project's board) | 1 / 1 (Inbox) |
| Approve one pending decision | 3 / 4 (open job, scroll, approve) | 2 / 2 (Inbox, Approve) |
| Switch project and stay on the board | 3 / 4 (hamburger, Projects, project, Board) | 2 / 2 (switcher, project) |
| Launch a simple coding task | 4 / 5 (New Job, open repository picker, pick repository, Create) | 2 / 2 (+, Start), with project and repo prefilled from scope |
| Look at a job's diff and cost from the board | 3 + back navigation | 2 (card, Changes tab), with the board kept |
| Message the project coordinator | Not possible (chat cannot act) | 2 (Agents, Foreman) |

---

## 7. Reusable application components

Global and project views are compositions of these. Each one replaces specific current code.

| Component | Responsibility | Built on | Replaces |
|---|---|---|---|
| `AppShell` | Sidebar, header, scope routing, mobile tab bar | shadcn `Sidebar`, `Sheet` | `NavMenuSlideout`, `RepoLayout`, page headers |
| `ProjectSwitcher` | Scope selection with attention counts | shadcn `Command` in a `Popover` or `Sheet` | `ProjectsOverview` list, inner Projects sidebar |
| `FilterBar` | Repo, status, profile, and text filters, bound to the URL | shadcn `DropdownMenu`, `Badge`, nuqs | Per-screen filter inputs |
| `WorkBoard` | Columns from the `WorkItem` projection, grouping, a mobile single column | Own layout. dnd-kit only if the gate passes. | `KanbanBoard`, `KanbanColumn`, `RepoBoard`, `MobileJobList` |
| `WorkCard` | Title, project and repo chip, profile, phase, PR, checks, decision badge, cost | shadcn `Card`, `Badge`, `HoverCard` | Two card implementations |
| `AttentionInbox` | Decisions plus signals, grouped by urgency, inline actions | `DecisionCard`, TanStack Query | `RecipePendingDecisions`, approval banners, Awaiting Input tab |
| `DecisionCard` | Question, why, recommendation, alternatives, binding, actor, answered or applied state | shadcn `Card`, `RadioGroup`, `Button` | `RecipeGateDecision`, approval prompts |
| `Inspector` | Resizable side sheet or full-screen phone sheet with typed tabs | shadcn `Sheet`, `Resizable`, `Tabs` | `JobDetailSidebar`, `JobDetailMobile`, task panel in `RepoBoard` |
| `AgentConversation` | Normalized event stream, tool calls, artifacts, decisions inline, composer | Existing `CuratedFeed` and `ToolRenderers` over normalized events. assistant-ui after its gate. | Chat transcript, job Live tab |
| `EventFeed` | Compact cross-session activity | TanStack Virtual | Activity logs in several screens |
| `DataTable` | Sortable, filterable lists (history, sessions, profiles) | TanStack Table after its gate, otherwise the existing tables | `HistoryScreen` table, `RepoJobs` |
| `SessionControls` | Status pill, pause, resume, cancel, retry, open terminal | shadcn `DropdownMenu`, `Button` | Controls duplicated across job views |
| `ArtifactViewer` | Diff, file, image, report, and log, picked by artifact type | Existing Monaco `DiffViewer`, xterm | Ad hoc artifact tabs |
| `LaunchSheet` | Describe, scope, profile, repo, and advanced profile overrides | shadcn `Sheet`, `Form`, `Select` | `JobCreationScreen` as a full page, `RecipeLaunchPicker` |

### 7.1 Normalized agent events

Both providers already emit `EventKind`. The frontend consumes one discriminated union and never
branches on provider:

```ts
type AgentEvent =
  | { type: "message"; role: "user" | "agent"; text: string; delta?: boolean }
  | { type: "tool"; id: string; name: string; status: "running" | "ok" | "error"; input?: unknown; output?: unknown }
  | { type: "decision"; decisionId: string }   // rendered by DecisionCard
  | { type: "artifact"; artifactId: string; kind: "diff" | "file" | "report" | "image" | "log" }
  | { type: "progress"; phase?: string; summary: string }
  | { type: "peer"; from: string; to: string; text: string }
  | { type: "status"; state: JobState }
  | { type: "cost"; usd: number; currency: string; tokens: number };
```

The mapping lives in one module (`src/api/agentEvents.ts`) generated against `EventKind`. Tool rendering
stays in the existing `ToolRenderers` registry keyed by normalized tool name.

### 7.2 Server state

TanStack Query owns server state. Query keys follow resources: `["work", scope, filters]`,
`["inbox", scope]`, `["job", id]`, `["job", id, "events"]`, and `["decisions", scope]`. The single SSE
connection stays. Its dispatcher calls `queryClient.setQueryData` for event appends and
`invalidateQueries` for the resource keys an event touches, batched per animation frame. Reconnect
triggers one `invalidateQueries({ queryKey: ["work"] })` and `["inbox"]` resync. Zustand keeps
only UI state: sidebar, inspector, theme, and draft composer text. `beginJobRead` sequencing is kept
inside the job query function.

---

## 8. Design tokens and interaction rules

- Keep the existing HSL token set. It already matches shadcn naming, so shadcn components drop in
  without a theme migration.
- Add semantic status tokens used by every badge, card stripe, and chart: `--status-running`,
  `--status-attention`, `--status-review`, `--status-done`, `--status-failed`, `--status-planned`.
- Density: 32px rows on desktop lists, 44px minimum touch targets on phones, 8px grid.
- Cost always renders through `jobCostLabel` with typed currency.
- Every destructive or authorizing action shows who is acting and what binding it applies to.

---

## 9. Library decisions

Versions and claims are as of December 2026 (Appendix B).

| Library | Decision | Why | Gate |
|---|---|---|---|
| **shadcn/ui** (copy-in, Radix-based) | Adopt for Sidebar, Command, Sheet, Dialog, DropdownMenu, Tabs, Resizable, Sonner, Form, Badge, Card, HoverCard | It extends the 6 Radix packages already in use, works on Tailwind 3 and React 18, matches the existing tokens, and is code we own | None |
| **TanStack Query v5** | Adopt | Removes hand-written fetch, cache, and dedupe from components and the store. It is designed to work with push invalidation. | None |
| **nuqs** | Adopt | URL-bound filter state with typed parsers. It is small and works with react-router 7. | None |
| **assistant-ui** | Spike, then decide | Its ExternalStoreRuntime fits a custom backend, but CodePlane's conversation includes decisions, artifacts, and peer messages, and `CuratedFeed` and `ToolRenderers` already exist. The published version (0.15.40) lags its documentation (0.15.44). | Render one real job's events with tool calls, a decision card, and a diff artifact, at under 400 lines of glue. Otherwise extend `CuratedFeed`. |
| **TanStack Table v8** | Adopt for History and Profiles when those screens are rebuilt | Headless, so the existing styling stays. v8 is stable with React 18. | One real table migrated with sorting, filters, and virtualization |
| **React Flow 13** (MIT) | Defer | Useful for session lineage and the Workflow editor. Lineage is shown as an indented list first. | Adopt when the Workflow editor is rebuilt or lineage depth exceeds what a list shows well |
| **dnd-kit** | Defer | Moving cards between columns is rare because state is derived. A card menu covers the action. | Only if a manual ordering feature is accepted |
| **Kibo UI** | Do not adopt now | Kanban and Gantt declare React 19, and Gantt sensors are mouse-only | Revisit after a React 19 upgrade |
| **Mantine** | Reject | Overlaps shadcn and Radix, and v9 requires React 19.2 | |
| **CopilotKit, Vercel AI SDK UI** | Reject | Overlaps assistant-ui and assumes its own backend protocol | |
| **Vaul** | Reject | Unmaintained. shadcn `Sheet` covers phone drawers. | |

Kept as is: Monaco, xterm, Recharts, TanStack Virtual, sonner, react-router 7.

---

## 10. Red team and blue team

| # | Challenge (red) | Response (blue) | Result |
|---|---|---|---|
| 1 | A derived board cannot represent planned work that has no job yet. | Planned items stay as `task_links` rows. Only execution state is derived. | Kept |
| 2 | Turning jobs into chat-capable sessions overloads the job concept. | Jobs already are agent sessions with state, resume, and events. A second table would duplicate all of that and split the board. `role` is the only addition. | Kept |
| 3 | Retiring chat loses a cheap, low-cost conversation with no worktree. | An Investigation session with `workspace: snapshot` covers it with real tools. Chats are deleted outright (user decision), so there is no second conversation model to keep alive. | Kept. Monitor cost of Investigation sessions vs old chat turns. |
| 4 | Renaming `approvals` to `decisions` risks breaking the runtime. | The rename is one SQLite statement that also rewrites inbound foreign keys. The few direct references (ORM, two FK strings, one raw query, the metrics allowlist) change in the same commit, and the test suite runs against the migrated schema. | Kept |
| 5 | Profiles may become recipes by another name. | A profile has no steps, routes, or bindings, and the schema rejects them. Ordering belongs to Workflows. | Kept |
| 6 | Profiles that reference CohortEX agents hardcode CohortEX. | The profile stores an agent *name*. Availability is checked from the provider's installed agents. CodePlane ships Direct, Review, and Investigation without CohortEX. | Kept |
| 7 | An opaque `phase` string loses the ability to show progress. | The profile declares its ordered phase list for display. CodePlane renders and never interprets it. | Kept |
| 8 | Agents with MCP access can approve their own actions today. | Authorization resolves require human proof (UI cookie plus CSRF) or the operator MCP token (section 5.3). Shipped first (phase 0). | **Changed plan order.** Security fix moved to phase 0. Session-scoped agent tokens dropped as unneeded. |
| 8a | Rejecting agent tokens does not stop an agent that calls the REST API from localhost without one, because localhost and auth-disabled requests count as authenticated. | Authorization resolution requires positive human proof: the UI session cookie plus a CSRF header. An anonymous localhost resolve gets `403`. | **Changed.** Added to phase 0 with a test. |
| 8b | Deriving board state from jobs could drop the guard that stops two dispatchers starting the same task. | `task_links.state` stays as the start claim (`ready` to `starting` compare-and-set). Only display state is derived. | **Changed.** Column kept, double-claim test added. |
| 8c | A coordinator session has no repository, which `ck_jobs_workspace_identity` rejects. | Migration 0102 rebuilds the check with a coordinator branch and adds a partial unique index for one active coordinator per project. | **Changed.** Constraint work added to 0102. |
| 9 | A global inbox across many projects becomes noise. | Group by urgency (authorization first), collapse signals per work item, and snooze signals (not decisions). | Kept |
| 10 | assistant-ui may not fit decisions and artifacts. | Gated spike with an exit to extending `CuratedFeed`. | Gated |
| 11 | Retired routes break existing bookmarks. | Accepted by decision: no backward compatibility. Retired routes render Not Found, under test (section 11). | Accepted |
| 12 | Removing the Standard recipe's context brief may hurt weaker models. | Freehand shows lower-tier models favor first-party harnesses. Direct uses the provider's own harness. The Standard definition stays as an ordinary Workflow a user can pick. | Kept. Track success rate by profile in Insights. |
| 13 | One coordinator per project is too restrictive. | It prevents two Foremen from competing for the same work items. Leads are child sessions, not second coordinators. | Kept |
| 14 | Dropping CohortEX heartbeats loses liveness detection. | CodePlane observes the agent process and session directly, which is stronger than a self-reported beat. | Kept when hosted. Standalone keeps beats. |
| 15 | Moving project and repository pages into filters hides per-repository cost. | Insights takes the same `?repo=` filter, and cost by repository is a grouping option. | Kept |
| 16 | A full frontend rewrite stalls delivery. | Phases ship view by view. Each phase deletes the screens and endpoints it replaces in the same change, so old and new never run side by side. | Kept |
| 17 | Hosting Factory in CodePlane needs a methodology change. | It does not. Factory asks its host for a decision channel and a wake. CodePlane provides `codeplane_decision.request` and `codeplane_session.hold`, and the profile adds no gates of its own. | Kept |
| 18 | The PR attention signal and the hold wake have no data source, because CodePlane can create a PR but not read one. | `PlatformAdapter.pr_status` on the adapters that already exist, polled for jobs with open PRs. | **Changed.** Added to P1. |
| 19 | Polling every open PR every two minutes with sequential `gh` calls stalls on many PRs and takes the write lock for nothing. | At most 4 reads at once, a write only when state, checks or review changed, per-job backoff (1, 2, 4 ... 32 cycles) when `gh` cannot answer, and no polling for platforms without `pr_status`. A missing state is unknown, never `OPEN`. | **Changed.** |

### 10.1 Design forks taken in the implementation

These are choices the implementation made where a reasonable alternative exists.

| Fork | Taken | Why | Cost accepted |
|---|---|---|---|
| Card click | Opens the inspector beside the board. The full session stays one click away. | The board keeps its scroll and filters, which matters most on a phone. The job card itself is unchanged. | One extra click to reach the full page from a card. |
| Server state | TanStack Query for new projections (work, inbox, profiles, task links). The existing Zustand job store and SSE dispatcher stay. | Rewriting the job store risks the job card, CuratedFeed and StoryTOC, which are off limits. SSE events invalidate the Query keys. | Two stores side by side until jobs move to Query. |
| Coordinator failures | A failed coordinator appears in the inbox failed list like any job. | A dead Foreman is something the user must act on. | It is listed even though it owns no change. |
| Profile or workflow | A launch takes one or the other. The API returns `422` when both are sent. | A workflow fixes the step order, which a profile deliberately does not. Mixing them gives two owners of the sequence. | No profile limits on workflow runs yet. |
| Manual recovery | A job whose profile says `recovery: manual` is failed at startup with a recovery reason and shows in the inbox with Resume. | Failing is the existing terminal state the inbox already reads, so no new state machine branch. | It reads as a failure rather than "paused". |
| Default profile missing | Job creation returns `422 Unknown execution profile 'direct'`. | Startup always seeds the built-ins. Falling back to no profile would hide a broken install. | Harnesses that skip startup must seed profiles. |

---

## 11. Routes

There is no backward compatibility. Retired routes are not redirected, they render Not Found. Old
bookmarks to removed screens stop working by design.

**Live routes.** Global and project scopes compose the same screens.

| Global | Project scope |
|---|---|
| `/` (board) | `/projects/id/:p/board`, `/projects/id/:p/board/task/:t` |
| `/inbox` | `/projects/id/:p/inbox` |
| `/agents`, `/agents/:jobId` | `/projects/id/:p/agents`, `/projects/id/:p/agents/:jobId` |
| `/history` | `/projects/id/:p/history` |
| `/analytics` | `/projects/id/:p/analytics` |
| `/projects` | `/projects/id/:p` opens the project board and keeps its query string |
| `/settings`, `/settings/profiles` | `/projects/id/:p/settings`, `/projects/id/:p/repos/:r/settings` |

Every scoped view accepts `?repo=`. Unscoped routes: `/jobs/new`, `/jobs/:jobId`,
`/workflows/:definitionId?`, `/shared/:token`.

**Retired with no redirect:** `/chats/*`, `/projects/id/:p/chats/*`, `/recipes/*`,
`/projects/:repoPath/*`, `/projects/id/:p/repos/:r/jobs`, `/projects/id/:p/repos/:r/cost`.
Repository job and cost views are the project history and analytics views with `?repo=`.

---

## 12. What gets deleted, consolidated, or replaced

**Deleted in the phase that replaces it:**

- P1: `task_links.state` writes for post-start values (`running`, `completed`, `failed`). The column
  and its pre-start values stay as the start claim.
- P2: `RepoLayout`, `RepoOverview`, `RepoJobs`, `RepoCost`, `RepoSettings` (1,365 total),
  `NavMenuSlideout` (192), `DashboardScreen` (113)
- P3: `KanbanBoard`, `KanbanColumn`, `RepoBoard` (513 total) and `MobileJobList` (150), replaced by
  `WorkBoard`
- P4: `ProjectChats.tsx` (773), `chat_service` write paths, chat REST write endpoints
- P5: `RecipeLaunchPicker` (152), replaced by the profile picker in `LaunchSheet`, plus default-recipe
  resolution (`/api/workflows/resolve-default`) and the generated compatibility graph
  (`backend/services/recipe/compatibility.py`). Existing published revisions stay as ordinary
  Workflows.

**Consolidated:**

- Approvals, recipe gates, board approvals, and CohortEX decisions into `decisions`
- Two boards into `WorkBoard`
- Job detail sidebar, mobile job detail, and the board task panel into `Inspector`
- Server-data slices of the Zustand store into TanStack Query

**Replaced with open-source infrastructure:** sidebar, menus, sheets, dialogs, command palette shell,
tabs, resizable panes, forms (shadcn and Radix), fetch and cache (TanStack Query), URL filter state
(nuqs).

**Kept as CodePlane-specific:** `CuratedFeed` and `ToolRenderers`, `DiffViewer`, the terminal, analytics
charts, `RecipeDefinitionEditor` (now the Workflow editor), and the job runtime.

---

## 13. Delivery plan

```mermaid
flowchart TD
  P0[P0 Authorization: decisions rename, actor columns, human-proof resolve rule on REST and MCP]
  P1[P1 Data layer: TanStack Query, SSE invalidation, /api/work, /api/inbox, pr_status, derived task state]
  P2[P2 Shell: shadcn, scoped routes, switcher, phone tab bar, archived projects]
  P3[P3 Work, Inbox, Inspector components]
  P4[P4 Sessions: conversation surface, role=coordinator, chat retirement]
  P5[P5 Profiles: tables, Direct default, Workflows rename, profile or workflow on launch]
  P6[P6 Host capabilities: codeplane_session incl. hold, decision, report]
  C1[CohortEX: lane-tools CodePlane backend]
  P0 --> P3
  P0 --> P6
  P1 --> P3
  P2 --> P3
  P3 --> P4
  P5 --> P4
  P4 --> P6
  P6 --> C1
```

| Phase | Backend | Frontend | Migration | Exit criteria |
|---|---|---|---|---|
| **P0** | Rename `approvals` to `decisions` and `Approval*` classes to `Decision*`, decision columns, the authorization rule on REST and MCP, human-proof requirement (session cookie plus CSRF) for authorization resolves | Show "approved by" on resolved decisions | 0099 rename, columns, backfill `requested_by` on all rows and `resolved_by` on resolved rows | No code references `approvals`. An agent session gets `403` on resolving an authorization decision. An anonymous localhost request with auth disabled also gets `403`. A UI resolution records `user:<principal>`. |
| **P1** | `GET /api/work`, `GET /api/inbox` projections. `PlatformAdapter.pr_status` on GitHub, Azure DevOps and GitLab, and a poller for jobs with open PRs. Board readers derive post-start state from jobs, `_refresh` stops writing it, and `TaskLinkState` narrows. Double-claim concurrency test on `claim_ready`. | QueryClient, SSE-to-Query bridge, migrate job list and job detail reads | 0100 maps post-start `task_links.state` rows to `starting` | The existing boards render from Query with no regressions. Reconnect resyncs once. Two concurrent starts of one task create one job. A failing check on an open PR appears in the inbox. |
| **P2** | `projects.archived_at` | `AppShell`, `ProjectSwitcher`, scoped routes, command palette on cmdk, phone tab bar. Deletes the section 12 P2 files. | 0101 `archived_at` | Retired routes in section 11 render Not Found, under test. Switching project keeps the view and filters. |
| **P3** | none | `WorkBoard`, `WorkCard`, `FilterBar`, `AttentionInbox`, `DecisionCard`, `Inspector`. Deletes the section 12 P3 files. | none | Global and project boards are one component. Journeys 1, 2, 7, and 10 pass on desktop and phone. |
| **P4** | `jobs.role`, workspace check rebuilt with a coordinator branch, one active coordinator per project (partial unique index). Chat tables, endpoints and UI deleted. | `AgentConversation`, Agents view, assistant-ui spike decision. Deletes `ProjectChats`. | 0100 `role`, check rebuild, partial index, drop `chats`, `chat_messages` and `jobs.chat_id` | Journeys 5 and 9 pass. No route can create a chat. A second concurrent coordinator start returns the existing one. |
| **P5** | Profile tables, built-ins, `profile_revision_id` on jobs. `JobCreateRequest.recipe` replaced by `profile_revision_id` or `workflow`. Direct profile's optional in-session `plan_review`. | `LaunchSheet` with profiles, Workflows under Advanced. Deletes `RecipeLaunchPicker`. | 0103 profiles. Jobs pinned to a recipe revision stay pinned. | Journeys 3 and 4 pass. In-flight recipe runs complete unchanged. |
| **P6** | Three MCP host capability tools including `codeplane_session.hold`, the host note naming the decision channel, idempotent reports and decision requests, dependency-gated spawn | Phase display on cards, delegated work tree | none | A test agent spawns two independent sessions and one dependent session, requests a decision, and reads it back. The dependent starts only after the prerequisite satisfies its rule (`pr_created` or `merged` by default, `merged` when requested). `hold` returns within 2s of a resolved decision, a user message, or a PR check change. |
| **C1** | (CohortEX) lane-tools CodePlane backend, docs | none | none | Foreman and Factory run hosted with no dashboard process. The same agents run standalone with the dashboard. |

Active executions are safe in every phase. Running jobs keep their pinned recipe revision and adapter
session, and no phase changes the job state machine. 0099 renames one table (SQLite rewrites the
inbound foreign keys) and adds columns. 0100 rewrites post-start `task_links.state` values to
`starting`, which loses nothing because every such row has an attached job that carries the real
state. 0102 rebuilds one check constraint in batch mode. No migration drops a column or table. Each
has a down-migration (0100's restores the post-start value from the attached job), and the release
that applies them backs up `~/.codeplane/data.db` first.

---

## 14. Acceptance journeys

Each journey must pass at 1440x900 and 390x844 against a database seeded with at least 3 projects, 12
work items in every column, 4 open decisions of different kinds, 1 coordinator with 3 children, and 1
interrupted session.

| # | Journey | Pass when |
|---|---|---|
| 1 | Monitor all active work | `/all/work` shows every project's items with project chips and per-column counts. A running item's phase and cost update live without a reload. |
| 2 | Switch projects without losing context | From `/p/A/inbox?repo=x&q=fix`, switching to B lands on `/p/B/inbox?q=fix` (the repo filter drops because it is not in B). Back returns to A with the same scroll. |
| 3 | Launch a simple coding task | From a project scope: + → type → Start. Project and repo are prefilled. The profile is Direct. No recipe is chosen. The new card appears in Running within one SSE event. |
| 4 | Launch a Factory session | Choosing the Factory profile is visible only when the agent is installed. The launch pins a profile revision. The session posts its sizing line in the conversation. A Brief or Spec run puts one `plan_review` decision in the inbox, bound to the brief's SHA-256 or the spec revision. A Direct run raises no decision and its card goes straight to Implement. |
| 5 | Interact with a project Foreman | Agents shows the coordinator conversation and its children. A message to Foreman produces a spawned child with `parent_job_id` set and a brief that contains artifact references. |
| 6 | Coordinate multiple independent changes | Two children run in parallel. A third declared `after` the first with `on: merged` shows "blocked by" until the first's PR merges, then starts with no user action. |
| 7 | Find and resolve outstanding decisions | The inbox lists every open decision across projects, sorted authorization first. Approve takes 2 interactions. The row shows "answered", then "applied" after the agent acknowledges. The resolution records the user principal. |
| 8 | Review specifications and pull requests | A `plan_review` decision opens the bound brief text or spec site in the inspector with Approve and Request changes, and the held Factory session resumes within 2s of the answer. A PR attention signal (failed check, unanswered thread, base ahead) opens Changes and Checks tabs without leaving the inbox. |
| 9 | Recover interrupted sessions | After a server restart, interrupted sessions appear in the inbox with Resume. Resume continues the same session with the same profile revision. A profile with `recovery: manual` is not resumed automatically. |
| 10 | Inspect execution details, artifacts, diffs, and costs | From a card, the inspector shows Conversation, Changes (Monaco diff), Checks, and Cost tabs. Closing it restores the board state. |
| 11 | All of the above on a phone | Every journey completes at 390x844 with no horizontal scroll, touch targets of at least 44px, and the inspector as a full-screen sheet. |
| 12 | Security | A hosted agent session cannot resolve an authorization decision over REST or MCP. An anonymous localhost request with auth disabled cannot resolve an authorization decision. |
| 13 | Preservation | Live routes in section 11 resolve and retired routes render Not Found. Historic decisions show `legacy:unknown`. Chats and their data are deleted. In-flight workflow runs finish. |

---

## Appendix A. Orchestration evidence

| Source | Finding used |
|---|---|
| Freehand (arXiv 2612.02442) | A minimal model-directed harness averaged +5.1pp with about 45% lower cost for frontier models. Lower-tier models did better with first-party harnesses. |
| Cognition, "Don't Build Multi-Agents" | Context fragmentation across agents is the main failure. Prefer one continuous thread with shared context. |
| Anthropic, multi-agent research system | About +90% on breadth-first research at roughly 15x tokens. Good for independent exploration, not a single change. |
| MAST failure taxonomy | Many multi-agent failures come from specification, inter-agent misalignment, and weak verification. |
| Agentless | A fixed pipeline can be competitive on narrow, well-specified tasks. |
| Handoff Debt (EMNLP 2026) | Context-bearing handoffs reduced repeated events by 20-59%. |
| Semantic Context Handoff | Structured handoff context raised success from 80% to 86.9%. |
| SWE-Review | Diagnostic feedback resolved 21% of issues, versus 8% for verdict-only feedback. |
| Specialist reviewer studies | Panels of specialist reviewers did not beat a single strong judge. |
| Agentic rubrics, SWE-Verifier | Executable or rubric-based verification improves candidate selection (about +3.5). |

## Appendix B. Library facts

| Library | Version and license | Compatibility notes |
|---|---|---|
| shadcn/ui | copy-in, MIT | Tailwind 3 and React 18 supported. Built on Radix. |
| TanStack Query | v5, MIT | React 18 supported |
| TanStack Table | v8 stable, v9 latest, MIT | Headless |
| assistant-ui | 0.15.40 published, MIT | ExternalStoreRuntime for custom backends |
| React Flow (`@xyflow/react`) | 13, MIT | Touch supported. Needs a list fallback on phones. |
| dnd-kit | MIT | Touch and keyboard sensors |
| Kibo UI | MIT | Kanban and Gantt declare React 19.2. Gantt is mouse-only. |
| Mantine | v9, MIT | Requires React 19.2 |
| nuqs | MIT | react-router adapter available |
| Vaul | MIT | Archived and unmaintained |

## Appendix C. Screens reviewed

Desktop and phone screenshots of `/`, `/projects`, `/projects/id/:id`, `/projects/id/:id/board`,
`/projects/id/:id/chats`, `/projects/id/:id/settings`, `/chats`, `/jobs/new`, `/jobs/:id`, `/recipes`,
`/history`, `/analytics`, `/settings`, and the phone navigation menu. The screenshots were captured from
the running dev server and are kept outside the repository with the session artifacts.
