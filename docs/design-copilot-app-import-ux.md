# Bring recent Copilot app work into CodePlane

Status: draft v2 for review. Pairs with the backend import runbook.

## Overview

The last three weeks of work in the Copilot desktop app move into CodePlane once. After the import, that work is simply part of CodePlane. Each app project is a CodePlane project. Each app coding session is a CodePlane job, and each app chat is a CodePlane chat. Parent and child sessions keep their relationship. Nothing is labeled, grouped or filtered as imported. The only signs of where a job came from are its dates and its content.

A person continues an imported job the same way as any other job. CodePlane resumes the same Copilot session ID through the SDK, so the agent picks up with its full context. The person has accepted that CodePlane and the Copilot app then share that session's state folder.

```mermaid
flowchart LR
  subgraph App["Copilot app, last 21 days"]
    AP["App projects<br/>promptlings, NexusWealth, codeplane"]
    AS["Coding sessions<br/>with a repo"]
    AC["Chats<br/>with no repo"]
    AL["Parent and child links"]
  end
  subgraph CP["CodePlane, ordinary records"]
    CPP["Projects, same name and repo"]
    CJ["Jobs, same SDK session ID"]
    CC["Chats"]
    CL["Parent and child jobs"]
  end
  AP --> CPP
  AS --> CJ
  AC --> CC
  AL --> CL
```

The import itself needs no new screens. It runs as an operator command. The investigation found one general wording change worth making: the job panel calls every parent link a "follow-up", although CodePlane already creates parent and child jobs that are not follow-ups. Everything else an imported job needs already works for native jobs.

The reader is asked to judge three things. First, whether the mapping below produces the CodePlane they expect. Second, whether the one wording change is the right size. Third, the open questions near the end.

## Why

The person did this work in the Copilot app and wants to keep working on it in CodePlane without starting over. They asked for the recent work, not every session they have ever run. They asked for a real import, not a read-only archive, and for the result to feel native. That rules out a separate history area, special badges, banners or reduced actions. Imported work must behave like work that CodePlane started.

## What the person sees

### Scope

Sessions active in the last 21 days come across. On 2026-11-27 that was 425 sessions. Older sessions stay in the app.

### Projects

Each of the three app projects becomes a CodePlane project with the same name and the same repository: promptlings (dfinson/promptlings), NexusWealth (fefundinfo-internal/NexusWealth) and codeplane (dfinson/codeplane). If CodePlane already has a project for that repository, the import uses it rather than creating a duplicate. The codeplane repository is the likely case.

Some sessions have a repository but no app project. Most of them point at one of the three repositories above and join that project. Three point at dfinson/traceforge, which has no app project. They go to the CodePlane project for that repository, which the import creates if none exists, because CodePlane jobs always belong to a project with a repository.

### Jobs

Each coding session becomes a job in its project. It keeps its title, its original creation and last activity times, its branch and worktree, its pull request link and its conversation. Its SDK session ID is the app session ID. It is an ordinary managed job, so every action CodePlane offers applies to it: continue, archive, complete, merge, create a pull request, discard.

The job's state follows what happened to the work, using the same rules CodePlane applies to its own jobs:

- Work with changes and no merged pull request is in review. Sending a message resumes the same session in place.
- Work whose pull request merged is completed with a merged resolution.
- Work with an open pull request is in review with a pull request resolution and the pull request link, so sending a message resumes the same session in place. The person chose this over the completed state a native job reaches when it creates a pull request (resolved question 1).
- A session archived in the app is archived in CodePlane. It sits wherever CodePlane puts archived jobs.

### Chats

App chats that have no repository become CodePlane chats. A chat that belonged to a surviving app project goes to that project. A chat with no project, or whose app project was deleted, becomes a chat with no project. Side chats follow the same rule.

A CodePlane chat continues from its saved transcript rather than through an SDK session. That is how every CodePlane chat works, so imported chats continue the same way. A chat can still start a job in the usual way when the person wants code changes.

