import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../api/client";
import type { IgnorePatterns } from "../../../api/spaceSettings";

export function useIgnorePatterns(spaceId: string) {
  const queryClient = useQueryClient();
  const queryKey = ["ignorePatterns", spaceId];
  const query = useQuery({ queryKey, queryFn: () => api.getIgnorePatterns(spaceId) });
  return {
    patterns: query.data,
    loadError: query.error,
    setPatterns: (patterns: IgnorePatterns) => queryClient.setQueryData(queryKey, patterns),
  };
}
