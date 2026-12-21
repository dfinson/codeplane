import { useCallback } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchProjects } from "../api/client";
import type { ProjectResponse } from "../api/types";

export const PROJECTS_QUERY_KEY = ["projects"] as const;

export function useProjects() {
  return useQuery({
    queryKey: PROJECTS_QUERY_KEY,
    queryFn: async () => (await fetchProjects()).items,
  });
}

/** Writes a created or updated Project into the shared list so every scope consumer sees it. */
export function useUpsertProject() {
  const client = useQueryClient();
  return useCallback((project: ProjectResponse) => {
    client.setQueryData<ProjectResponse[]>(PROJECTS_QUERY_KEY, (current = []) =>
      current.some((p) => p.id === project.id)
        ? current.map((p) => (p.id === project.id ? project : p))
        : [...current, project]);
  }, [client]);
}