Workflow and agent sessions are treated by what they touched. If they have a repository they become jobs, otherwise chats.

### Hierarchy

When a child session and its parent both become jobs in the same project, the child's parent job is set. 245 of the recent sessions have such a parent. A few links cannot become parent jobs:

- 11 sessions have a parent that is an app chat, and 10 more have a parent session that had no workspace and may become a chat. Such a job records the chat it came from through the job's chat link (`jobs.chat_id`, added by the data model gap-fix work), the same link a job launched from a CodePlane chat has. It has no parent job. The chat link is set only when the chat has no project or the same project as the job, which is the rule CodePlane enforces for native chats.
- One session has a parent in a different project. CodePlane only shows parents within the same project.
- Five sessions have a parent that no longer exists in the app.

Jobs whose parent is in another project, no longer exists, or is a chat in a different project import as top-level jobs with no parent. Where a parent without a workspace becomes a job in the same project, the parent link is kept. The person accepted this (resolved question 3).

### Continuing an imported job

Continuing is the native flow with nothing added:

1. The person opens the job and sends a message from the composer.
2. If the worktree is gone but the branch exists, CodePlane restores the worktree from the branch. Many app worktrees were removed when the app archived their workspace, so this will be common.
3. CodePlane resumes the same Copilot session ID. The feed shows the existing "SDK Session Resumed" card.
4. If the SDK cannot resume that session, CodePlane starts a new session with a handoff prompt, as it does for any job.
5. If neither the worktree nor the branch exists, the person sees the existing error that the worktree is missing and no branch is available to restore it.

## Decisions

These choices follow from the person's instructions or from how CodePlane already works. They are stated so the reader can overturn any of them.

- Imported jobs are ordinary managed jobs, not observation-only. Observation-only is what hides actions in the job view, so using it would break the native requirement.
- Repo-less chats become CodePlane chats rather than jobs in a placeholder project. CodePlane projects require a repository, and CodePlane chats exist for exactly this kind of conversation.
- Chats continue from their transcript, not by SDK resume. This is the one place the "same session ID" requirement does not reach, because CodePlane chats have no SDK session. Giving them one would be a chat feature change, not an import concern.
- The import reuses an existing CodePlane project for the same repository rather than creating a second one, so jobs do not split across two projects for one repository.
- Jobs keep their original timestamps. They sort and count by date with everything else.
- The import is an operator command with no UI. It runs once, and a native-feeling product does not need a permanent import screen for a one-time move.

## How

### The import

The backend runbook owns the import mechanics: reading the app databases and session event logs, creating projects, jobs, chats and steps, and reporting anything it skipped. From the person's side the contract is:

- One command run by the operator, safe to run again without creating duplicates.
- A summary at the end: projects created or reused, jobs, chats, parent links set, links dropped and sessions skipped with the reason.
- Eight recent sessions are missing from the app's session store. The import uses their event log where one exists and lists the rest as skipped.
- Every event log record is kept in full, whatever its size, including pasted images. None is replaced by a placeholder.

### One general change: call parent links parent and child jobs

Today the job identity panel labels every parent link as a follow-up (frontend\src\components\SessionIdentityPanel.tsx, lines 167 to 177). It shows the heading "Follow-up lineage", the empty text "No parent follow-up.", each child as "Follow-up: title", and the note "These links describe follow-ups, not ownership or cancellation groups."

That wording is already inaccurate for native jobs. CodePlane sets a parent job for follow-ups (backend\services\runtime\resume.py, line 643) and also for jobs that coordinated work spawns from an owning job (backend\services\task_execution_service.py, lines 658 and 714). Imported child sessions are mostly of the second kind.

The change renames the section to describe parent and child jobs: the heading "Parent and child jobs", the labels "Parent job:" and "Child job:", and the empty texts "No parent job." and "No child jobs on this page." It keeps the clarification that these links do not group ownership or cancellation. Behavior, links and placement stay the same. This applies to every job and mentions nothing about imports.

