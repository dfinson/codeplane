import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  createExecutionProfile,
  deleteExecutionProfile,
  fetchExecutionProfiles,
  updateExecutionProfile,
} from "../api/client";
import type { CreateExecutionProfileRequest, UpdateExecutionProfileRequest } from "../api/types";
import { PROFILES_QUERY_KEY } from "../lib/queryKeys";

export function useExecutionProfiles() {
  return useQuery({
    queryKey: PROFILES_QUERY_KEY,
    queryFn: async () => (await fetchExecutionProfiles()).items,
  });
}

function useInvalidateProfiles() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
}

export function useCreateExecutionProfile() {
  const invalidate = useInvalidateProfiles();
  return useMutation({
    mutationFn: (body: CreateExecutionProfileRequest) => createExecutionProfile(body),
    onSuccess: invalidate,
  });
}

export function useUpdateExecutionProfile() {
  const invalidate = useInvalidateProfiles();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: UpdateExecutionProfileRequest }) => updateExecutionProfile(id, body),
    onSuccess: invalidate,
  });
}

export function useDeleteExecutionProfile() {
  const invalidate = useInvalidateProfiles();
  return useMutation({
    mutationFn: (id: string) => deleteExecutionProfile(id),
    onSuccess: invalidate,
  });
}
