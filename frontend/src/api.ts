import type {
  CostSummary,
  EvalRunData,
  NDRCaseDetail,
  NDRCaseListItem,
  OverviewData,
} from './types';

const API_BASE = import.meta.env.VITE_API_BASE ?? '';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  overview: () => request<OverviewData>('/api/overview'),
  costs: () => request<CostSummary>('/api/costs'),
  listCases: (params?: { state?: string; reason_code?: string; search?: string }) => {
    const q = new URLSearchParams();
    if (params?.state) q.set('state', params.state);
    if (params?.reason_code) q.set('reason_code', params.reason_code);
    if (params?.search) q.set('search', params.search);
    const qs = q.toString();
    return request<NDRCaseListItem[]>(`/api/cases${qs ? `?${qs}` : ''}`);
  },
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
};
