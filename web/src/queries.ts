// React Query hooks for Unpack's session observability dashboard.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  collateKiroSession,
  fetchKiroRepoDetail,
  fetchKiroRepos,
  fetchKiroSessionDetail,
  refreshKiroRepo,
  synthesizeKiroRepo,
  updateKiroSuggestionStatus,
  type KiroSuggestionStatus,
} from "./api";

export const useKiroRepos = () =>
  useQuery({ queryKey: ["kiro-repos"], queryFn: fetchKiroRepos });

export const useKiroRepoDetail = (owner: string | null, name: string | null) =>
  useQuery({
    queryKey: ["kiro-repo", owner, name],
    queryFn: () => fetchKiroRepoDetail(owner as string, name as string),
    enabled: Boolean(owner && name),
  });

export const useKiroSessionDetail = (sessionRef: string | number | null) =>
  useQuery({
    queryKey: ["kiro-session", sessionRef],
    queryFn: () => fetchKiroSessionDetail(sessionRef as string | number),
    enabled: sessionRef !== null && sessionRef !== "",
  });

export function useKiroSuggestionStatus(owner: string, name: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, status }: { id: number; status: KiroSuggestionStatus }) =>
      updateKiroSuggestionStatus(id, status),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["kiro-repo", owner, name] });
      void queryClient.invalidateQueries({ queryKey: ["kiro-repos"] });
    },
  });
}

export function useSynthesizeKiroRepo(owner: string, name: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (windowSessions: number = 30) => synthesizeKiroRepo(owner, name, windowSessions),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["kiro-repo", owner, name] });
      void queryClient.invalidateQueries({ queryKey: ["kiro-repos"] });
    },
  });
}

export function useCollateKiroSession(owner: string, name: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (sessionRef: string | number) => collateKiroSession(sessionRef),
    onSuccess: (_data, sessionRef) => {
      void queryClient.invalidateQueries({ queryKey: ["kiro-session", sessionRef] });
      void queryClient.invalidateQueries({ queryKey: ["kiro-repo", owner, name] });
    },
  });
}

export function useRefreshKiroRepo(owner: string, name: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => refreshKiroRepo(owner, name),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["kiro-repo", owner, name] });
      void queryClient.invalidateQueries({ queryKey: ["kiro-repos"] });
    },
  });
}
