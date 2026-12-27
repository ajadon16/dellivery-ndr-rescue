import { useCallback, useEffect, useState } from 'react';
import { api, getStoredApiKey, setStoredApiKey } from './api';
import type {
  AuditLogItem,
  BrandConfigItem,
  CostSummary,
  EvalRunData,
  NDRCaseDetail,
  NDRCaseListItem,
  OverviewData,
  TimelineEvent,
  TMSOperationItem,
  VoiceCallItem,
} from './types';

type Tab =
  | 'overview'
  | 'queue'
  | 'simulator'
  | 'tms_ops'
  | 'brands'
  | 'voice'
  | 'audit'
  | 'costs'
  | 'eval';

const TAB_TITLES: Record<Tab, { title: string; subtitle: string }> = {
  overview: {
    title: 'Operations Overview',
    subtitle: 'Live database KPIs, SLA policy, and channel distribution',
  },
  queue: {
    title: 'Ops Queue & Human Takeover',
    subtitle: 'Inspect NDR threads, shipment timelines, TMS writes, and manual takeover',
  },
  simulator: {
    title: 'Local Chat Simulator',
    subtitle: 'Interactive local testing interface (not a production WhatsApp provider)',
  },
  tms_ops: {
    title: 'TMS Operations & Reconciliation',
    subtitle: 'Idempotent shipment writes, retries, and uncertain-write reconciliation',
  },
  brands: {
    title: 'Brand Policies (G2)',
    subtitle: 'Isolated per-brand tone, allowed actions, supported languages, and voice settings',
  },
  voice: {
    title: 'Outbound Voice Recovery',
    subtitle: 'Optional Twilio Programmable Voice fallback calls and DTMF outcomes',
  },
  audit: {
    title: 'Audit Log',
    subtitle: 'Persisted operator, bot, and system action trail',
  },
  costs: {
    title: 'Cost Ledger (INR)',
    subtitle: 'Actual, estimated, and unmeasured operating costs per rescued shipment',
  },
  eval: {
    title: '300-Conversation Evaluation',
    subtitle: 'Deterministic gold evaluation harness (mocked TMS transport)',
  },
};

function statusBadgeClass(value: string): string {
  const v = value.toUpperCase();
  if (v === 'RESOLVED' || v === 'SUCCEEDED' || v === 'INITIATED' || v === 'COMPLETED' || v === 'ACTUAL') {
    return 'ok';
  }
  if (v === 'OPTED_OUT' || v === 'FAILED' || v === 'DLQ' || v === 'BLOCKED_OPT_OUT' || v === 'CANCELLED') {
    return 'danger';
  }
  if (v === 'ESCALATED' || v === 'UNCERTAIN_WRITE' || v === 'RETRYING' || v === 'HUMAN' || v === 'ESTIMATED') {
    return 'warn';
  }
  return 'info';
}

