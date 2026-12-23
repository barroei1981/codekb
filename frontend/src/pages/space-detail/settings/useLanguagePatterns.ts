import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../api/client";
import type { LanguagePattern, LanguagePatterns } from "../../../api/spaceSettings";

export function useLanguagePatterns(spaceId: string) {
  const queryClient = useQueryClient();
  const queryKey = ["languagePatterns", spaceId];
  const query = useQuery({ queryKey, queryFn: () => api.getLanguagePatterns(spaceId) });
  return {
    patterns: query.data,
    loadError: query.error,
    setSpacePatterns: (space: LanguagePattern[]) =>
      queryClient.setQueryData<LanguagePatterns>(queryKey, (current) => current && { ...current, space }),
  };
}
