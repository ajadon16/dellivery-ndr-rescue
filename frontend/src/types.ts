export interface OverviewData {
  total_cases: number;
  contacted_count: number;
  resolved_count: number;
  rescued_shipments: number;
  rescued_pct: number;
  median_time_to_resolve_minutes: number | null;
  rto_count: number;
  opt_out_count: number;
  escalated_count: number;
  human_takeover_active: number;
  pending_tms_operations: number;
  uncertain_tms_operations: number;
  by_state: Record<string, number>;
  by_reason: Record<string, number>;
  by_outcome: Record<string, number>;
  by_language: Record<string, number>;
  tms_configured: boolean;
  llm_configured: boolean;
  reminder_policy: {
    reminder_after_minutes: number;
    escalate_after_minutes: number;
    max_reminders: number;
  };
}

export interface CostSummary {
  actual_ai_inr: number;
  actual_communication_inr: number;
  actual_infra_inr: number;
  estimated_ai_inr: number;
  estimated_communication_inr: number;
  estimated_infra_inr: number;
  rescued_shipments: number;
  total_actual_inr: number;
  total_estimated_inr: number;
  cost_per_rescued_actual_inr: number | null;
  cost_per_rescued_estimated_inr: number | null;
  cost_per_rescued_combined_inr: number | null;
  notes: string;
  ai_cost_status?: string;
  communication_cost_status?: string;
  infra_cost_status?: string;
}

export interface NDRCaseListItem {
  id: number;
  ndr_id: string;
  awb: string;
  brand: string;
  reason_code: string;
  courier_remark: string;
  attempt_no: number;
  attempted_at: string;
  payment_mode: string;
  cod_amount: number;
  customer_name_masked: string;
  phone_last4: string;
  city: string;
  pincode: string;
  preferred_language: string | null;
  detected_language: string;
  state: string;
  handler_mode: string;
  assigned_agent: string | null;
  outcome: string | null;
  reminder_count: number;
  escalation_reason: string | null;
  tms_status: string;
  updated_at: string;
}

export interface MessageItem {
  id: number;
  direction: string;
  sender: string;
  language: string;
  body_redacted: string;
  intent: string | null;
  guardrail_flags: Record<string, unknown>;
  used_llm: boolean;
  cost_inr: number;
  created_at: string;
}

export interface TMSOperationItem {
  id: number;
  awb: string;
  operation_type: string;
  idempotency_key: string;
  request_payload: Record<string, unknown>;
  response_status: number | null;
  response_body: Record<string, unknown> | null;
  attempt_count: number;
  status: string;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScheduledJobItem {
  id: number;
  job_type: string;
  run_at: string;
  status: string;
  cancelled_reason: string | null;
  executed_at: string | null;
}

export interface NDRCaseDetail extends NDRCaseListItem {
  address_line1: string;
  address_landmark: string | null;
  items_json: Array<{ sku?: string; name?: string; qty?: number }>;
  pending_action: string | null;
  pending_payload: Record<string, unknown> | null;
  outreach_sent_at: string | null;
  last_customer_reply_at: string | null;
  reminder_sent_at: string | null;
  escalated_at: string | null;
  opted_out_at: string | null;
  resolved_at: string | null;
  tms_timeline_json: unknown[];
  version: number;
  messages: MessageItem[];
  tms_operations: TMSOperationItem[];
  scheduled_jobs: ScheduledJobItem[];
}

export interface TimelineEvent {
  at: string;
  event_type: string;
  actor: string;
  summary: string;
  metadata?: Record<string, unknown>;
}

export interface AuditLogItem {
  id: number;
  entity_type: string;
  entity_id: string;
  actor: string;
  action: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface BrandConfigItem {
  id: number;
  brand_name: string;
  display_name: string;
  tone: string;
  allowed_actions: string[];
  supported_languages: string[];
  custom_messages: Record<string, string>;
  restrictions: Record<string, unknown>;
  voice_enabled: boolean;
  voice_languages: string[];
  max_voice_attempts: number;
}

export interface VoiceCallItem {
  id: number;
  awb: string;
  provider: string;
  provider_call_sid: string | null;
  idempotency_key: string;
  language: string;
  status: string;
  customer_response: string | null;
  attempt_count: number;
  last_error: string | null;
  created_at: string;
}

export interface EvalRunData {
  total_cases: number;
  passed_cases: number;
  action_accuracy: number;
  opt_out_pass_rate: number;
  pincode_reject_pass_rate: number;
  no_promise_pass_rate: number;
  close_politely_pass_rate: number;
  summary?: {
    tms_mode?: string;
    classification_accuracy?: number;
    action_execution_rate?: number;
    mocked_tms_write_back_rate?: number;
    e2e_recovery_rate?: number;
    no_reply_pass_rate?: number;
    by_action?: Record<string, { passed: number; total: number; rate: number }>;
    by_language?: Record<string, { passed: number; total: number; rate: number }>;
    by_reason?: Record<string, { passed: number; total: number; rate: number }>;
    confusion_matrix?: Record<string, Record<string, number>>;
  };
}
