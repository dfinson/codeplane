/** Shared TanStack Query key prefixes, so the store and hooks invalidate the same caches. */

/** Every inbox query shares this prefix so one invalidation refreshes all scopes. */
export const INBOX_QUERY_KEY = ["inbox"] as const;
export const PROJECTS_QUERY_KEY = ["projects"] as const;
export const PROFILES_QUERY_KEY = ["execution-profiles"] as const;
export const PLANNED_QUERY_KEY = ["task-links", "open"] as const;
