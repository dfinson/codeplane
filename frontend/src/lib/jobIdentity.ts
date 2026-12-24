import type { JobSummary } from "../store";
import type { ProjectResponse } from "../api/types";
import { pathBasename } from "./paths";

/** How a job is named in lists: by its Project, with the repository only when the Project has several. */
export interface JobIdentity {
  project: string | null;
  repo: string | null;
}

export type JobIdentityOf = (job: JobSummary) => JobIdentity;

export function jobIdentityResolver(projects: readonly ProjectResponse[] | undefined): JobIdentityOf {
  const byId = new Map(projects?.map((p) => [p.id, p]));
  return (job) => {
    const repoName = job.repo ? pathBasename(job.repo) || job.repo : null;
    const project = job.projectId ? byId.get(job.projectId) : undefined;
    if (!project) return { project: null, repo: repoName };
    return { project: project.name, repo: project.repoPaths.length > 1 ? repoName : null };
  };
}
