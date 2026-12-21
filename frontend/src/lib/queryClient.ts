import { QueryClient } from "@tanstack/react-query";

// SSE drives freshness for job state, so server reads are not refetched on focus.
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: 1 },
  },
});
