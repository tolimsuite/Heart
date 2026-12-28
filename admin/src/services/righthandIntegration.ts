import { apiRequest } from './http';

export interface RightHandIntegrationConsumer {
  name: string;
  service_token_configured: boolean;
  service_token_fingerprint: string | null;
  allowed_tenants: string[];
  default_tenant: string | null;
  auth_enabled: boolean;
}

export interface RightHandIntegrationCheck {
  key: string;
  ok: boolean;
  value: unknown;
  details: Record<string, unknown> | null;
}

export interface RightHandIntegrationQueue {
  available: boolean;
  queued: number | null;
  running: number | null;
  polling: number | null;
  state_counts: Record<string, number>;
  total: number | null;
  state_mapping?: Record<string, string>;
  error?: string;
}

export interface RightHandRecentCall {
  time: string | null;
  trace_id: string | null;
  task_id: string | null;
  route_key: string | null;
  model: string | null;
  status: string | null;
  duration_ms: number | null;
  error_code: string | null;
  error_message: string | null;
}

export interface RightHandTopError {
  error_code: string;
  count: number;
  last_seen: string | null;
}

export interface RightHandIntegrationResponse {
  generated_at: string;
  read_only: boolean;
  consumer: RightHandIntegrationConsumer;
  checks: RightHandIntegrationCheck[];
  queue: RightHandIntegrationQueue;
  recent_calls: RightHandRecentCall[];
  recent_calls_limit: number;
  top_errors: RightHandTopError[];
  top_errors_window: { hours: number; since: string; limit: number; available: boolean };
  data_status: Record<string, unknown>;
}

export function getRightHandIntegration(limit: number) {
  return apiRequest<RightHandIntegrationResponse>('/api/v1/admin/integration/righthand', {
    method: 'GET',
    params: { limit },
  });
}
