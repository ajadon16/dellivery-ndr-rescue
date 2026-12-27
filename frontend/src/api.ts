import type {
  AuditLogItem,
  BrandConfigItem,
  CostSummary,
  EvalRunData,
  NDRCaseDetail,
  NDRCaseListItem,
  OverviewData,
  TMSOperationItem,
  VoiceCallItem,
} from './types';

const API_BASE = import.meta.env.VITE_API_BASE ?? '';
const API_KEY_STORAGE = 'dlv_ops_api_key';

export function getStoredApiKey(): string {
  try { return sessionStorage.getItem(API_KEY_STORAGE) ?? ''; } catch { return ''; }
}
export function setStoredApiKey(key: string): void {
  try {
    if (key.trim()) sessionStorage.setItem(API_KEY_STORAGE, key.trim());
    else sessionStorage.removeItem(API_KEY_STORAGE);
  } catch { /* ignore */ }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...((init?.headers as Record<string, string>) ?? {}),
  };
  if (key) headers['X-API-Key'] = key;
  const res = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  overview: () => request<OverviewData>('/api/overview'),
  costs: () => request<CostSummary>('/api/costs'),
  listCases: (params?: { state?: string; reason_code?: string; outcome?: string; search?: string }) => {
    const q = new URLSearchParams();
    if (params?.state) q.set('state', params.state);
    if (params?.reason_code) q.set('reason_code', params.reason_code);
    if (params?.outcome) q.set('outcome', params.outcome);
    if (params?.search) q.set('search', params.search);
    const qs = q.toString();
    return request<NDRCaseListItem[]>(`/api/cases${qs ? `?${qs}` : ''}`);
  },
  listTmsOps: (status?: string) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : '';
    return request<TMSOperationItem[]>(`/api/tms/operations${qs}`);
  },
  reconcileTmsOp: (opId: number) =>
    request(`/api/tms/operations/${opId}/reconcile`, { method: 'POST' }),
  listBrands: () => request<BrandConfigItem[]>('/api/brands'),
  saveBrand: (body: {
    brand_name: string;
    display_name: string;
    tone: string;
    allowed_actions: string[];
    supported_languages: string[];
    custom_messages?: Record<string, string>;
    restrictions?: Record<string, unknown>;
    voice_enabled: boolean;
    voice_languages?: string[];
    max_voice_attempts?: number;
  }) =>
    request<BrandConfigItem>('/api/brands', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  deactivateBrand: (brandName: string) =>
    request<BrandConfigItem>(`/api/brands/${encodeURIComponent(brandName)}/deactivate`, {
      method: 'POST',
    }),
  listVoiceCalls: () => request<VoiceCallItem[]>('/api/voice/calls'),
  listAudit: () => request<AuditLogItem[]>('/api/audit?limit=80'),
  getCase: (awb: string) => request<NDRCaseDetail>(`/api/cases/${awb}`),
  customerReply: (awb: string, text: string) =>
    request<{ decision: string; state: string; tms_status: string | null }>(
      `/api/cases/${awb}/customer-reply`,
      { method: 'POST', body: JSON.stringify({ text }) }
    ),
  takeover: (awb: string, agent_name: string) =>
    request(`/api/cases/${awb}/takeover`, {
      method: 'POST',
      body: JSON.stringify({ agent_name }),
    }),
  release: (awb: string, agent_name: string) =>
    request(`/api/cases/${awb}/release`, {
      method: 'POST',
      body: JSON.stringify({ agent_name }),
    }),
  agentMessage: (awb: string, agent_name: string, text: string) =>
    request(`/api/cases/${awb}/agent-message`, {
      method: 'POST',
      body: JSON.stringify({ agent_name, text }),
    }),
  retryTms: (awb: string) =>
    request(`/api/cases/${awb}/retry-tms`, { method: 'POST' }),
  createSimulatedCase: (body: {
    reason_code: string;
    language: string;
    brand: string;
    city: string;
    pincode: string;
  }) =>
    request<{ awb: string; ndr_id: string; state: string; language: string }>(
      '/api/simulator/cases',
      { method: 'POST', body: JSON.stringify(body) }
    ),
  latestEval: () => request<EvalRunData | null>('/api/eval/latest'),
  runEval: () => request<EvalRunData>('/api/eval/run', { method: 'POST' }),
  triggerPoll: () => request('/api/tms/poll', { method: 'POST' }),
  demoOverview: () => request<OverviewData>('/api/demo/overview'),
  demoListCases: () => request<NDRCaseListItem[]>('/api/demo/cases'),
  demoGetCase: (awb: string) => request<NDRCaseDetail>(`/api/demo/cases/${encodeURIComponent(awb)}`),
};
