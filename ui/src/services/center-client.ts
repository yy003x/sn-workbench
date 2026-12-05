import type { CenterHost } from "../host.ts";

export async function requestJson(host: CenterHost, path: string, body: unknown = {}, signal?: AbortSignal) {
  const response = await host.request(path, {
    method: "POST", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  return { response, data: await response.json() as unknown };
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export class CenterResponseError extends Error {
  readonly status: number;
  readonly code?: string;
  constructor(status: number, message: string, code?: string) { super(message); this.status = status; this.code = code; }
}

export async function readCenter(host: CenterHost, path: string, body: unknown, signal: AbortSignal) {
  const { response, data } = await requestJson(host, path, body, signal);
  if (!response.ok) {
    const detail = isObject(data) && isObject(data.error) ? data.error : {};
    throw new CenterResponseError(response.status, typeof detail.message === "string" ? detail.message : "中心查询失败，HTTP " + response.status, typeof detail.code === "string" ? detail.code : undefined);
  }
  if (!isObject(data)) throw new Error("中心返回的查询结果无效");
  return data;
}

