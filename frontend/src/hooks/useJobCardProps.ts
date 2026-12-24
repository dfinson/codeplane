import { useMemo } from "react";
import type { JobSummary } from "../store";
import { approvalQuestion, type ApprovalQuestion } from "../lib/policyAction";
import { jobIdentityResolver } from "../lib/jobIdentity";
import { useInbox } from "./useInbox";
import { useOpenJob } from "./useOpenJob";
import { useProjects } from "./useProjects";

/**
 * Card dependencies resolved once per list rather than once per card, so a
 * board of memoized cards does not re-subscribe to routing and projects per card.
 */
export function useJobCardProps() {
  const onOpen = useOpenJob();
  const { data: projects } = useProjects();
  // Shares the shell's inbox query, so cards can name a pending decision
  // even when the session that raised it has not been opened.
  const { data: inbox } = useInbox(null);
  const identityOf = useMemo(() => jobIdentityResolver(projects), [projects]);
  const decisionOf = useMemo(() => {
    const decisions = new Map<string, { title: string; detail: string | null | undefined }>();
    for (const item of inbox ?? []) {
      if (item.kind === "decision" && item.jobId && !decisions.has(item.jobId)) {
        decisions.set(item.jobId, { title: item.title, detail: item.detail });
      }
    }
    const questions = new Map<string, { root: string | null | undefined; question: ApprovalQuestion }>();
    return (job: JobSummary): ApprovalQuestion | undefined => {
      const item = decisions.get(job.id);
      if (!item) return undefined;
      const cached = questions.get(job.id);
      if (cached && cached.root === job.worktreePath) return cached.question;
      const question = approvalQuestion(item.title, item.detail, job.worktreePath);
      questions.set(job.id, { root: job.worktreePath, question });
      return question;
    };
  }, [inbox]);
  return { onOpen, identityOf, decisionOf };
}
