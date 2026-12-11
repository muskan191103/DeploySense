export const API_BASE_URL = (import.meta.env.VITE_API_URL?.trim() || 'http://localhost:8000').replace(/\/+$/, '');
const TIMEOUT_MS = 12_000;
export const GITHUB_SYNC_TIMEOUT_MS = 60_000;
export const ANALYSIS_TIMEOUT_MS = 150_000;

export type ApiHealth = {
  status: 'ok' | 'degraded';
  database_connected: boolean;
  synthetic_data_mode: boolean;
  github_configured: boolean;
};

export class ApiRequestError extends Error {
  readonly status?: number;
  readonly kind: 'connection' | 'timeout' | 'http' | 'invalid-response';
  readonly code?: string;

  constructor(message: string, kind: ApiRequestError['kind'], status?: number, code?: string) {
    super(message);
    this.name = 'ApiRequestError';
    this.status = status;
    this.code = code;
    this.kind = kind;
  }
}

async function readJson<T>(response: Response): Promise<T> {
  const raw = await response.text();
  if (!raw) return undefined as T;
  try { return JSON.parse(raw) as T; }
  catch { throw new ApiRequestError('The DeploySense API returned an invalid response.', 'invalid-response', response.status); }
}

function connectionError(error: unknown): ApiRequestError {
  if (error instanceof ApiRequestError) return error;
  if (error instanceof DOMException && error.name === 'AbortError') {
    return new ApiRequestError('Request timed out. Please retry.', 'timeout');
  }
  return new ApiRequestError(`Cannot connect to the DeploySense API at ${API_BASE_URL}. Check that the backend is running.`, 'connection');
}

export async function apiRequest<T>(path: string, init?: RequestInit, timeoutMs = TIMEOUT_MS): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`, {
      ...init,
      signal: controller.signal,
      credentials: 'include',
      headers: { Accept: 'application/json', ...init?.headers },
    });
    const body = await readJson<Record<string, unknown>>(response);
    if (!response.ok) {
      if (response.status === 503 && body?.database_connected === false) {
        throw new ApiRequestError('The API is running, but its database connection is unavailable.', 'http', 503);
      }
      const detail = body?.detail;
      const message = typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string'
          ? detail.message : `DeploySense API request failed (${response.status}).`;
      const code = detail && typeof detail === 'object' && 'code' in detail && typeof detail.code === 'string'
        ? detail.code : undefined;
      throw new ApiRequestError(message, 'http', response.status, code);
    }
    return body as T;
  } catch (error) { throw connectionError(error); }
  finally { window.clearTimeout(timer); }
}

export async function checkApiHealth(): Promise<ApiHealth> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE_URL}/api/health`, {
      signal: controller.signal,
      credentials: 'include',
      headers: { Accept: 'application/json' },
    });
    const body = await readJson<ApiHealth>(response);
    if (response.status === 503 && body?.database_connected === false) return body;
    if (!response.ok) throw new ApiRequestError(`Health check failed (${response.status}).`, 'http', response.status);
    return body;
  } catch (error) { throw connectionError(error); }
  finally { window.clearTimeout(timer); }
}

export function describeApiError(error: unknown): string {
  if (error instanceof ApiRequestError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return 'An unexpected error occurred while contacting the DeploySense API.';
}