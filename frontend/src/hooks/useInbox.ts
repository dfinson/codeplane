import { useQuery } from "@tanstack/react-query";
import { fetchInbox } from "../api/client";

/** Every inbox query shares this prefix so one invalidation refreshes all scopes. */
export const INBOX_QUERY_KEY = ["inbox"] as const;

/** Attention items for a Project, or for every Project when `projectId` is null. */
export function useInbox(projectId: string | null) {
  return useQuery({
    queryKey: [...INBOX_QUERY_KEY, projectId ?? ""],
    queryFn: async () => (await fetchInbox(projectId ?? undefined)).items,
    // PR checks change upstream without a local event between poller passes.
    refetchInterval: 60_000,
  });
}
