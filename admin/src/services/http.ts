import { request } from '@umijs/max';
import { feedback } from '../utils/feedback';

export class ApiRequestError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;
  notified = false;

  constructor(status: number, code: string, messageText: string, details: Record<string, unknown> = {}) {
    super(messageText);
    this.name = 'ApiRequestError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

let loginRedirectScheduled = false;

function goToLogin() {
  if (typeof window === 'undefined') return;
  if (window.location.pathname === '/login') return;
  if (loginRedirectScheduled) return;
  loginRedirectScheduled = true;
  const from = window.location.pathname + window.location.search;
  window.location.assign(`/login?from=${encodeURIComponent(from)}`);
}

function toApiRequestError(raw: unknown): ApiRequestError {
  const value = raw as any;
  const response = value?.response;
  const status = Number(response?.status ?? value?.status ?? 0);
  let data: any = response?.data ?? value?.data ?? null;
  if (!data && value?.info) data = value.info;
  const envelope = data && typeof data === 'object' && data.error && typeof data.error === 'object' ? data.error : data;
  const code = String(envelope?.code ?? (status === 401 ? 'auth_required' : '')).trim() || (status ? `http_${status}` : 'network_error');
  const messageText = String(envelope?.message ?? value?.message ?? '请求 Heart 失败');
  const details = envelope?.details && typeof envelope.details === 'object' ? envelope.details : {};
  return new ApiRequestError(status, code, messageText, details as Record<string, unknown>);
}

/** Thin wrapper over @umijs/max request with the Heart admin error envelope. */
export async function apiRequest<T>(url: string, options: any = {}): Promise<T> {
  try {
    return (await request(url, { timeout: 60_000, ...options })) as unknown as T;
  } catch (raw) {
    const error = raw instanceof ApiRequestError ? raw : toApiRequestError(raw);
    if (error.status === 401) {
      error.notified = true;
      feedback.warning('登录状态已失效，请使用 BrainID 管理员账号登录');
      goToLogin();
    } else if (error.status === 403) {
      error.notified = true;
      feedback.error(`没有管理员权限：${error.message}`);
    }
    throw error;
  }
}

export function isApiRequestError(error: unknown): error is ApiRequestError {
  return error instanceof ApiRequestError;
}
