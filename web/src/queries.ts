// React Query hooks for the dashboard pages. Governance decisions return the whole inbox, so each one
// replaces the cached inbox instead of refetching it.
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  fetchAnalyses,
  fetchExec,
  fetchGovernance,
  fetchKiroRepoDetail,
  fetchKiroRepos,
  fetchKiroSessionDetail,
  fetchRepoDashboard,
  fetchRepos,
  fetchTeam,
  fetchTeams,
  refreshKiroRepo,
  synthesizeKiroRepo,
  updateKiroSuggestionStatus,
  type GovernanceState,
  type KiroSuggestionStatus,
  type Period,
} from "./api";

const governanceKey = (repo?: string) => ["governance", repo ?? ""] as const;

export const useExec = (period: Period) =>
  useQuery({ queryKey: ["exec", period], queryFn: () => fetchExec(period), placeholderData: keepPreviousData });
export const useRepos = () => useQuery({ queryKey: ["repos"], queryFn: fetchRepos });
export const useRepoDashboard = (repo: string) =>
  useQuery({ queryKey: ["repo-dashboard", repo], queryFn: () => fetchRepoDashboard(repo), enabled: !!repo, placeholderData: keepPreviousData });
export const useAnalyses = (repo?: string) =>
  useQuery({ queryKey: ["analyses", repo ?? ""], queryFn: () => fetchAnalyses(repo), placeholderData: keepPreviousData });
export const useTeams = () => useQuery({ queryKey: ["teams"], queryFn: fetchTeams });
export const useTeam = (id: string) => useQuery({ queryKey: ["team", id], queryFn: () => fetchTeam(id) });
export const useGovernance = (repo?: string) =>
  useQuery({ queryKey: governanceKey(repo), queryFn: () => fetchGovernance(repo), placeholderData: keepPreviousData });

export function useGovernanceAction<A>(run: (arg: A) => Promise<GovernanceState>, repo?: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: run,
    onSuccess: (state) => { queryClient.setQueryData(governanceKey(repo), state); },
  });
}

export const useKiroRepos = () =>
  useQuery({ queryKey: ["kiro-repos"], queryFn: fetchKiroRepos });

export const useKiroRepoDetail = (owner: string, name: string) =>
  useQuery({
    queryKey: ["kiro-repo", owner, name],
    queryFn: () => fetchKiroRepoDetail(owner, name),
    enabled: Boolean(owner && name),
    placeholderData: keepPreviousData,
  });

export const useKiroSessionDetail = (sessionRef: string | number | null) =>
  useQuery({
    queryKey: ["kiro-session", sessionRef],
    queryFn: () => fetchKiroSessionDetail(sessionRef!),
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
