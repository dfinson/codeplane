import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  approveCatalogItem,
  createCatalogSource,
  decideCatalogHook,
  deleteCatalogSource,
  fetchAvailableMarketplaces,
  fetchCatalogItem,
  fetchCatalogItems,
  fetchCatalogSettings,
  fetchCatalogSources,
  fetchProjectCatalog,
  installCatalogItem,
  revokeCatalogItem,
  setProjectCatalogItem,
  syncCatalogSource,
  uninstallCatalogItem,
  updateCatalogSettings,
  updateCatalogSource,
} from "../api/client";
import type { CatalogItem, CatalogSourceKind, CreateCatalogSourceRequest, UpdateCatalogSourceRequest } from "../api/types";
import { CATALOG_QUERY_KEY } from "../lib/queryKeys";

export function useCatalogSettings() {
  return useQuery({ queryKey: [...CATALOG_QUERY_KEY, "settings"], queryFn: fetchCatalogSettings });
}

export function useCatalogSources() {
  return useQuery({ queryKey: [...CATALOG_QUERY_KEY, "sources"], queryFn: async () => (await fetchCatalogSources()).items });
}

export function useCatalogItems() {
  return useQuery({ queryKey: [...CATALOG_QUERY_KEY, "items"], queryFn: async () => (await fetchCatalogItems()).items });
}

/** One item, including the file diff when it changed since approval (the list omits it). */
export function useCatalogItem(id: string, enabled = true) {
  return useQuery({ queryKey: [...CATALOG_QUERY_KEY, "item", id], queryFn: () => fetchCatalogItem(id), enabled });
}

export function useAvailableMarketplaces(kind: CatalogSourceKind | null) {
  return useQuery({
    queryKey: [...CATALOG_QUERY_KEY, "marketplaces", kind],
    queryFn: async () => (await fetchAvailableMarketplaces(kind as CatalogSourceKind)).items,
    enabled: kind === "copilot_marketplace" || kind === "claude_marketplace",
  });
}

export function useProjectCatalog(projectId: string | null) {
  return useQuery({
    queryKey: [...CATALOG_QUERY_KEY, "project", projectId],
    queryFn: async () => (await fetchProjectCatalog(projectId as string)).items,
    enabled: Boolean(projectId),
  });
}

/** Any catalog write can change trust, hooks or items elsewhere, so refresh the whole catalog. */
function useCatalogMutation<TArgs, TResult>(fn: (args: TArgs) => Promise<TResult>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSettled: () => queryClient.invalidateQueries({ queryKey: CATALOG_QUERY_KEY }),
  });
}

export const useUpdateCatalogSettings = () =>
  useCatalogMutation((enforceAllowlist: boolean) => updateCatalogSettings({ enforceAllowlist }));
export const useCreateCatalogSource = () =>
  useCatalogMutation((body: CreateCatalogSourceRequest) => createCatalogSource(body));
export const useUpdateCatalogSource = () =>
  useCatalogMutation(({ id, body }: { id: string; body: UpdateCatalogSourceRequest }) => updateCatalogSource(id, body));
export const useDeleteCatalogSource = () => useCatalogMutation((id: string) => deleteCatalogSource(id));
export const useSyncCatalogSource = () => useCatalogMutation((id: string) => syncCatalogSource(id));
export const useInstallCatalogItem = () =>
  useCatalogMutation(({ id, install }: { id: string; install: boolean }) => (install ? installCatalogItem(id) : uninstallCatalogItem(id)));
export const useApproveCatalogItem = () =>
  useCatalogMutation(({ id, contentSha }: { id: string; contentSha: string | null }) =>
    contentSha ? approveCatalogItem(id, contentSha) : revokeCatalogItem(id));
export const useDecideCatalogHook = () =>
  useCatalogMutation(
    ({ itemId, hookKey, allow, contentSha }: { itemId: string; hookKey: string; allow: boolean; contentSha: string }) =>
      decideCatalogHook(itemId, hookKey, allow, contentSha),
  );
export const useSetProjectCatalogItem = () =>
  useCatalogMutation(({ projectId, itemId, enabled }: { projectId: string; itemId: string; enabled: boolean }) =>
    setProjectCatalogItem(projectId, itemId, enabled));

/** Items that need a decision before sessions can use them, or that carry hooks waiting for one. */
export function catalogAttention(items: CatalogItem[] | undefined): CatalogItem[] {
  return (items ?? []).filter(
    (item) => item.trust === "unapproved" || item.trust === "changed" || pendingHooks(item).length > 0,
  );
}

export function pendingHooks(item: CatalogItem) {
  return item.contentSha ? item.hooks.filter((h) => h.decision === "pending") : [];
}
