/**
 * The backend client: one class per service in `types.ts`, each speaking the
 * endpoints from spec §57.
 */

import type {
  CreateSearchInput,
  CreateSearchResponse,
  DashboardData,
  DashboardService,
  HealthStatus,
  Lead,
  LeadFilters,
  LeadService,
  OutreachMessage,
  OutreachTemplate,
  TemplateInput,
  TemplateService,
  TemplateText,
  OutreachDraftRequest,
  SentOutreachInput,
  Paginated,
  Platform,
  RejectedList,
  RejectionReason,
  Search,
  SearchCriteria,
  ParseBriefInput,
  ParsedBrief,
  SearchEstimate,
  SearchService,
  SearchSummary,
  SourcesReport,
  UpdateLeadInput,
  WorkspaceService,
} from "@/services/types";
import { request } from "./http";

function leadQuery(filters: LeadFilters = {}) {
  return {
    search_id: filters.searchId,
    q: filters.query,
    min_score: filters.minScore,
    country: filters.countries,
    platform: filters.platforms,
    signal: filters.signals,
    status: filters.statuses,
    has_email: filters.hasEmail,
    has_social: filters.hasSocial,
    saved: filters.savedOnly,
    include_archived: filters.includeArchived,
    people: filters.people,
    only_new: filters.onlyNew,
    sort: filters.sort,
    page: filters.page,
    page_size: filters.pageSize,
  };
}

export class ApiSearchService implements SearchService {
  list() {
    return request<SearchSummary[]>("/searches");
  }

  get(id: string) {
    return request<Search>(`/searches/${id}`);
  }

  parse(input: ParseBriefInput) {
    return request<ParsedBrief>("/searches/parse", { method: "POST", body: input });
  }

  estimate(criteria: SearchCriteria) {
    return request<SearchEstimate>("/searches/estimate", {
      method: "POST",
      body: { criteria },
    });
  }

  create(input: CreateSearchInput, idempotencyKey?: string) {
    return request<CreateSearchResponse>("/searches", {
      method: "POST",
      body: input,
      headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined,
    });
  }

  cancel(id: string) {
    return request<Search>(`/searches/${id}/cancel`, { method: "POST" });
  }

  leads(id: string, filters: LeadFilters = {}) {
    return request<Paginated<Lead>>(`/searches/${id}/leads`, { query: leadQuery(filters) });
  }

  rejected(id: string, reason?: RejectionReason) {
    return request<RejectedList>(`/searches/${id}/rejected`, { query: { reason } });
  }
}

export class ApiLeadService implements LeadService {
  list(filters: LeadFilters = {}) {
    return request<Paginated<Lead>>("/leads", { query: leadQuery(filters) });
  }

  get(id: string) {
    return request<Lead>(`/leads/${id}`);
  }

  update(id: string, input: UpdateLeadInput) {
    return request<Lead>(`/leads/${id}`, { method: "PATCH", body: input });
  }

  addNote(id: string, body: string) {
    return request<Lead>(`/leads/${id}/notes`, { method: "POST", body: { body } });
  }

  generateOutreach(id: string, requestBody: OutreachDraftRequest) {
    return request<OutreachMessage>(`/leads/${id}/outreach`, {
      method: "POST",
      body: requestBody,
    });
  }

  recordSentOutreach(id: string, input: SentOutreachInput) {
    return request<Lead>(`/leads/${id}/outreach/sent`, { method: "POST", body: input });
  }

  templatize(id: string, text: TemplateText) {
    return request<TemplateText>(`/leads/${id}/outreach/template`, { method: "POST", body: text });
  }

  facets() {
    return request<{ countries: string[]; platforms: Platform[] }>("/leads/facets");
  }
}

export class ApiTemplateService implements TemplateService {
  list() {
    return request<OutreachTemplate[]>("/outreach-templates");
  }

  create(input: TemplateInput) {
    return request<OutreachTemplate>("/outreach-templates", { method: "POST", body: input });
  }

  update(id: string, input: Partial<TemplateInput>) {
    return request<OutreachTemplate>(`/outreach-templates/${id}`, { method: "PATCH", body: input });
  }

  remove(id: string) {
    return request<void>(`/outreach-templates/${id}`, { method: "DELETE" });
  }
}

export class ApiDashboardService implements DashboardService {
  get() {
    return request<DashboardData>("/dashboard");
  }
}

export class ApiWorkspaceService implements WorkspaceService {
  health() {
    return request<HealthStatus>("/health");
  }

  sources() {
    return request<SourcesReport>("/sources");
  }
}