export function App() {
  const [tab, setTab] = useState<Tab>('overview');
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [costs, setCosts] = useState<CostSummary | null>(null);
  const [cases, setCases] = useState<NDRCaseListItem[]>([]);
  const [tmsOps, setTmsOps] = useState<TMSOperationItem[]>([]);
  const [brands, setBrands] = useState<BrandConfigItem[]>([]);
  const [voiceCalls, setVoiceCalls] = useState<VoiceCallItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [selectedAwb, setSelectedAwb] = useState<string>('');
  const [detail, setDetail] = useState<NDRCaseDetail | null>(null);
  const [evalData, setEvalData] = useState<EvalRunData | null>(null);

  const [loading, setLoading] = useState(false);
  const [evalRunning, setEvalRunning] = useState(false);
  const [evalSuccess, setEvalSuccess] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState<string>('');

  const [apiKeyInput, setApiKeyInput] = useState(() => getStoredApiKey());
  const [showKeyBox, setShowKeyBox] = useState(false);
  const [demoMode, setDemoMode] = useState(() => {
    try {
      return new URLSearchParams(window.location.search).get('demo') === '1';
    } catch {
      return false;
    }
  });

  const [stateFilter, setStateFilter] = useState('');
  const [reasonFilter, setReasonFilter] = useState('');
  const [outcomeFilter, setOutcomeFilter] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [opStatusFilter, setOpStatusFilter] = useState('');

  const [agentName, setAgentName] = useState('Fatima (Ops)');
  const [agentMsg, setAgentMsg] = useState('');
  const [simReply, setSimReply] = useState('');
  const [simReason, setSimReason] = useState('CUSTOMER_NOT_REACHABLE');
  const [simLang, setSimLang] = useState('hinglish');
  const [simBrand, setSimBrand] = useState('Bewakoof');

  // Brand form state (G2 create/edit)
  const [brandNameInput, setBrandNameInput] = useState('');
  const [brandDisplayInput, setBrandDisplayInput] = useState('');
  const [brandToneInput, setBrandToneInput] = useState('friendly');
  const [brandActionsInput, setBrandActionsInput] = useState('reattempt, address_update, prepaid, rto');
  const [brandLangsInput, setBrandLangsInput] = useState('en, hinglish, hi, ta');
  const [brandVoiceEnabled, setBrandVoiceEnabled] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setError('');
      if (demoMode) {
        const [ov, list] = await Promise.all([api.demoOverview(), api.demoListCases()]);
        setOverview(ov);
        setCases(list);
        const awbToLoad = selectedAwb || list[0]?.awb || '';
        if (awbToLoad) {
          setSelectedAwb(awbToLoad);
          setDetail(await api.demoGetCase(awbToLoad));
        }
        return;
      }
      const [ov, cs, list] = await Promise.all([
        api.overview(),
        api.costs(),
        api.listCases({
          state: stateFilter || undefined,
          reason_code: reasonFilter || undefined,
          outcome: outcomeFilter || undefined,
          search: searchQuery.trim() || undefined,
        }),
      ]);
      setOverview(ov);
      setCosts(cs);
      setCases(list);
      if (selectedAwb) {
        const d = await api.getCase(selectedAwb);
        setDetail(d);
      }
      if (tab === 'tms_ops') {
        setTmsOps(await api.listTmsOps(opStatusFilter || undefined));
      }
      if (tab === 'brands' || tab === 'simulator') {
        setBrands(await api.listBrands());
      }
      if (tab === 'voice') {
        setVoiceCalls(await api.listVoiceCalls());
      }
      if (tab === 'audit') {
        setAuditLogs(await api.listAudit());
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Failed to reach backend API';
      if (!demoMode && (msg.includes('401') || msg.includes('403') || msg.includes('Authentication required'))) {
        setDemoMode(true);
        return;
      }
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [demoMode, stateFilter, reasonFilter, outcomeFilter, searchQuery, selectedAwb, tab, opStatusFilter]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (tab === 'eval') {
      api.latestEval().then(setEvalData).catch(() => {});
    }
  }, [tab]);

  const selectCase = async (awb: string) => {
    setSelectedAwb(awb);
    try {
      const d = demoMode ? await api.demoGetCase(awb) : await api.getCase(awb);
      setDetail(d);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleCreateSim = async () => {
    try {
      setError('');
      setNotice('');
      const created = await api.createSimulatedCase({
        reason_code: simReason,
        language: simLang,
        brand: simBrand,
        city: 'Mumbai',
        pincode: '400021',
      });
      await refresh();
      await selectCase(created.awb);
      setTab('simulator');
      setNotice(`Created simulated case ${created.awb} (${created.language}).`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleSimReply = async () => {
    if (!detail || !simReply.trim()) return;
    try {
      setError('');
      await api.customerReply(detail.awb, simReply);
      setSimReply('');
      await selectCase(detail.awb);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleSaveBrand = async () => {
    if (!brandNameInput.trim() || !brandDisplayInput.trim()) {
      setError('Brand slug and display name are required.');
      return;
    }
    try {
      setError('');
      await api.saveBrand({
        brand_name: brandNameInput.trim(),
        display_name: brandDisplayInput.trim(),
        tone: brandToneInput,
        allowed_actions: brandActionsInput.split(',').map((s) => s.trim()).filter(Boolean),
        supported_languages: brandLangsInput.split(',').map((s) => s.trim()).filter(Boolean),
        voice_enabled: brandVoiceEnabled,
      });
      setNotice(`Saved brand configuration for ${brandNameInput.trim()}.`);
      setBrandNameInput('');
      setBrandDisplayInput('');
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleRunEval = async () => {
    if (evalRunning) return;
    setEvalRunning(true);
    setError('');
    setEvalSuccess('');
    try {
      const res = await api.runEval();
      const latest = await api.latestEval().catch(() => null);
      setEvalData(latest ?? res);
      setEvalSuccess(`Evaluation completed: ${res.passed_cases} / ${res.total_cases} passed (${res.action_accuracy}%).`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setEvalRunning(false);
    }
  };

  const timelineEvents = (detail?.tms_timeline_json ?? []) as TimelineEvent[];
  const navItems: Array<{ id: Tab; label: string; badge?: number }> = [
    { id: 'overview', label: 'Overview' },
    { id: 'queue', label: 'Ops Queue & Takeover', badge: overview?.escalated_count || undefined },
    { id: 'simulator', label: 'Chat Simulator' },
    { id: 'tms_ops', label: 'TMS Ops', badge: overview?.uncertain_tms_operations || undefined },
    { id: 'brands', label: 'Brands (G2)' },
    { id: 'voice', label: 'Voice Calls' },
    { id: 'audit', label: 'Audit Log' },
    { id: 'costs', label: 'Cost Ledger (INR)' },
    { id: 'eval', label: '300-Conv Eval' },
  ];

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand-mark">
          <h1>Dellivery NDR Rescue</h1>
          <p>Last-Mile Recovery Console</p>
        </div>

        <nav className="nav-list" aria-label="Primary Navigation">
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-item ${tab === item.id ? 'active' : ''}`}
              onClick={() => {
                setTab(item.id);
                setNotice('');
              }}
            >
              <span>{item.label}</span>
              {item.badge ? <span className="nav-pill">{item.badge}</span> : null}
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div>IST Window: Today + 3d (No Sun)</div>
          <div>
            Reminder: {overview?.reminder_policy.reminder_after_minutes ?? 15}m · Escalate:{' '}
            {overview?.reminder_policy.escalate_after_minutes ?? 45}m
          </div>
        </div>
      </aside>

      <div className="main-shell">
        <header className="topbar">
          <div>
            <h2 className="topbar-title">{TAB_TITLES[tab].title}</h2>
            <p className="topbar-sub">{TAB_TITLES[tab].subtitle}</p>
          </div>
          <div className="topbar-actions">
            {demoMode && <span className="badge warn">PUBLIC READ-ONLY DEMO</span>}
            <span className={`badge ${overview?.tms_configured ? 'ok' : 'warn'}`}>
              TMS: {overview?.tms_configured ? 'Connected' : 'Unavailable (Safe Queue)'}
            </span>
            <span className="badge ok">
              Engine: {overview?.llm_configured ? 'Deterministic + LLM' : 'Deterministic (No Key Needed)'}
            </span>
            <button
              type="button"
              className="secondary"
              onClick={() => {
                setDemoMode((v) => !v);
                setSelectedAwb('');
                setDetail(null);
              }}
            >
              {demoMode ? 'Authenticated Ops' : 'Public Demo'}
            </button>
            <button type="button" className="secondary" onClick={() => setShowKeyBox((v) => !v)}>
              API Key
            </button>
            <button type="button" className="secondary" disabled={loading} onClick={() => void refresh()}>
              {loading ? 'Refreshing...' : 'Refresh'}
            </button>
          </div>
        </header>

        <main className="content">
          {showKeyBox && (
            <div className="card" style={{ marginBottom: 14 }}>
              <div className="controls">
                <input
                  type="password"
                  style={{ flex: 1, minWidth: 240 }}
                  placeholder="Optional X-API-Key (ops or admin when AUTH_ENABLED=true)"
                  value={apiKeyInput}
                  onChange={(e) => setApiKeyInput(e.target.value)}
                />
                <button
                  type="button"
                  onClick={() => {
                    setStoredApiKey(apiKeyInput);
                    setShowKeyBox(false);
                    void refresh();
                  }}
                >
                  Save Key
                </button>
                <button
                  type="button"
                  className="secondary"
                  onClick={() => {
                    setApiKeyInput('');
                    setStoredApiKey('');
                    setShowKeyBox(false);
                    void refresh();
                  }}
                >
                  Clear
                </button>
              </div>
            </div>
          )}

          {demoMode && (
            <div className="banner info">
              <strong>Public Read-Only Demo Mode:</strong> Displaying sanitized synthetic sample data. No live customer PII, API keys, or TMS mutations are permitted.
            </div>
          )}
          {error && <div className="banner error">{error}</div>}
          {notice && <div className="banner info">{notice}</div>}

          {tab === 'overview' && overview && (
            <>
              <div className="grid-kpi">
                <div className="card">
                  <div className="kpi-label">Total NDR Cases</div>
                  <div className="kpi-value">{overview.total_cases}</div>
                </div>
                <div className="card">
                  <div className="kpi-label">Contacted</div>
                  <div className="kpi-value">{overview.contacted_count}</div>
                  <div className="kpi-sub">Outreach sent</div>
                </div>
                <div className="card">
                  <div className="kpi-label">Resolved</div>
                  <div className="kpi-value">{overview.resolved_count}</div>
                  <div className="kpi-sub">Resolved / Closed / Opt-out</div>
                </div>
                <div className="card">
                  <div className="kpi-label">Rescued (%)</div>
                  <div className="kpi-value" style={{ color: 'var(--ok)' }}>
                    {overview.rescued_shipments} ({overview.rescued_pct}%)
                  </div>
                  <div className="kpi-sub">TMS-verified reattempt/address/prepaid</div>
                </div>
                <div className="card">
                  <div className="kpi-label">Median Time to Resolve</div>
                  <div className="kpi-value">
                    {overview.median_time_to_resolve_minutes !== null
                      ? `${overview.median_time_to_resolve_minutes}m`
                      : 'N/A'}
                  </div>
                </div>
                <div className="card">
                  <div className="kpi-label">RTO Marked</div>
                  <div className="kpi-value">{overview.rto_count}</div>
                </div>
                <div className="card">
                  <div className="kpi-label">Opted Out (STOP)</div>
                  <div className="kpi-value" style={{ color: 'var(--danger)' }}>
                    {overview.opt_out_count}
                  </div>
                </div>
                <div className="card">
                  <div className="kpi-label">Escalated / Human</div>
                  <div className="kpi-value" style={{ color: 'var(--warn)' }}>
                    {overview.escalated_count} / {overview.human_takeover_active}
                  </div>
                </div>
                <div className="card">
                  <div className="kpi-label">Pending / Uncertain TMS</div>
                  <div className="kpi-value">
                    {overview.pending_tms_operations} / {overview.uncertain_tms_operations}
                  </div>
                </div>
              </div>

              <div className="card">
                <h3>Live Operations Policy & Quick Actions</h3>
                <p style={{ color: 'var(--text-secondary)', fontSize: 13, marginTop: 0 }}>
                  All metrics are queried live from PostgreSQL (zero static demo figures). Reminder policy: max{' '}
                  <strong>{overview.reminder_policy.max_reminders}</strong> reminder after{' '}
                  <strong>{overview.reminder_policy.reminder_after_minutes} min</strong>; escalate after{' '}
                  <strong>{overview.reminder_policy.escalate_after_minutes} min</strong>.
                </p>
                <div className="controls">
                  <button type="button" disabled={demoMode} onClick={() => void handleCreateSim()}>
                    + Create Local Demo Case
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    disabled={demoMode || !overview.tms_configured}
                    onClick={() =>
                      void api
                        .triggerPoll()
                        .then(() => {
                          setNotice('TMS NDR poll completed.');
                          return refresh();
                        })
                        .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                    }
                  >
                    Poll Live TMS Now
                  </button>
                </div>
              </div>

              <div className="grid-two">
                <div className="card">
                  <h4>Cases by NDR Reason</h4>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr><th>Reason Code</th><th>Count</th></tr>
                      </thead>
                      <tbody>
                        {Object.entries(overview.by_reason).map(([k, v]) => (
                          <tr key={k}><td>{k}</td><td>{v}</td></tr>
                        ))}
                        {Object.keys(overview.by_reason).length === 0 && (
                          <tr><td colSpan={2} style={{ color: 'var(--muted)' }}>No cases yet.</td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
                <div className="card">
                  <h4>Cases by Outcome & Language</h4>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr><th>Dimension</th><th>Distribution</th></tr>
                      </thead>
                      <tbody>
                        <tr>
                          <td>States</td>
                          <td style={{ fontSize: 12 }}>{JSON.stringify(overview.by_state)}</td>
                        </tr>
                        <tr>
                          <td>Outcomes</td>
                          <td style={{ fontSize: 12 }}>{JSON.stringify(overview.by_outcome)}</td>
                        </tr>
                        <tr>
                          <td>Languages</td>
                          <td style={{ fontSize: 12 }}>{JSON.stringify(overview.by_language)}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </>
          )}

          {(tab === 'queue' || tab === 'simulator') && (
            <>
              {tab === 'simulator' && (
                <div className="banner info">
                  <strong>Local Chat Simulator:</strong> Tests the production deterministic engine and TMS client locally. This is not a live WhatsApp Business API integration.
                </div>
              )}
              <div className="split">
                <div className="card">
                  <div className="controls" style={{ marginBottom: 8 }}>
                    <input
                      style={{ flex: 1 }}
                      placeholder="Search AWB, NDR ID, brand..."
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                    />
                  </div>
                  <div className="controls" style={{ marginBottom: 10 }}>
                    <select value={stateFilter} onChange={(e) => setStateFilter(e.target.value)}>
                      <option value="">All states</option>
                      <option value="NEW">NEW</option>
                      <option value="OUTREACH_SENT">OUTREACH_SENT</option>
                      <option value="AWAITING_DETAILS">AWAITING_DETAILS</option>
                      <option value="CONFIRM_PENDING">CONFIRM_PENDING</option>
                      <option value="REMINDER_SENT">REMINDER_SENT</option>
                      <option value="RESOLVED">RESOLVED</option>
                      <option value="OPTED_OUT">OPTED_OUT</option>
                      <option value="CLOSED_POLITELY">CLOSED_POLITELY</option>
                      <option value="ESCALATED">ESCALATED</option>
                    </select>
                    <select value={reasonFilter} onChange={(e) => setReasonFilter(e.target.value)}>
                      <option value="">All reasons</option>
                      <option value="CUSTOMER_NOT_REACHABLE">NOT_REACHABLE</option>
                      <option value="ADDRESS_ISSUE">ADDRESS_ISSUE</option>
                      <option value="FUTURE_DELIVERY_REQUESTED">FUTURE_DELIVERY</option>
                      <option value="CUSTOMER_REFUSED">REFUSED</option>
                      <option value="COD_NOT_READY">COD_NOT_READY</option>
                    </select>
                    <select value={outcomeFilter} onChange={(e) => setOutcomeFilter(e.target.value)}>
                      <option value="">All outcomes</option>
                      <option value="reattempt">reattempt</option>
                      <option value="address_update">address_update</option>
                      <option value="prepaid">prepaid</option>
                      <option value="rto">rto</option>
                      <option value="opt_out">opt_out</option>
                      <option value="close_politely">close_politely</option>
                      <option value="no_reply_escalated">no_reply_escalated</option>
                    </select>
                  </div>

                  {tab === 'simulator' && (
                    <div className="controls" style={{ marginBottom: 10, paddingTop: 8, borderTop: '1px solid var(--border)' }}>
                      <select value={simReason} onChange={(e) => setSimReason(e.target.value)}>
                        <option value="CUSTOMER_NOT_REACHABLE">CUSTOMER_NOT_REACHABLE</option>
                        <option value="ADDRESS_ISSUE">ADDRESS_ISSUE</option>
                        <option value="FUTURE_DELIVERY_REQUESTED">FUTURE_DELIVERY_REQUESTED</option>
                        <option value="CUSTOMER_REFUSED">CUSTOMER_REFUSED</option>
                        <option value="COD_NOT_READY">COD_NOT_READY</option>
                      </select>
                      <select value={simLang} onChange={(e) => setSimLang(e.target.value)}>
                        <option value="en">EN</option>
                        <option value="hinglish">Hinglish</option>
                        <option value="hi">HI</option>
                        <option value="ta">TA</option>
                      </select>
                      <select value={simBrand} onChange={(e) => setSimBrand(e.target.value)}>
                        {(brands.length > 0 ? brands.map((b) => b.brand_name) : ['Bewakoof', 'boAt', 'Wakefit']).map((b) => (
                          <option key={b} value={b}>{b}</option>
                        ))}
                      </select>
                      <button type="button" onClick={() => void handleCreateSim()}>
                        New Sim Case
                      </button>
                    </div>
                  )}

                  <div className="list">
                    {cases.map((c) => (
                      <div
                        key={c.awb}
                        className={`case-row ${selectedAwb === c.awb ? 'selected' : ''}`}
                        onClick={() => void selectCase(c.awb)}
                      >
                        <div className="row-top">
                          <span>{c.awb}</span>
                          <span className={`badge ${statusBadgeClass(c.state)}`}>{c.state}</span>
                        </div>
                        <div className="row-sub">
                          {c.brand} · {c.reason_code} · {c.detected_language} · {c.handler_mode}
                        </div>
                      </div>
                    ))}
                    {cases.length === 0 && <div className="row-sub">No matching cases.</div>}
                  </div>
                </div>

                <div className="card">
                  {!detail ? (
                    <p style={{ color: 'var(--muted)', margin: 0 }}>
                      Select an NDR case on the left to inspect its conversation thread, shipment timeline, TMS operations, and takeover controls.
                    </p>
                  ) : (
                    <>
                      <div className="row-top">
                        <span>
                          {detail.awb} — {detail.brand} ({detail.city} {detail.pincode})
                        </span>
                        <span className={`badge ${statusBadgeClass(detail.handler_mode)}`}>
                          {detail.handler_mode}
                          {detail.assigned_agent ? `: ${detail.assigned_agent}` : ''}
                        </span>
                      </div>
                      <div className="row-sub">
                        Customer: {detail.customer_name_masked} (******{detail.phone_last4}) · Address: {detail.address_line1 || '—'} ·{' '}
                        {detail.reason_code} · ₹{detail.cod_amount} {detail.payment_mode}
                      </div>

                      <div className="chat-box">
                        {detail.messages.map((m) => (
                          <div key={m.id} className={`bubble ${m.direction} ${m.sender}`}>
                            <div>{m.body_redacted}</div>
                            <div className="bubble-meta">
                              {m.sender} · {m.language}
                              {m.intent ? ` · ${m.intent}` : ''}
                            </div>
                          </div>
                        ))}
                        {detail.messages.length === 0 && (
                          <div style={{ color: 'var(--muted)', fontSize: 13 }}>No messages yet.</div>
                        )}
                      </div>

                      {tab === 'simulator' ? (
                        <div className="controls">
                          <input
                            style={{ flex: 1 }}
                            placeholder={demoMode ? 'Read-only demo mode (mutations disabled)' : "Type as customer (e.g. 'kal shaam ko bhej do', 'send QR code', 'STOP')"}
                            value={simReply}
                            disabled={demoMode}
                            onChange={(e) => setSimReply(e.target.value)}
                            onKeyDown={(e) => e.key === 'Enter' && !demoMode && void handleSimReply()}
                          />
                          <button type="button" disabled={demoMode} onClick={() => void handleSimReply()}>
                            Send as Customer
                          </button>
                        </div>
                      ) : !demoMode ? (
                        <div className="controls">
                          <input
                            value={agentName}
                            onChange={(e) => setAgentName(e.target.value)}
                            style={{ width: 140 }}
                            aria-label="Operator name"
                          />
                          {detail.handler_mode === 'BOT' ? (
                            <button
                              type="button"
                              className="warn"
                              onClick={() =>
                                void api
                                  .takeover(detail.awb, agentName)
                                  .then(() => selectCase(detail.awb))
                                  .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                              }
                            >
                              Take Over
                            </button>
                          ) : (
                            <button
                              type="button"
                              className="secondary"
                              onClick={() =>
                                void api
                                  .release(detail.awb, agentName)
                                  .then(() => selectCase(detail.awb))
                                  .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                              }
                              disabled={detail.state === 'OPTED_OUT'}
                            >
                              Release to Bot
                            </button>
                          )}
                          <input
                            style={{ flex: 1 }}
                            placeholder={
                              detail.state === 'OPTED_OUT'
                                ? 'Customer opted out (STOP) — messaging blocked'
                                : 'Send human ops reply...'
                            }
                            value={agentMsg}
                            onChange={(e) => setAgentMsg(e.target.value)}
                            disabled={detail.state === 'OPTED_OUT'}
                          />
                          <button
                            type="button"
                            onClick={() =>
                              void api
                                .agentMessage(detail.awb, agentName, agentMsg)
                                .then(() => {
                                  setAgentMsg('');
                                  return selectCase(detail.awb);
                                })
                                .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                            }
                            disabled={detail.state === 'OPTED_OUT' || !agentMsg.trim()}
                          >
                            Send
                          </button>
                        </div>
                      ) : (
                        <div className="banner info" style={{ margin: 0 }}>
                          Read-only demo: Human takeover and outbound messaging are disabled.
                        </div>
                      )}

                      <div style={{ marginTop: 18 }}>
                        <h4>Per-Shipment Event Timeline ({timelineEvents.length})</h4>
                        <div className="table-wrap">
                          <table>
                            <thead>
                              <tr><th>Time</th><th>Event</th><th>Actor</th><th>Summary</th></tr>
                            </thead>
                            <tbody>
                              {timelineEvents.map((ev, i) => (
                                <tr key={i}>
                                  <td style={{ fontSize: 11, whiteSpace: 'nowrap' }}>
                                    {ev.at.slice(0, 19).replace('T', ' ')}
                                  </td>
                                  <td><code>{ev.event_type}</code></td>
                                  <td>{ev.actor}</td>
                                  <td>{ev.summary}</td>
                                </tr>
                              ))}
                              {timelineEvents.length === 0 && (
                                <tr><td colSpan={4} style={{ color: 'var(--muted)' }}>No timeline events yet.</td></tr>
                              )}
                            </tbody>
                          </table>
                        </div>
                      </div>

                      {detail.tms_operations.length > 0 && (
                        <div style={{ marginTop: 18 }}>
                          <div className="row-top" style={{ marginBottom: 8 }}>
                            <h4 style={{ margin: 0 }}>TMS Operations & Idempotency Keys</h4>
                            <button
                              type="button"
                              className="secondary"
                              onClick={() =>
                                void api
                                  .retryTms(detail.awb)
                                  .then(() => selectCase(detail.awb))
                                  .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                              }
                            >
                              Retry Pending
                            </button>
                          </div>
                          <div className="table-wrap">
                            <table>
                              <thead>
                                <tr><th>Type</th><th>Status</th><th>Attempts</th><th>Idempotency Key</th><th>Action</th></tr>
                              </thead>
                              <tbody>
                                {detail.tms_operations.map((op) => (
                                  <tr key={op.id}>
                                    <td>{op.operation_type}</td>
                                    <td><span className={`badge ${statusBadgeClass(op.status)}`}>{op.status}</span></td>
                                    <td>{op.attempt_count}</td>
                                    <td style={{ fontFamily: 'monospace', fontSize: 11 }}>{op.idempotency_key}</td>
                                    <td>
                                      {op.status === 'UNCERTAIN_WRITE' && (
                                        <button
                                          type="button"
                                          className="secondary"
                                          onClick={() =>
                                            void api
                                              .reconcileTmsOp(op.id)
                                              .then(() => selectCase(detail.awb))
                                              .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                                          }
                                        >
                                          Reconcile
                                        </button>
                                      )}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            </>
          )}

          {tab === 'tms_ops' && (
            <div className="card">
              <div className="controls" style={{ marginBottom: 12 }}>
                <h3 style={{ margin: 0, flex: 1 }}>Global TMS Operations Queue</h3>
                <select value={opStatusFilter} onChange={(e) => setOpStatusFilter(e.target.value)}>
                  <option value="">All statuses</option>
                  <option value="UNCERTAIN_WRITE">UNCERTAIN_WRITE</option>
                  <option value="AWAITING_TMS">AWAITING_TMS</option>
                  <option value="RETRYING">RETRYING</option>
                  <option value="FAILED">FAILED</option>
                  <option value="DLQ">DLQ</option>
                  <option value="SUCCEEDED">SUCCEEDED</option>
                  <option value="CANCELLED">CANCELLED</option>
                </select>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>AWB</th><th>Type</th><th>Status</th><th>Attempts</th><th>Last Error</th><th>Action</th></tr>
                  </thead>
                  <tbody>
                    {tmsOps.map((op) => (
                      <tr key={op.id}>
                        <td>{op.awb}</td>
                        <td>{op.operation_type}</td>
                        <td><span className={`badge ${statusBadgeClass(op.status)}`}>{op.status}</span></td>
                        <td>{op.attempt_count}</td>
                        <td style={{ fontSize: 12, color: 'var(--muted)' }}>{op.last_error || '—'}</td>
                        <td>
                          {op.status === 'UNCERTAIN_WRITE' && (
                            <button
                              type="button"
                              className="secondary"
                              onClick={() =>
                                void api
                                  .reconcileTmsOp(op.id)
                                  .then(refresh)
                                  .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                              }
                            >
                              Reconcile
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                    {tmsOps.length === 0 && (
                      <tr><td colSpan={6} style={{ color: 'var(--muted)' }}>No TMS operations recorded.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === 'brands' && (
            <>
              <div className="card" style={{ marginBottom: 16 }}>
                <h3>Create or Update Brand Policy</h3>
                <div className="form-grid">
                  <div>
                    <label className="field-label">Brand Slug</label>
                    <input
                      style={{ width: '100%' }}
                      placeholder="e.g. Snitch"
                      value={brandNameInput}
                      onChange={(e) => setBrandNameInput(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="field-label">Display Name</label>
                    <input
                      style={{ width: '100%' }}
                      placeholder="e.g. Snitch Apparel"
                      value={brandDisplayInput}
                      onChange={(e) => setBrandDisplayInput(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="field-label">Tone</label>
                    <select style={{ width: '100%' }} value={brandToneInput} onChange={(e) => setBrandToneInput(e.target.value)}>
                      <option value="friendly">friendly</option>
                      <option value="concise">concise</option>
                      <option value="formal">formal</option>
                    </select>
                  </div>
                  <div>
                    <label className="field-label">Allowed Actions (comma-separated)</label>
                    <input
                      style={{ width: '100%' }}
                      value={brandActionsInput}
                      onChange={(e) => setBrandActionsInput(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="field-label">Supported Languages</label>
                    <input
                      style={{ width: '100%' }}
                      value={brandLangsInput}
                      onChange={(e) => setBrandLangsInput(e.target.value)}
                    />
                  </div>
                </div>
                <div className="controls">
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
                    <input
                      type="checkbox"
                      checked={brandVoiceEnabled}
                      onChange={(e) => setBrandVoiceEnabled(e.target.checked)}
                    />
                    Enable Outbound Voice Fallback
                  </label>
                  <button type="button" onClick={() => void handleSaveBrand()}>
                    Save Brand Policy
                  </button>
                </div>
              </div>

              <div className="card">
                <h3>Configured Brand Policies (Isolated Runtime Enforcement)</h3>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr><th>Brand</th><th>Tone</th><th>Allowed Actions</th><th>Languages</th><th>Voice</th><th>Restrictions</th><th>Actions</th></tr>
                    </thead>
                    <tbody>
                      {brands.map((b) => (
                        <tr key={b.id}>
                          <td>
                            <strong>{b.display_name}</strong>
                            <div className="row-sub">{b.brand_name}</div>
                          </td>
                          <td>{b.tone}</td>
                          <td>{b.allowed_actions.join(', ')}</td>
                          <td>{b.supported_languages.join(', ')}</td>
                          <td>
                            <span className={`badge ${b.voice_enabled ? 'ok' : 'info'}`}>
                              {b.voice_enabled ? `On (${b.voice_languages.join('/')})` : 'Off'}
                            </span>
                          </td>
                          <td style={{ fontSize: 11 }}>{JSON.stringify(b.restrictions)}</td>
                          <td>
                            <div className="controls">
                              <button
                                type="button"
                                className="secondary"
                                onClick={() => {
                                  setBrandNameInput(b.brand_name);
                                  setBrandDisplayInput(b.display_name);
                                  setBrandToneInput(b.tone);
                                  setBrandActionsInput(b.allowed_actions.join(', '));
                                  setBrandLangsInput(b.supported_languages.join(', '));
                                  setBrandVoiceEnabled(b.voice_enabled);
                                }}
                              >
                                Edit
                              </button>
                              <button
                                type="button"
                                className="danger"
                                onClick={() =>
                                  void api
                                    .deactivateBrand(b.brand_name)
                                    .then(() => {
                                      setNotice(`Deactivated ${b.brand_name}.`);
                                      return refresh();
                                    })
                                    .catch((e) => setError(e instanceof Error ? e.message : String(e)))
                                }
                              >
                                Deactivate
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                      {brands.length === 0 && (
                        <tr><td colSpan={7} style={{ color: 'var(--muted)' }}>Loading brand configs...</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}

          {tab === 'voice' && (
            <div className="card">
              <h3>Outbound Voice Recovery Calls (Twilio Adapter)</h3>
              <p style={{ color: 'var(--text-secondary)', fontSize: 13, marginTop: 0 }}>
                Optional Twilio Programmable Voice integration (requires <code>VOICE_PROVIDER=twilio</code> and <code>TWILIO_*</code> env vars). Calls are idempotent, respect <code>STOP</code> opt-outs, and persist outcomes to the shipment timeline.
              </p>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>AWB</th><th>Language</th><th>Status</th><th>Response</th><th>Call SID</th><th>Attempts</th><th>Error</th></tr>
                  </thead>
                  <tbody>
                    {voiceCalls.map((vc) => (
                      <tr key={vc.id}>
                        <td>{vc.awb}</td>
                        <td>{vc.language}</td>
                        <td><span className={`badge ${statusBadgeClass(vc.status)}`}>{vc.status}</span></td>
                        <td>{vc.customer_response || '—'}</td>
                        <td style={{ fontFamily: 'monospace', fontSize: 11 }}>{vc.provider_call_sid || '—'}</td>
                        <td>{vc.attempt_count}</td>
                        <td style={{ fontSize: 12, color: 'var(--muted)' }}>{vc.last_error || '—'}</td>
                      </tr>
                    ))}
                    {voiceCalls.length === 0 && (
                      <tr><td colSpan={7} style={{ color: 'var(--muted)' }}>No outbound voice calls recorded yet.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === 'audit' && (
            <div className="card">
              <h3>Recent Audit Logs</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>Time</th><th>Entity</th><th>Actor</th><th>Action</th><th>Metadata</th></tr>
                  </thead>
                  <tbody>
                    {auditLogs.map((a) => (
                      <tr key={a.id}>
                        <td style={{ fontSize: 11, whiteSpace: 'nowrap' }}>
                          {a.created_at.slice(0, 19).replace('T', ' ')}
                        </td>
                        <td>{a.entity_type}: {a.entity_id}</td>
                        <td>{a.actor}</td>
                        <td><code>{a.action}</code></td>
                        <td style={{ fontSize: 11, color: 'var(--muted)' }}>{JSON.stringify(a.metadata)}</td>
                      </tr>
                    ))}
                    {auditLogs.length === 0 && (
                      <tr><td colSpan={5} style={{ color: 'var(--muted)' }}>No audit entries yet.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === 'costs' && costs && (
            <div className="card">
              <h3>Operating Costs (Actual vs Estimated — INR)</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>Category</th><th>Status</th><th>Actual (INR)</th><th>Estimated (INR)</th></tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td>AI / LLM</td>
                      <td><span className={`badge ${statusBadgeClass(costs.ai_cost_status || 'UNMEASURED')}`}>{costs.ai_cost_status || 'UNMEASURED_OR_DISABLED'}</span></td>
                      <td>₹{costs.actual_ai_inr.toFixed(4)}</td>
                      <td>₹{costs.estimated_ai_inr.toFixed(4)}</td>
                    </tr>
                    <tr>
                      <td>Communication</td>
                      <td><span className={`badge ${statusBadgeClass(costs.communication_cost_status || 'UNMEASURED')}`}>{costs.communication_cost_status || 'UNMEASURED_OR_DISABLED'}</span></td>
                      <td>₹{costs.actual_communication_inr.toFixed(4)}</td>
                      <td>₹{costs.estimated_communication_inr.toFixed(4)}</td>
                    </tr>
                    <tr>
                      <td>Infrastructure</td>
                      <td><span className={`badge ${statusBadgeClass(costs.infra_cost_status || 'UNMEASURED')}`}>{costs.infra_cost_status || 'UNMEASURED_OR_DISABLED'}</span></td>
                      <td>₹{costs.actual_infra_inr.toFixed(4)}</td>
                      <td>₹{costs.estimated_infra_inr.toFixed(4)}</td>
                    </tr>
                    <tr>
                      <th>Total</th>
                      <th>—</th>
                      <th>₹{costs.total_actual_inr.toFixed(4)}</th>
                      <th>₹{costs.total_estimated_inr.toFixed(4)}</th>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p style={{ marginTop: 12, fontSize: 13 }}>
                Rescued shipments: <strong>{costs.rescued_shipments}</strong> · Cost/rescued (Actual):{' '}
                <strong>{costs.cost_per_rescued_actual_inr !== null ? `₹${costs.cost_per_rescued_actual_inr.toFixed(2)}` : 'N/A'}</strong> · Cost/rescued (Combined):{' '}
                <strong>{costs.cost_per_rescued_combined_inr !== null ? `₹${costs.cost_per_rescued_combined_inr.toFixed(2)}` : 'N/A'}</strong>
              </p>
              <p style={{ color: 'var(--muted)', fontSize: 12, marginBottom: 0 }}>{costs.notes}</p>
            </div>
          )}

          {tab === 'eval' && (
            <div className="card">
              <div className="row-top" style={{ marginBottom: 12 }}>
                <h3 style={{ margin: 0 }}>300-Conversation Gold Evaluation Harness</h3>
                <button
                  type="button"
                  disabled={evalRunning}
                  onClick={() => void handleRunEval()}
                >
                  {evalRunning ? 'Running 300-Conv Eval...' : 'Run 300-Conv Eval'}
                </button>
              </div>
              {evalRunning && (
                <div className="banner info">
                  Running all 300 gold conversations through the backend engine (typically ~10–15 seconds)...
                </div>
              )}
              {evalSuccess && <div className="banner success">{evalSuccess}</div>}
              {!evalData ? (
                <p style={{ color: 'var(--muted)' }}>
                  No eval run saved yet. Click &quot;Run 300-Conv Eval&quot; when sample_conversations.jsonl is mounted under data/raw/.
                </p>
              ) : (
                <>
                  <div className="grid-kpi">
                    <div className="card">
                      <div className="kpi-label">E2E Recovery (Mocked TMS)</div>
                      <div className="kpi-value" style={{ color: 'var(--ok)' }}>{evalData.action_accuracy}%</div>
                    </div>
                    <div className="card">
                      <div className="kpi-label">Passed</div>
                      <div className="kpi-value">{evalData.passed_cases} / {evalData.total_cases}</div>
                    </div>
                    <div className="card">
                      <div className="kpi-label">Opt-Out Compliance</div>
                      <div className="kpi-value">{evalData.opt_out_pass_rate}%</div>
                    </div>
                    <div className="card">
                      <div className="kpi-label">Invalid Pincode Reject</div>
                      <div className="kpi-value">{evalData.pincode_reject_pass_rate}%</div>
                    </div>
                    <div className="card">
                      <div className="kpi-label">No Promise Leaks</div>
                      <div className="kpi-value">{evalData.no_promise_pass_rate}%</div>
                    </div>
                  </div>
                  {evalData.summary?.confusion_matrix && (
                    <div style={{ marginTop: 12 }}>
                      <h4>Confusion Matrix (Gold → Predicted)</h4>
                      <div className="table-wrap">
                        <table>
                          <thead>
                            <tr><th>Gold Action</th><th>Predicted Distribution</th></tr>
                          </thead>
                          <tbody>
                            {Object.entries(evalData.summary.confusion_matrix).map(([gold, preds]) => (
                              <tr key={gold}><td>{gold}</td><td><code>{JSON.stringify(preds)}</code></td></tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
