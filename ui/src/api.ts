import type { ProductError } from "./types";

const API_BASE = import.meta.env?.VITE_API_BASE_URL ?? "";
export function apiUrl(path: string): string { return `${API_BASE}${path}`; }

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryable: boolean;
  constructor(status: number, error: ProductError) {
    super(error.message);
    this.name = "ApiError";
    this.status = status;
    this.code = error.code;
    this.retryable = error.retryable ?? false;
  }
}

// Deliberately one fetch: neither retryable errors nor a lost response replay POST.
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(apiUrl(path), {
    ...options, headers: { "Content-Type": "application/json", ...(options.headers ?? {}) }
  });
  let data;
  try { data = await response.json(); }
  catch { throw new ApiError(response.status || 502, { code: "invalid_response", message: "服务响应格式无效", retryable: false }); }
  if (!response.ok) {
    const detail = data.detail;
    throw new ApiError(response.status, detail && typeof detail === "object" && typeof detail.code === "string"
      ? detail : { code: "request_failed", message: `请求未完成（HTTP ${response.status}）`, retryable: false });
  }
  return data as T;
}
