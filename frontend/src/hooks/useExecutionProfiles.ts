import { useQuery } from "@tanstack/react-query";
import { fetchExecutionProfiles } from "../api/client";
import { PROFILES_QUERY_KEY } from "../lib/queryKeys";

export function useExecutionProfiles() {
  return useQuery({
    queryKey: PROFILES_QUERY_KEY,
    queryFn: async () => (await fetchExecutionProfiles()).items,
  });
}
