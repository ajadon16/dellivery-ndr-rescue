import { useCallback, useEffect, useState } from 'react';
import { api } from './api';
import type {
  CostSummary,
  EvalRunData,
  NDRCaseDetail,
  NDRCaseListItem,
  OverviewData,
} from './types';

type Tab = 'overview' | 'queue' | 'simulator' | 'costs' | 'eval';

export function App() {
  const [tab, setTab] = useState<Tab>('overview');
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [costs, setCosts] = useState<CostSummary | null>(null);
  const [cases, setCases] = useState<NDRCaseListItem[]>([]);
  const [selectedAwb, setSelectedAwb] = useState<string>('');
  const [detail, setDetail] = useState<NDRCaseDetail | null>(null);
  const [evalData, setEvalData] = useState<EvalRunData | null>(null);
  const [error, setError] = useState<string>('');

  const [stateFilter, setStateFilter] = useState('');
  const [reasonFilter, setReasonFilter] = useState('');
  const [agentName, setAgentName] = useState('Fatima (Ops)');
  const [agentMsg, setAgentMsg] = useState('');
  const [simReply, setSimReply] = useState('');
  const [simReason, setSimReason] = useState('CUSTOMER_NOT_REACHABLE');
  const [simLang, setSimLang] = useState('hinglish');

  const refresh = useCallback(async () => {
    try {
      setError('');
      const [ov, cs, list] = await Promise.all([
        api.overview(),
        api.costs(),
        api.listCases({ state: stateFilter || undefined, reason_code: reasonFilter || undefined }),
      ]);
      setOverview(ov);
      setCosts(cs);
      setCases(list);
      if (selectedAwb) {
        const d = await api.getCase(selectedAwb);
        setDetail(d);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to reach backend API');
    }
  }, [stateFilter, reasonFilter, selectedAwb]);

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
    const d = await api.getCase(awb);
    setDetail(d);
  };

  const handleCreateSim = async () => {
    const created = await api.createSimulatedCase({
      reason_code: simReason,
      language: simLang,
      brand: 'Bewakoof',
      city: 'Mumbai',
      pincode: '400021',
    });
    await refresh();
    await selectCase(created.awb);
    setTab('simulator');
  };

  const handleSimReply = async () => {
    if (!detail || !simReply.trim()) return;
    await api.customerReply(detail.awb, simReply);
    setSimReply('');
    await selectCase(detail.awb);
    await refresh();
  };

  const handleTakeover = async () => {
    if (!detail) return;
    await api.takeover(detail.awb, agentName);
    await selectCase(detail.awb);
  };

  const handleRelease = async () => {
    if (!detail) return;
    await api.release(detail.awb, agentName);
    await selectCase(detail.awb);
  };

  const handleAgentSend = async () => {
    if (!detail || !agentMsg.trim()) return;
    await api.agentMessage(detail.awb, agentName, agentMsg);
    setAgentMsg('');
    await selectCase(detail.awb);
  };

  return (
    <div className="app">
      <header className="header">
        <div>
          <h1>Dellivery NDR Rescue</h1>
          <p>Deterministic-first logistics recovery platform · Idempotent TMS write-back · IST scheduling</p>
        </div>
        <div className="badges">
          <span className={`badge ${overview?.tms_configured ? 'ok' : 'warn'}`}>
            TMS: {overview?.tms_configured ? 'Connected' : 'Unconfigured (Safe Queue)'}
          </span>
          <span className="badge ok">
            Engine: {overview?.llm_configured ? 'Deterministic + LLM' : 'Deterministic (No Key Needed)'}
          </span>
          <button className="secondary" onClick={() => void refresh()}>Refresh</button>
        </div>
      </header>

      {error && <div className="error-banner">{error}</div>}

      <nav className="tabs">
        {(['overview', 'queue', 'simulator', 'costs', 'eval'] as Tab[]).map((t) => (
          <button key={t} className={`tab ${tab === t ? 'active' : ''}`} onClick={() => setTab(t)}>
            {t === 'overview' && 'Overview'}
            {t === 'queue' && 'Ops Queue & Takeover'}
            {t === 'simulator' && 'Customer Chat Simulator'}
            {t === 'costs' && 'Cost Ledger (INR)'}
            {t === 'eval' && '300-Conv Eval'}
          </button>
        ))}
      </nav>

      {tab === 'overview' && overview && (
        <>
          <div className="grid-kpi">
            <div className="card"><div className="kpi-label">Total NDR Cases</div><div className="kpi-value">{overview.total_cases}</div></div>
            <div className="card"><div className="kpi-label">Rescued Shipments</div><div className="kpi-value" style={{ color: 'var(--ok)' }}>{overview.rescued_shipments}</div></div>
            <div className="card"><div className="kpi-label">RTO Marked</div><div className="kpi-value">{overview.rto_count}</div></div>
            <div className="card"><div className="kpi-label">Opted Out (STOP)</div><div className="kpi-value" style={{ color: 'var(--danger)' }}>{overview.opt_out_count}</div></div>
            <div className="card"><div className="kpi-label">Escalated to Ops</div><div className="kpi-value" style={{ color: 'var(--warn)' }}>{overview.escalated_count}</div></div>
            <div className="card"><div className="kpi-label">Pending TMS Writes</div><div className="kpi-value">{overview.pending_tms_operations}</div></div>
          </div>
          <div className="card">
            <h3>Reminder Policy</h3>
            <p style={{ color: 'var(--muted)', fontSize: 13 }}>
              Max {overview.reminder_policy.max_reminders} reminder after{' '}
              <strong>{overview.reminder_policy.reminder_after_minutes} min</strong>; escalate to ops after{' '}
              <strong>{overview.reminder_policy.escalate_after_minutes} min</strong>. Cancelled immediately on reply, resolution, STOP, or human takeover.
            </p>
            <div className="controls">
              <button onClick={() => void handleCreateSim()}>+ Create Demo NDR Case</button>
              <button
                className="secondary"
                disabled={!overview.tms_configured}
                onClick={() => void api.triggerPoll().then(refresh)}
              >
                Poll Live TMS Now
              </button>
            </div>
          </div>
        </>
      )}

      {(tab === 'queue' || tab === 'simulator') && (
        <div className="split">
          <div className="card">
            <div className="controls" style={{ marginBottom: 10 }}>
              <select value={stateFilter} onChange={(e) => setStateFilter(e.target.value)}>
                <option value="">All states</option>
                <option value="NEW">NEW</option>
                <option value="OUTREACH_SENT">OUTREACH_SENT</option>
                <option value="CONFIRM_PENDING">CONFIRM_PENDING</option>
                <option value="REMINDER_SENT">REMINDER_SENT</option>
                <option value="RESOLVED">RESOLVED</option>
                <option value="OPTED_OUT">OPTED_OUT</option>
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
            </div>
            {tab === 'simulator' && (
              <div className="controls" style={{ marginBottom: 10 }}>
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
                <button onClick={() => void handleCreateSim()}>New Sim Case</button>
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
                    <span>{c.state}</span>
                  </div>
                  <div className="row-sub">
                    {c.brand} · {c.reason_code} · {c.detected_language} · {c.handler_mode}
                  </div>
                </div>
              ))}
              {cases.length === 0 && <div className="row-sub">No cases yet. Click "New Sim Case" to start.</div>}
            </div>
          </div>

          <div className="card">
            {!detail ? (
              <p style={{ color: 'var(--muted)' }}>Select an NDR case on the left to inspect its thread, TMS operations, and takeover controls.</p>
            ) : (
              <>
                <div className="row-top">
                  <span>{detail.awb} — {detail.brand} ({detail.city} {detail.pincode})</span>
                  <span className={`badge ${detail.handler_mode === 'HUMAN' ? 'warn' : 'ok'}`}>
                    {detail.handler_mode}{detail.assigned_agent ? `: ${detail.assigned_agent}` : ''}
                  </span>
                </div>
                <div className="row-sub">
                  Customer: {detail.customer_name_masked} (******{detail.phone_last4}) · {detail.reason_code} · ₹{detail.cod_amount} COD
                </div>

                <div className="chat-box">
                  {detail.messages.map((m) => (
                    <div key={m.id} className={`bubble ${m.direction} ${m.sender}`}>
                      <div>{m.body_redacted}</div>
                      <div className="bubble-meta">{m.sender} · {m.language}{m.intent ? ` · ${m.intent}` : ''}</div>
                    </div>
                  ))}
                </div>

                {tab === 'simulator' ? (
                  <div className="controls">
                    <input
                      style={{ flex: 1 }}
                      placeholder="Type as customer (e.g. 'kal shaam ko bhej do', 'STOP', 'Give me 20% discount')"
                      value={simReply}
                      onChange={(e) => setSimReply(e.target.value)}
                      onKeyDown={(e) => e.key === 'Enter' && void handleSimReply()}
                    />
                    <button onClick={() => void handleSimReply()}>Send as Customer</button>
                  </div>
                ) : (
                  <div className="controls">
                    <input value={agentName} onChange={(e) => setAgentName(e.target.value)} style={{ width: 140 }} />
                    {detail.handler_mode === 'BOT' ? (
                      <button className="warn" onClick={() => void handleTakeover()}>Take Over</button>
                    ) : (
                      <button className="secondary" onClick={() => void handleRelease()} disabled={detail.state === 'OPTED_OUT'}>Release to Bot</button>
                    )}
                    <input
                      style={{ flex: 1 }}
                      placeholder="Send human ops reply..."
                      value={agentMsg}
                      onChange={(e) => setAgentMsg(e.target.value)}
                      disabled={detail.state === 'OPTED_OUT'}
                    />
                    <button onClick={() => void handleAgentSend()} disabled={detail.state === 'OPTED_OUT'}>Send</button>
                  </div>
                )}

                {detail.tms_operations.length > 0 && (
                  <div style={{ marginTop: 16 }}>
                    <div className="row-top" style={{ marginBottom: 6 }}>
                      <span>TMS Operations & Idempotency Keys</span>
                      <button className="secondary" onClick={() => void api.retryTms(detail.awb).then(() => selectCase(detail.awb))}>Retry Pending</button>
                    </div>
                    <table>
                      <thead><tr><th>Type</th><th>Status</th><th>Attempts</th><th>Idempotency Key</th></tr></thead>
                      <tbody>
                        {detail.tms_operations.map((op) => (
                          <tr key={op.id}>
                            <td>{op.operation_type}</td>
                            <td>{op.status}</td>
                            <td>{op.attempt_count}</td>
                            <td style={{ fontFamily: 'monospace', fontSize: 11 }}>{op.idempotency_key}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {tab === 'costs' && costs && (
        <div className="card">
          <h3>Operating Costs (Actual vs Estimated — INR)</h3>
          <table>
            <thead><tr><th>Category</th><th>Actual (INR)</th><th>Estimated (INR)</th></tr></thead>
            <tbody>
              <tr><td>AI / LLM</td><td>₹{costs.actual_ai_inr.toFixed(4)}</td><td>₹{costs.estimated_ai_inr.toFixed(4)}</td></tr>
              <tr><td>Communication</td><td>₹{costs.actual_communication_inr.toFixed(4)}</td><td>₹{costs.estimated_communication_inr.toFixed(4)}</td></tr>
              <tr><td>Infrastructure</td><td>₹{costs.actual_infra_inr.toFixed(4)}</td><td>₹{costs.estimated_infra_inr.toFixed(4)}</td></tr>
              <tr><th>Total</th><th>₹{costs.total_actual_inr.toFixed(4)}</th><th>₹{costs.total_estimated_inr.toFixed(4)}</th></tr>
            </tbody>
          </table>
          <p style={{ marginTop: 12, fontSize: 13 }}>
            Rescued shipments: <strong>{costs.rescued_shipments}</strong> · Cost/rescued (Actual):{' '}
            <strong>{costs.cost_per_rescued_actual_inr !== null ? `₹${costs.cost_per_rescued_actual_inr.toFixed(2)}` : 'N/A'}</strong> · Cost/rescued (Combined):{' '}
            <strong>{costs.cost_per_rescued_combined_inr !== null ? `₹${costs.cost_per_rescued_combined_inr.toFixed(2)}` : 'N/A'}</strong>
          </p>
          <p style={{ color: 'var(--muted)', fontSize: 12 }}>{costs.notes}</p>
        </div>
      )}

      {tab === 'eval' && (
        <div className="card">
          <div className="row-top" style={{ marginBottom: 12 }}>
            <h3 style={{ margin: 0 }}>300-Conversation Gold Evaluation Harness</h3>
            <button onClick={() => void api.runEval().then(setEvalData).catch((e) => setError(String(e)))}>
              Run 300-Conv Eval
            </button>
          </div>
          {!evalData ? (
            <p style={{ color: 'var(--muted)' }}>No eval run saved yet. Click "Run 300-Conv Eval" when sample_conversations.jsonl is mounted under data/raw/.</p>
          ) : (
            <>
              <div className="grid-kpi">
                <div className="card"><div className="kpi-label">Action Accuracy</div><div className="kpi-value" style={{ color: 'var(--ok)' }}>{evalData.action_accuracy}%</div></div>
                <div className="card"><div className="kpi-label">Passed</div><div className="kpi-value">{evalData.passed_cases} / {evalData.total_cases}</div></div>
                <div className="card"><div className="kpi-label">Opt-Out Compliance</div><div className="kpi-value">{evalData.opt_out_pass_rate}%</div></div>
                <div className="card"><div className="kpi-label">Invalid Pincode Reject</div><div className="kpi-value">{evalData.pincode_reject_pass_rate}%</div></div>
                <div className="card"><div className="kpi-label">No Promise Leaks</div><div className="kpi-value">{evalData.no_promise_pass_rate}%</div></div>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
