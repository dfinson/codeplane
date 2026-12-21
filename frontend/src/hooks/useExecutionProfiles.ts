import { useQuery } from "@tanstack/react-query";
import { fetchExecutionProfiles } from "../api/client";

export const PROFILES_QUERY_KEY = ["execution-profiles"] as const;

export function useExecutionProfiles() {
  return useQuery({
    queryKey: PROFILES_QUERY_KEY,
    queryFn: async () => (await fetchExecutionProfiles()).items,
  });
}
