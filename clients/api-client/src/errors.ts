import type { Problem } from "./types.js";

/**
 * 接口调用失败：服务层返回的 RFC 9457 错误（`application/problem+json`），或者连不上服务。
 * `status` 为 0 表示网络错误，此时 `code` 为 `network_error`。
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;
  readonly problem: Problem | undefined;

  constructor(status: number, code: string, detail: string, problem?: Problem, options?: { cause?: unknown }) {
    super(detail ? `${code}: ${detail}` : code, options);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.problem = problem;
  }

  /** 由响应和已解析的响应体构造。响应体不是 problem 时按状态码给出说明。 */
  static fromResponse(response: Response, body: unknown): ApiError {
    if (isProblem(body)) {
      return new ApiError(response.status, body.code, body.detail || body.title, body);
    }
    const text = typeof body === "string" ? body.trim() : "";
    const detail = text && text.length <= 500 ? text : response.statusText || `HTTP ${response.status}`;
    return new ApiError(response.status, defaultCode(response.status), detail);
  }

  /** 把 fetch 抛出的异常包装为网络错误；已经是 ApiError 或是取消时原样返回。 */
  static fromNetwork(error: unknown): unknown {
    if (error instanceof ApiError || isAbortError(error)) return error;
    const message = error instanceof Error ? error.message : String(error);
    return new ApiError(0, "network_error", `连不上服务：${message}`, undefined, { cause: error });
  }
}

/** 判断是否为 ApiError；可选地要求错误码或状态码匹配。 */
export function isApiError(error: unknown, codeOrStatus?: string | number): error is ApiError {
  if (!(error instanceof ApiError)) return false;
  if (codeOrStatus === undefined) return true;
  return typeof codeOrStatus === "number" ? error.status === codeOrStatus : error.code === codeOrStatus;
}

export function isProblem(value: unknown): value is Problem {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as Problem).code === "string" &&
    typeof (value as Problem).status === "number"
  );
}

export function isAbortError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    ((error as { name?: unknown }).name === "AbortError" || (error as { name?: unknown }).name === "TimeoutError")
  );
}

/** 给人看的错误说明；请求校验失败（422）时附上逐项说明。 */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const base = error.detail || error.code;
    const details = (error.problem?.errors ?? [])
      .map((item) => (item.location ? `${item.location}：${item.message}` : item.message))
      .filter((text) => text !== "");
    return details.length > 0 ? `${base}（${details.join("；")}）` : base;
  }
  if (error instanceof Error) return error.message;
  return String(error);
}

function defaultCode(status: number): string {
  switch (status) {
    case 400:
      return "invalid_request";
    case 401:
      return "unauthorized";
    case 403:
      return "forbidden";
    case 404:
      return "not_found";
    case 409:
      return "conflict";
    case 413:
      return "payload_too_large";
    case 415:
      return "unsupported_media_type";
    case 422:
      return "validation_failed";
    case 429:
      return "too_many_requests";
  }
  return status >= 500 ? "internal" : "http_error";
}
