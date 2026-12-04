"use client";

/**
 * Data access for every screen. Components use these hooks only - no component
 * imports a service or a fixture directly, which is what makes the Phase 2
 * swap a configuration change instead of a refactor.
 */

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryOptions,
} from "@tanstack/react-query";
import { isSearchRunning } from "@/lib/domain";
import { services } from "@/services";
import type {
  CreateSearchInput,
  Lead,
  LeadFilters,
  OutreachDraftRequest,
  Paginated,
  ParseBriefInput,
  RejectedList,
  RejectionReason,
  Search,
  SearchCriteria,
  SearchSummary,
  SentOutreachInput,
  TemplateInput,
  TemplateText,
  UpdateLeadInput,
} from "@/services/types";

export const queryKeys = {
  templates: ["outreach-templates"] as const,
  health: ["health"] as const,
  sources: ["sources"] as const,
  dashboard: ["dashboard"] as const,
  searches: ["searches"] as const,
  search: (id: string) => ["search", id] as const,
  estimate: (criteria: SearchCriteria) => ["searches", "estimate", criteria] as const,
  searchLeads: (id: string, filters?: LeadFilters) => ["search", id, "leads", filters ?? {}] as const,
  searchRejected: (id: string, reason?: RejectionReason) =>
    ["search", id, "rejected", reason ?? "all"] as const,
  leads: (filters?: LeadFilters) => ["leads", filters ?? {}] as const,
  lead: (id: string) => ["lead", id] as const,
  facets: ["leads", "facets"] as const,
};

/**
 * Liveness of whatever is answering. In API mode this is the difference between
 * "no leads yet" and "the backend is not running", which the UI has to be able
 * to tell the user.
 */
export function useBackendHealth() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: () => services.workspace.health(),
    refetchInterval: 20_000,
    staleTime: 10_000,
    retry: false,
  });
}

/**
 * Which sources the backend has managed to read. Not polled: it changes when a
 * search runs, not by the second.
 */
export function useSourceReport() {
  return useQuery({
    queryKey: queryKeys.sources,
    queryFn: () => services.workspace.sources(),
    staleTime: 60_000,
    retry: false,
  });
}

export function useDashboard() {
  return useQuery({
    queryKey: queryKeys.dashboard,
    queryFn: () => services.dashboard.get(),
  });
}

export function useSearches() {
  return useQuery<SearchSummary[]>({
    queryKey: queryKeys.searches,
    queryFn: () => services.searches.list(),
    // A running search keeps the history list moving.
    refetchInterval: (query) =>
      query.state.data?.some((search) => isSearchRunning(search.status)) ? 2500 : false,
  });
}

/**
 * Polls while the search is running (spec §43: 2–3s).
 */
export function useSearch(id: string, options?: Partial<UseQueryOptions<Search>>) {
  return useQuery<Search>({
    queryKey: queryKeys.search(id),
    queryFn: () => services.searches.get(id),
    refetchInterval: (query) =>
      query.state.data && isSearchRunning(query.state.data.status) ? 700 : false,
    staleTime: 0,
    ...options,
  });
}

export function useSearchLeads(id: string, filters: LeadFilters = {}, enabled = true) {
  return useQuery<Paginated<Lead>>({
    queryKey: queryKeys.searchLeads(id, filters),
    queryFn: () => services.searches.leads(id, filters),
    enabled,
  });
}

/**
 * The candidates this search turned away. Fetched only when the client opens the
 * list: it is a diagnostic, and it costs a query nobody asked for otherwise.
 */
export function useSearchRejected(id: string, reason?: RejectionReason, enabled = true) {
  return useQuery<RejectedList>({
    queryKey: queryKeys.searchRejected(id, reason),
    queryFn: () => services.searches.rejected(id, reason),
    enabled,
  });
}

export function useLeads(filters: LeadFilters = {}) {
  return useQuery<Paginated<Lead>>({
    queryKey: queryKeys.leads(filters),
    queryFn: () => services.leads.list(filters),
  });
}

export function useLead(id: string) {
  return useQuery<Lead>({
    queryKey: queryKeys.lead(id),
    queryFn: () => services.leads.get(id),
  });
}

export function useLeadFacets() {
  return useQuery({
    queryKey: queryKeys.facets,
    queryFn: () => services.leads.facets(),
    staleTime: 5 * 60_000,
  });
}

/**
 * What this search would cost, asked while the wizard is being filled in.
 *
 * Debounced by the criteria themselves: the key is the criteria, so typing a new
 * keyword asks once and every later render of the same criteria is a cache hit.
 * Nothing is created and nothing is spent by asking.
 */
export function useSearchEstimate(criteria: SearchCriteria, enabled = true) {
  return useQuery({
    queryKey: queryKeys.estimate(criteria),
    queryFn: () => services.searches.estimate(criteria),
    enabled,
    staleTime: 60_000,
    retry: false,
  });
}

/** Read a free-text brief into criteria. Nothing is created or searched. */
export function useParseBrief() {
  return useMutation({
    mutationFn: (input: ParseBriefInput) => services.searches.parse(input),
  });
}

export function useCreateSearch() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ idempotencyKey, ...input }: CreateSearchInput & { idempotencyKey?: string }) =>
      services.searches.create(input, idempotencyKey),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.searches });
      queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
    },
  });
}

export function useCancelSearch() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => services.searches.cancel(id),
    onSuccess: (search) => {
      queryClient.setQueryData(queryKeys.search(search.id), search);
      queryClient.invalidateQueries({ queryKey: queryKeys.searches });
    },
  });
}

export function useUpdateLead() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, input }: { id: string; input: UpdateLeadInput }) =>
      services.leads.update(id, input),
    onSuccess: (lead) => {
      queryClient.setQueryData(queryKeys.lead(lead.id), lead);
      invalidateLeadCollections(queryClient);
    },
  });
}

export function useAddLeadNote() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: string }) => services.leads.addNote(id, body),
    onSuccess: (lead) => {
      queryClient.setQueryData(queryKeys.lead(lead.id), lead);
      invalidateLeadCollections(queryClient);
    },
  });
}

export function useGenerateOutreach(leadId: string) {
  return useMutation({
    mutationFn: (request: OutreachDraftRequest) => services.leads.generateOutreach(leadId, request),
  });
}

/** The user sent the message themselves; keep it and mark the lead contacted. */
export function useRecordSentOutreach(leadId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: SentOutreachInput) => services.leads.recordSentOutreach(leadId, input),
    onSuccess: (lead) => {
      queryClient.setQueryData(queryKeys.lead(lead.id), lead);
      invalidateLeadCollections(queryClient);
    },
  });
}

/* ---------------------------------------------------------------- templates */

export function useTemplates() {
  return useQuery({ queryKey: queryKeys.templates, queryFn: () => services.templates.list() });
}

export function useCreateTemplate() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: TemplateInput) => services.templates.create(input),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.templates }),
  });
}

export function useUpdateTemplate() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, input }: { id: string; input: Partial<TemplateInput> }) =>
      services.templates.update(id, input),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.templates }),
  });
}

export function useDeleteTemplate() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => services.templates.remove(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.templates }),
  });
}

/** A message to this lead with their details made placeholders - not saved. */
export function useTemplatize(leadId: string) {
  return useMutation({
    mutationFn: (text: TemplateText) => services.leads.templatize(leadId, text),
  });
}

function invalidateLeadCollections(queryClient: ReturnType<typeof useQueryClient>) {
  queryClient.invalidateQueries({ queryKey: ["leads"] });
  queryClient.invalidateQueries({ queryKey: ["search"] });
  queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
}
