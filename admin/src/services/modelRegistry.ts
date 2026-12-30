import { apiRequest } from './http';

export type JsonObject = Record<string, any>;

export interface ModelCapabilityBinding {
  code?: string;
  protocol?: string;
  upstreamModel?: string;
  apiSuffix?: string;
  apiVersion?: string;
  taskQuerySuffix?: string;
  defaultBinding?: boolean;
  enabled?: boolean;
  capability?: JsonObject;
  presentation?: JsonObject;
  fixedParameters?: JsonObject;
  parameterMapping?: JsonObject;
  mappings?: JsonObject[];
  [key: string]: any;
}

export interface ModelCapabilityDefinition {
  code?: string;
  label?: string;
  generateMode?: string;
  enabled?: boolean;
  defaultCapability?: boolean;
  evidenceStatus?: string;
  sourceUrls?: string[];
  parameters?: JsonObject[];
  rules?: JsonObject[];
  presentation?: JsonObject;
  bindings?: ModelCapabilityBinding[];
  [key: string]: any;
}

export interface ModelEntry {
  provider: string;
  model_name: string;
  route_key: string;
  vendor?: string | null;
  display_name?: string | null;
  modality?: string | null;
  task?: string | null;
  harness_product?: string | null;
  status?: string;
  priority?: number;
  availability?: string;
  region?: string;
  version?: string;
  capabilities?: JsonObject;
  price?: JsonObject;
  rate_limit?: JsonObject;
  upstream?: JsonObject | null;
  capability_definitions?: ModelCapabilityDefinition[];
  [key: string]: any;
}

export interface ModelRegistrySummary {
  route_key: string;
  provider: string;
  vendor: string | null;
  model_name: string;
  display_name: string | null;
  modality: string | null;
  task: string | null;
  status: string;
  enabled: boolean;
  revision: number;
  source: string;
  capability_count: number;
  updated_by: string | null;
  updated_at: string | null;
}

export interface ModelRegistryListQuery {
  keyword?: string;
  vendor?: string;
  provider?: string;
  modality?: string;
  status?: string;
  page?: number;
  page_size?: number;
}

