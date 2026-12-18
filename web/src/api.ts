
export type Target = { id: string; label: string; url: string; performance_enabled: boolean }
export type Release = {
  id: string; title: string; version: string; target: string; changes: string; acceptance: string;
  existing_cases: string; references: Reference[]; openapi_artifact_id?: string; created_at: string;
}
export type Reference = {
  name: string; path: string; state: string; width: number; height: number; artifact_id: string;
}
export type Case = {
  id: string; title: string; kind: 'web' | 'api' | 'visual' | 'load' | 'manual';
  mode: 'smoke' | 'functional' | 'regression'; priority: 'high' | 'normal'; source: string;
  expected: string; prerequisites?: string; pending_reason?: string; depends_on?: string[];
  reference?: string; steps?: unknown[]; requests?: unknown[]; load?: unknown;
}
export type Draft = { summary: string; coverage_gaps: string[]; cases: Case[] }
export type Plan = Draft & { id: string; reviewed: boolean; created_at: string }
export type Job = {
  id: string; case_id?: string; state: string; wait_reason: string;
  result?: { outcome: string; detail: string; expected: string; actual: string;
    artifacts: Record<string, string>; metrics: Record<string, number | string> };
}
export type Run = {
  id: string; release_id: string; plan_id: string; retry_of?: string; state: string;
  counts: Record<string, number>; created_at: string;
}
export type Defect = {
  id: string; case_id: string; title: string; expected: string; actual: string;
  version: string; target: string; source: string; prerequisites: string; steps: unknown[];
  artifacts: Record<string, string>; note: string;
}
export type Report = Run & {
  release: Release; cases: (Case & { job?: Job })[]; coverage_gaps: string[]; defects: Defect[];
}
export type ReleaseDetail = { release: Release; plans: Plan[]; runs: Run[]; planning: Job[] }

export async function api<T>(path: string, body?: unknown, key?: string): Promise<T> {
  const payload = body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body)
  const headers = new Headers()
  if (typeof payload === 'string') headers.set('Content-Type', 'application/json')
  if (key) headers.set('Idempotency-Key', key)
  const response = await fetch('/api' + path, { method: payload ? 'POST' : 'GET', body: payload, headers })
  if (response.status === 204) return undefined as T
  const data = await response.json()
  if (!response.ok) {
    const detail = data.detail
    const message = Array.isArray(detail)
      ? detail.map((item: { loc: string[]; msg: string }) => item.loc.slice(1).join('.') + ' · ' + item.msg).join('\n')
      : detail
    throw new Error(message || '请求失败')
  }
  return data as T
}

export const artifact = (key: string) => '/api/artifacts/' + key
export const date = (timestamp: string) => new Date(timestamp).toLocaleString('zh-CN', {
  month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
})