Showing nesting in the job list, board or project pages would make hierarchies easier to browse. It is not needed for this import and is not part of this change.

### Areas that need no change

- Lists, boards, counts and filters. Nothing in the frontend gates on how a job was created, so imported jobs appear and count like any other.
- Job actions. Only observation-only jobs hide actions (frontend\src\components\JobDetailScreen.tsx, lines 539 to 557). Imported jobs are not observation-only.
- The composer. Jobs in review resume in place, and completed, failed or canceled jobs start a follow-up job (frontend\src\components\CuratedFeed.tsx, lines 769 to 805 and 1098 to 1099). Imported jobs get exactly this behavior.
- A missing worktree. The backend restores it from the branch or returns a clear error (backend\services\runtime\resume.py, lines 73 to 101), and the composer shows that error.
- History from before CodePlane. The transcript and steps render from their stored rows, with the original step times. Panels that depend on CodePlane run data show their existing empty state when that data is absent, as they do for any job without it. Validation confirms this rather than assuming it.
- Archived jobs. Imported archived jobs behave like native archived jobs.

## Validation

Each scenario uses imported data on the person's CodePlane instance.

1. Indistinguishable. Open an imported job and a native job side by side in the list, the board and the job view. No label, badge, banner, route or missing action tells them apart. Project and job counts include the imported work.
2. Continue a job in review. Send a message. The feed shows "SDK Session Resumed" and the job's SDK session ID is unchanged. The agent's reply reflects context from the app conversation.
3. Continue with a removed worktree. Pick a job whose app workspace was archived but whose branch exists. Sending a message restores the worktree and resumes the session.
4. Missing branch. Pick or arrange a job with neither worktree nor branch. The person sees the existing missing-worktree error and nothing breaks.
5. Complete and archive. Complete one imported job and archive another through the normal actions. Both behave as they would for a native job.
6. Merged work. A job whose pull request merged shows as completed with a merged resolution and the pull request link.
7. Hierarchy. Open a child job. The identity panel shows its parent job, and the parent shows its children, with the new wording. A native follow-up job shows the same wording.
8. Chats. Open an imported chat in its project, and one with no project. Both show their history, and a new message continues the conversation.
9. Window. A session last active more than 21 days ago is not in CodePlane.
10. Rerun. Running the import a second time creates nothing new. It only appends what sessions that were still active wrote after the previous run.

## Out of scope

- Showing job hierarchies in lists, boards or project pages.
- Any lasting link back to the Copilot app, and any sync after the import.
- Changing how the composer treats completed, failed or canceled jobs.
- Giving CodePlane chats an SDK session.
- Importing sessions older than 21 days.

## Resolved questions

The person answered these on 2026-11-28.

1. Open pull requests. The 27 jobs with an open pull request import in review with a pull request resolution, so a message resumes the same session.
2. Use in both apps. No product change. The person picks one place to continue each session, and continuing stays silent like today.
3. Dropped parent links. The up to 27 sessions whose parent cannot become a parent job import as top-level jobs. Those whose parent is a chat in the same project, or a chat with no project, keep that chat as the chat they came from.
4. Workflow and agent sessions. They are imported. They become jobs when they touched a repository, otherwise chats.
5. Record size. The import has no record size limit. Every record is kept in full.

## What this commits us to

Approving this spec means: run a one-time operator import that turns the last 21 days of Copilot app work into ordinary CodePlane projects, jobs and chats, with the same session IDs, branches, pull request links, timestamps and parent links where CodePlane can represent them. Continuing a job resumes the same Copilot session through the existing flow.

The only product change is the wording of the parent and child section in the job identity panel. That wording applies to every job. No import label, history area, guard or hidden action is added anywhere.

All open questions are resolved. The person approved implementation and an offline rehearsal on a staged copy. Running the import against the live instance needs a separate go-ahead.