export interface ModelRegistryListResponse {
  items: ModelRegistrySummary[];
  count: number;
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

export interface ModelRegistryDetailResponse {
  model: ModelEntry;
  route_key: string;
  revision: number;
  source: string;
  enabled: boolean;
  overridden: boolean;
  created_by: string | null;
  updated_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ModelRegistryValidationIssue {
  path: string;
  message: string;
  code: string;
}

export interface ModelRegistryValidationResponse {
  valid: boolean;
  mode: string;
  normalized?: ModelEntry | null;
  errors?: ModelRegistryValidationIssue[];
  warnings?: string[];
}

export interface ModelRegistryReloadResponse {
  reloaded: boolean;
  registry_version: string;
  base_count: number;
  override_count: number;
  effective_count: number;
  source: string;
  degraded: boolean;
  refreshed_at: string;
}

export interface ModelRegistryDeleteResponse {
  deleted: boolean;
  route_key: string;
  previous_revision: number;
  reverted_to: string;
}

export interface ModelRegistryAuditItem {
  id: string;
  created_at: string;
  actor: string;
  action: string;
  route_key: string | null;
  revision: number | null;
  detail: JsonObject;
}

export interface ModelRegistryAuditQuery {
  route_key?: string;
  action?: string;
  actor?: string;
  created_from?: string;
  created_to?: string;
  page?: number;
  page_size?: number;
}

export interface ModelRegistryAuditListResponse {
  items: ModelRegistryAuditItem[];
  total: number;
  page: number;
  page_size: number;
  count: number;
}

export interface ProviderCredentialItem {
  env_name: string;
  provider: string;
  status: string;
  source: string;
  version: number;
  created_at: string | null;
  updated_at: string | null;
  updated_by: string | null;
  rotated_at: string | null;
  rotated: boolean;
}

export interface ProviderCredentialListResponse {
  count: number;
  items: ProviderCredentialItem[];
}

export interface ProviderCredentialUpsert {
  provider: string;
  secret_reference: string;
}

export interface ProviderCredentialRemoveResponse {
  env_name: string;
  removed: boolean;
}

const BASE = '/api/v1/admin/model-registry';
const CREDENTIALS_BASE = '/api/v1/admin/provider-credentials';

export function listModelRegistry(params: ModelRegistryListQuery) {
  const query = Object.fromEntries(Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''));
  return apiRequest<ModelRegistryListResponse>(BASE, { method: 'GET', params: query });
}

export function getModelRegistryDetail(routeKey: string) {
  return apiRequest<ModelRegistryDetailResponse>(`${BASE}/${encodeURIComponent(routeKey)}`, { method: 'GET' });
}

export function validateModelRegistry(model: ModelEntry, mode: 'create' | 'update') {
  return apiRequest<ModelRegistryValidationResponse>(`${BASE}/validate`, { method: 'POST', params: { mode }, data: model });
}

export function createModelRegistry(model: ModelEntry) {
  return apiRequest<ModelRegistryDetailResponse>(`${BASE}/models`, { method: 'POST', data: model });
}

export function updateModelRegistry(routeKey: string, expectedRevision: number, model: ModelEntry) {
  return apiRequest<ModelRegistryDetailResponse>(`${BASE}/models/${encodeURIComponent(routeKey)}`, {
    method: 'PUT',
    data: { expected_revision: expectedRevision, model },
  });
}

export function updateModelRegistryStatus(routeKey: string, status: 'active' | 'disabled', expectedRevision?: number) {
  return apiRequest<ModelRegistryDetailResponse>(`${BASE}/models/${encodeURIComponent(routeKey)}/status`, {
    method: 'POST',
    data: expectedRevision === undefined ? { status } : { status, expected_revision: expectedRevision },
  });
}

export function reloadModelRegistry() {
  return apiRequest<ModelRegistryReloadResponse>(`${BASE}/reload`, { method: 'POST' });
}

export function deleteModelRegistry(routeKey: string, expectedRevision: number) {
  return apiRequest<ModelRegistryDeleteResponse>(`${BASE}/models/${encodeURIComponent(routeKey)}`, {
    method: 'DELETE',
    params: { expected_revision: expectedRevision },
  });
}

export function listModelRegistryAudit(params: ModelRegistryAuditQuery) {
  const query = Object.fromEntries(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  );
  return apiRequest<ModelRegistryAuditListResponse>(`${BASE}/audit`, { method: 'GET', params: query });
}

export function listProviderCredentials(provider?: string) {
  return apiRequest<ProviderCredentialListResponse>(CREDENTIALS_BASE, {
    method: 'GET',
    params: provider ? { provider } : undefined,
  });
}

export function upsertProviderCredential(envName: string, payload: ProviderCredentialUpsert) {
  return apiRequest<ProviderCredentialItem>(`${CREDENTIALS_BASE}/${encodeURIComponent(envName)}`, {
    method: 'PUT',
    data: payload,
  });
}

export function deleteProviderCredential(envName: string) {
  return apiRequest<ProviderCredentialRemoveResponse>(`${CREDENTIALS_BASE}/${encodeURIComponent(envName)}`, {
    method: 'DELETE',
  });
}

export interface HeartLogoutResponse {
  ok: boolean;
  logout_url?: string;
}

export function logoutHeartSession() {
  return apiRequest<HeartLogoutResponse>('/auth/logout', { method: 'POST' });
}

export function validationIssuesFromError(error: unknown): ModelRegistryValidationIssue[] {
  const candidate = error as { status?: number; details?: Record<string, unknown> } | null;
  if (!candidate || candidate.status !== 422) return [];
  const errors = candidate.details?.errors;
  if (!Array.isArray(errors)) return [];
  return errors.map((item: any) => ({ path: String(item?.path ?? ''), message: String(item?.message ?? ''), code: String(item?.code ?? '') }));
}
