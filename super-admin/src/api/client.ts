/**
 * Platform Control API client.
 *
 * Talks to the same Django backend as the ISP console, but only ever calls
 * /platform/* endpoints — this app has no business reading a single ISP's data
 * directly. The one exception is impersonation, which is an explicit, audited,
 * time-boxed grant rather than a silent header flip.
 *
 * NO BROWSER STORAGE. Auth lives in server-set httpOnly cookies (see auth.ts).
 */

import { request } from './auth';

export { ApiError, login, logout } from './auth';

const get = <T,>(p: string) => request<T>(p);
const post = <T,>(p: string, body?: unknown) =>
  request<T>(p, { method: 'POST', body: body ? JSON.stringify(body) : undefined });
const patch = <T,>(p: string, body: unknown) =>
  request<T>(p, { method: 'PATCH', body: JSON.stringify(body) });
const del = (p: string) => request<void>(p, { method: 'DELETE' });

// ---- types ------------------------------------------------------------------

type Money = string | number;

/** The platform (cross-tenant) AI key + platform-wide rate limit. */
export interface PlatformAISettings {
  provider: 'claude' | 'openai';
  has_key: boolean;
  key_preview: string;
  enabled: boolean;
  rate_limit_per_min: number;
  env_fallback_available: boolean;
}
export interface PlatformAISettingsInput {
  provider: 'claude' | 'openai';
  api_key: string;
  enabled: boolean;
  rate_limit_per_min: number;
}
/** The docs-gaps report — cross-tenant, anonymised assistant analytics. */
export interface DocsGaps {
  days: number;
  total_questions: number;
  grounded: number;
  unanswered: number;
  grounded_rate: number | null;
  top_topics: { topic: string; count: number; answered: number }[];
  gaps: { topic: string; count: number }[];
  thumbs_down: { topic: string; count: number }[];
  ai_cost_kes: string;
  pro_revenue_kes: string;
  ai_margin_kes: string;
}

export interface Page<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export interface Me {
  id: number;
  name: string;
  phone: string;
  role: string;
  is_platform_staff: boolean;
  is_read_only: boolean;
  operator: { slug: string; name: string } | null;
}

export interface Kpis {
  scope: 'all_isps';
  mrr: Money;
  arr: Money;
  earnings_month: Money;
  revenue_by_stream: Record<string, Money>;
  transaction_costs_month: Money;
  net_margin_month: Money;
  margin_pct: number;
  gross_volume_month: Money;
  float_held: Money;
  tenants_active: number;
  tenants_total: number;
  new_tenants_30d: number;
  routers_online: number;
  routers_total: number;
  active_sessions: number;
  alerts: {
    pending_approvals: number;
    trials_expiring_7d: number;
    payouts_pending: number;
    payouts_stale_2d: number;
    unmatched_payments: number;
    routers_offline: number;
  };
}

export interface SeriesPoint {
  date: string;
  gross_volume: Money;
  earnings: Money;
  transaction_costs: Money;
  net_margin: Money;
  new_tenants: number;
}

export interface PnlRow {
  id: number;
  slug: string;
  name: string;
  status: string;
  is_platform_owned: boolean;
  in_trial: boolean;
  gross_collected: Money;
  revenue: Money;
  transaction_costs: Money;
  net_margin: Money;
  margin_pct: number;
  wallet_balance: Money;
  pppoe_users: number;
}

export interface Pnl {
  totals: { revenue: Money; transaction_costs: Money; net_margin: Money };
  tenants: PnlRow[];
}

export interface MrrMonth {
  month: string; // "YYYY-MM"
  mrr: Money;
  new: Money;
  expansion: Money;
  contraction: Money;
  churned: Money;
  net: Money;
  new_tenants: number; // MRR-based: ISPs that started paying this month
  // Precise, status-based tenant counts — from real activation/suspension events, not the
  // MRR heuristic, so a billing-timing gap no longer masks as a lost ISP.
  active_tenants: number; // live at the start of the month (the churn denominator)
  activated_tenants: number;
  churned_tenants: number;
  tenant_churn_rate: number | null;
}
export interface MrrMover {
  operator: number;
  name: string;
  delta: Money;
  mrr: Money;
  bucket: 'new' | 'expansion' | 'contraction' | 'churned';
}
export interface MrrMovement {
  as_of: string;
  months: MrrMonth[];
  movers: MrrMover[];
}
export interface FunnelStage {
  key: string;
  label: string;
  count: number;
  pct: number | null; // of cohort
  drop_from_prev: number;
}
export interface OnboardingFunnel {
  as_of: string;
  window_days: number | null; // null = all-time
  cohort_size: number;
  stages: FunnelStage[];
  median_days_to_activate: number | null;
  median_days_to_first_payment: number | null;
  stuck: { pending_over_7d: number; activated_no_payment_over_14d: number };
}
export interface RetentionCell {
  offset: number; // months since signup
  retained: number;
  pct: number | null;
}
export interface RetentionCohort {
  cohort: string; // "YYYY-MM" signup month
  size: number;
  cells: RetentionCell[];
}
export interface CohortRetention {
  as_of: string;
  months: number;
  cohorts: RetentionCohort[];
}
export interface Broadcast {
  id: number;
  title: string;
  body: string;
  level: 'info' | 'warning' | 'critical';
  dismissable: boolean;
  is_active: boolean;
  starts_at: string;
  ends_at: string | null;
  created_at: string;
  is_live: boolean;
}
export type BroadcastDraft = {
  title: string;
  body: string;
  level: Broadcast['level'];
  dismissable: boolean;
  ends_at?: string | null;
};
export interface RiskFinding {
  operator: number;
  name: string;
  slug: string;
  signal:
    | 'collection_spike'
    | 'duplicate_identity'
    | 'reactivation_cycling'
    | 'large_payout'
    | 'offboarding_bad_debt';
  severity: 'high' | 'medium' | 'low';
  headline: string;
  detail: Record<string, unknown>;
}
export interface RiskSignals {
  as_of: string;
  counts: { high: number; medium: number; low: number };
  findings: RiskFinding[];
}

export interface UnmatchedSuggestion {
  client_id: number;
  account_number: string;
  full_name: string;
  operator: string;
  confidence: number;
  reason: string;
}

/** One imported M-Pesa / bank statement and how it reconciled. */
export interface StatementImport {
  id: number;
  source: 'mpesa' | 'bank';
  account_label: string;
  filename: string;
  period_start: string | null;
  period_end: string | null;
  closing_balance: Money | null;
  row_count: number;
  new_rows: number;
  summary: {
    matched: number; mismatch: number; unknown: number; ignored: number;
    open_flags: number; duplicates_skipped: number; owed_to_isps: Money;
    money_in: Money; money_out: Money; closing_balance: Money | null;
  };
  uploaded_by: string;
  created_at: string;
}

/** A disagreement between a statement and our books. */
export interface ReconFlag {
  id: number;
  kind: 'missing' | 'mismatch' | 'unknown_in' | 'unknown_out' | 'shortfall';
  kind_label: string;
  isp: string;
  operator_id: number | null;
  reference: string;
  amount: Money;
  detail: string;
  statement_id: number | null;
  detected_at: string;
  resolved_at: string | null;
  resolved_by: string;
  resolution_note: string;
  blocks_withdrawals: boolean;
}

/** Money credited but held until its provider confirms it (payments.verification). */
export interface HeldPayment {
  kind: 'stk' | 'c2b' | 'b2b';
  id: number;
  isp: string;
  amount: Money;
  reference: string;
  phone: string;
  at: string;
  attempts: number;
  note: string;
  gateway: string;
}

export interface UnmatchedPayment {
  id: number;
  trans_id: string;
  typed_account: string;
  amount: Money;
  paid_from: string;
  payer_name: string;
  received_at: string;
  suggestions: UnmatchedSuggestion[];
}

/** The one-time credentials returned when you provision a tenant by hand. */
export interface ProvisionResult {
  slug: string;
  name?: string;
  console_url: string;
  owner_phone: string;
  owner_name?: string;
  temp_password: string;
  status?: string;
  detail?: string;
}

export interface Tenant {
  id: number;
  name: string;
  slug: string;
  status: 'pending' | 'active' | 'suspended';
  is_active: boolean; // false = hard-killed (e.g. offboarding completed)
  owner_name: string;
  contact_phone: string;
  contact_email: string;
  base_fee: string;
  hotspot_commission_pct: string;
  pppoe_user_fee: string;
  setup_fee: string;
  trial_ends_at: string | null;
  approved_at: string | null;
  created_at: string;
  router_count: number;
  staff_count: number;
  offboarding: OffboardingInfo | null;
}

export interface OffboardingInfo {
  id: number;
  reason: string;
  grace_until: string;
  in_grace: boolean;
  snapshot_withdrawable: string; // + = we owe them
  snapshot_owed: string; // + = they owe us
  initiated_at: string;
}

export interface TenantDetail {
  tenant: Tenant;
  in_trial: boolean;
  finance: {
    gross_collected: Money;
    platform_revenue: Money;
    wallet_balance: Money;
    payouts_paid: Money;
    payouts_pending: Money;
  };
  usage: {
    pppoe_billable: number;
    pppoe_total: number;
    routers_total: number;
    routers_online: number;
    transactions: number;
    staff: number;
  };
  recent_activity: AuditRow[];
}

export interface AuditRow {
  id: number;
  action: string;
  actor_name: string;
  actor_phone: string;
  operator_slug: string;
  operator_name: string;
  target_type: string;
  target_id: string;
  metadata: Record<string, unknown>;
  ip_address: string | null;
  created_at: string;
}

export interface Grant {
  id: number;
  actor_name: string;
  operator_slug: string;
  operator_name: string;
  reason: string;
  started_at: string;
  expires_at: string;
  ended_at: string | null;
  ip_address: string | null;
  is_live: boolean;
}

export interface SearchResults {
  q: string;
  total: number;
  results: {
    tenants?: { id: number; slug: string; name: string; status: string }[];
    transactions?: {
      id: number;
      tenant: string;
      phone: string;
      amount: Money;
      status: string;
      mpesa_receipt: string;
      created_at: string;
    }[];
    c2b_payments?: {
      id: number;
      tenant: string;
      trans_id: string;
      bill_ref: string;
      msisdn: string;
      amount: Money;
      status: string;
      received_at: string;
    }[];
    pppoe_clients?: {
      id: number;
      tenant: string;
      account_number: string;
      full_name: string;
      phone: string;
      status: string;
      plan: string;
    }[];
    subscribers?: { id: number; tenant: string; phone: string; name: string }[];
    routers?: { id: number; tenant: string; name: string; host: string; status: string }[];
    topups?: {
      id: number;
      tenant: string;
      channel: string;
      phone: string;
      amount: Money;
      status: string;
      mpesa_receipt: string;
      created_at: string;
    }[];
  };
}

/** Which kind of payment a trace walks: a hotspot sale, a broadband (C2B) payment, or an
 *  ISP topping up its account with us. */
export type TraceKind = 'hotspot' | 'c2b' | 'topup';

/** ok = done · warn = needs a look · fail = the money stopped here · wait = in progress ·
 *  skip = does not apply to this payment */
export type TraceStepState = 'ok' | 'warn' | 'fail' | 'wait' | 'skip';

export interface TraceStep {
  key: string;
  label: string;
  state: TraceStepState;
  detail: string;
  at: string | null;
  facts: Record<string, unknown>;
}

export interface PaymentTrace {
  kind: TraceKind;
  id: number;
  tenant: { id: number; slug: string; name: string } | null;
  summary: {
    amount: Money;
    phone: string;
    status: string;
    reference: string;
    at: string;
    plan?: string;
    account?: string;
    channel?: string;
  };
  verdict: {
    state: 'ok' | 'attention' | 'stuck' | 'in_progress';
    step: string;
    headline: string;
  };
  steps: TraceStep[];
  events: {
    at: string;
    source: 'audit' | 'lifecycle';
    action: string;
    actor: string;
    detail: Record<string, unknown>;
  }[];
  raw: unknown;
}

export type HealthState = 'ok' | 'warn' | 'crit';

export interface HealthCheck {
  key: string;
  label: string;
  state: HealthState;
  value: number;
  detail: string;
}

export type JobState = 'ok' | 'failing' | 'overdue' | 'never';

export interface Job {
  task: string;
  name: string;
  schedule: string;
  state: JobState;
  last_started_at: string | null;
  last_succeeded_at: string | null;
  last_failed_at: string | null;
  last_error: string;
  last_duration_ms: number | null;
  next_due_at: string | null;
  runs: number;
  failures: number;
}

export interface JobFailure {
  id: number;
  task: string;
  task_id: string;
  args: string;
  error: string;
  traceback: string;
  failed_at: string;
}

export interface JobsReport {
  scheduler: { alive: boolean; last_activity_at: string | null };
  jobs: Job[];
  counts: Record<JobState, number>;
  failures: JobFailure[];
  failures_24h: number;
}

export type MsgChannel = 'sms' | 'email' | 'whatsapp';
export type MsgCause =
  | 'no_balance'
  | 'gateway_credit'
  | 'recipient'
  | 'auth'
  | 'not_connected'
  | 'gateway'
  | 'other';
export type MsgFault = 'platform' | 'isp' | 'data' | '';

export interface MsgGateway {
  own: boolean;
  label: string;
}

export interface MsgRow {
  id: number;
  operator: { id: number; slug: string; name: string };
  channel: MsgChannel;
  category: string;
  campaign_id: number | null;
  recipient: string;
  subject: string;
  body: string;
  status: 'queued' | 'sent' | 'failed';
  stuck: boolean;
  retrying: boolean;
  error: string;
  cause: MsgCause | '';
  fault: MsgFault;
  provider_ref: string;
  created_at: string;
  sent_at: string | null;
  can_resend: boolean;
  resend_blocker: string;
}

export interface MessagesReport {
  window_hours: number;
  since: string;
  stuck_minutes: number;
  channels: { channel: MsgChannel; sent: number; failed: number; queued: number; failure_rate: number | null }[];
  stuck: number;
  retrying: number;
  causes: { cause: MsgCause; label: string; hint: string; count: number }[];
  errors: { error: string; cause: MsgCause; count: number; operators: number; last_at: string }[];
  operators: {
    id: number;
    slug: string;
    name: string;
    sent: number;
    failed: number;
    stuck: number;
    failure_rate: number | null;
    gateways: Record<MsgChannel, MsgGateway>;
    top_error: string;
    top_cause: MsgCause | '';
    sms_balance: Money | null;
  }[];
  messages: MsgRow[];
}

export interface MessagesQuery {
  hours: number;
  status: 'failed' | 'stuck' | 'retrying' | 'queued' | 'sent' | 'all';
  channel: string;
  operator: string;
  cause: string;
  q: string;
}

export interface Health {
  status: HealthState;
  checked_at: string;
  checks: HealthCheck[];
  fleet: {
    total: number;
    online: number;
    offline: number;
    pending: number;
    unknown: number;
    needs_reonboarding: number;
    stale: number;
  };
  workers: { reachable: boolean; count: number; names: string[] };
  money: {
    stuck_payments: number;
    unmatched_payments: number;
    unmatched_value: Money;
    undelivered_service: number;
  };
}

export interface Payout {
  id: number;
  operator_name: string;
  amount: Money;
  /** What reaches the ISP: amount minus the transfer cost. This is what M-Pesa sends. */
  net_amount: Money;
  method: string;
  destination: string;
  /** requested | sending | paid | rejected */
  status: string;
  mpesa_reference: string;
  created_at: string;
  dispatched_at: string | null;
  dispatch_attempts: number;
  /** Why the last send failed or is unclear. Read it before acting. */
  dispatch_error: string;
  /** Sent by the automatic payouts, not by the owner pressing Send. */
  automatic: boolean;
  /** '' = Send through M-Pesa is possible; otherwise the first reason it is not. */
  send_blocked: string;
}

export interface PayoutAutomation {
  auto_send: boolean;
  max_auto_amount: Money;
  daily_auto_limit: Money;
  sent_automatically_today: Money;
  /** The server has the Daraja initiator credentials; without them nothing can be sent. */
  configured: boolean;
  /** Payouts handed to Safaricom and still waiting for an answer. */
  sending: number;
  updated_at: string | null;
}

// ---- endpoints ---------------------------------------------------------------

export const api = {
  /** Also the "am I signed in?" probe — only the server can answer that now. */
  me: () => get<Me>('/me/'),

  kpis: () => get<Kpis>('/platform/kpis/'),
  health: () => get<Health>('/platform/health/'),
  jobs: (task = '') =>
    get<JobsReport>(`/platform/jobs/${task ? `?task=${encodeURIComponent(task)}` : ''}`),
  /** Owner only. Queues one SCHEDULED job now (audited). */
  runJob: (task: string) => post<{ queued: string }>('/platform/jobs/run/', { task }),
  messages: (f: MessagesQuery) =>
    get<MessagesReport>(
      `/platform/messages/?${new URLSearchParams(
        Object.entries(f)
          .filter(([, v]) => v !== '')
          .map(([k, v]) => [k, String(v)]),
      )}`,
    ),
  /** Owner only. Re-queues ONE failed message (audited). */
  resendMessage: (id: number) =>
    post<{ id: number; status: string }>(`/platform/messages/${id}/resend/`, {}),
  /** Why can't this person sign in? Phone (any format) or email. */
  loginLookup: (q: string) =>
    get<LoginDiagnosis>(`/platform/logins/lookup/?q=${encodeURIComponent(q)}`),
  /** Recent sign-in attempts across every ISP. */
  loginFeed: (hours: number, outcome: string) =>
    get<LoginFeed>(`/platform/logins/?hours=${hours}&outcome=${encodeURIComponent(outcome)}`),
  /** Owner only, reason required, audited. */
  loginAction: (userId: number, action: LoginAction, reason: string) =>
    post<{ detail: string; temporary_password?: string }>(
      `/platform/logins/users/${userId}/${action}/`,
      { reason },
    ),
  timeseries: (days: number) =>
    get<{ days: number; series: SeriesPoint[] }>(`/platform/timeseries/?days=${days}`),
  pnl: () => get<Pnl>('/platform/tenant-pnl/'),
  mrrMovement: (months: number) => get<MrrMovement>(`/platform/mrr-movement/?months=${months}`),
  onboardingFunnel: (days: number) =>
    get<OnboardingFunnel>(`/platform/onboarding-funnel/?days=${days}`),
  cohortRetention: (months: number) =>
    get<CohortRetention>(`/platform/cohort-retention/?months=${months}`),
  risk: () => get<RiskSignals>('/platform/risk/'),

  /** Broadcasts shown across every ISP console. Owner-only for writes. */
  broadcasts: {
    list: () => get<Page<Broadcast> | Broadcast[]>('/platform/broadcasts/'),
    create: (body: BroadcastDraft) => post<Broadcast>('/platform/broadcasts/', body),
    update: (id: number, body: Partial<Broadcast>) =>
      patch<Broadcast>(`/platform/broadcasts/${id}/`, body),
    remove: (id: number) => del(`/platform/broadcasts/${id}/`),
  },
  search: (q: string) => get<SearchResults>(`/platform/search/?q=${encodeURIComponent(q)}`),
  /** "I paid and nothing happened": one payment's journey, and where it stopped. */
  trace: (kind: TraceKind, id: number) =>
    get<PaymentTrace>(`/platform/payments/trace/?kind=${kind}&id=${id}`),

  /** Statements vs our books (apps.reconciliation). */
  recon: {
    statements: () =>
      get<{ results: StatementImport[]; covered_until: Record<'mpesa' | 'bank', string | null> }>(
        '/reconciliation/statements/',
      ),
    importStatement: (body: { source: 'mpesa' | 'bank'; filename: string; content: string }) =>
      post<StatementImport>('/reconciliation/statements/', body),
    flags: () => get<{ results: ReconFlag[] }>('/reconciliation/flags/'),
    resolve: (id: number, note: string) =>
      post<ReconFlag>(`/reconciliation/flags/${id}/resolve/`, { note }),
  },

  /** Money held until its provider confirms it; the owner verifies against the statement. */
  held: {
    list: () => get<{ count: number; results: HeldPayment[] }>('/payments/platform/held/'),
    verify: (kind: HeldPayment['kind'], id: number, note: string) =>
      post<{ detail: string }>('/payments/platform/held/verify/', { kind, id, note }),
  },

  /** The unmatched-payments queue: money that landed on a mistyped account number. */
  unmatched: {
    list: () => get<{ count: number; results: UnmatchedPayment[] }>('/payments/platform/unmatched/'),
    resolve: (id: number, clientId: number) =>
      post<{ detail: string; status: string }>(`/payments/platform/unmatched/${id}/resolve/`, {
        client_id: clientId,
      }),
  },

  tenants: {
    list: (page = 1) => get<Page<Tenant>>(`/platform/tenants/?page=${page}`),
    /** Hand-onboard an ISP (skip the marketing signup wizard). Returns the owner's login,
     *  shown once so you can pass it on yourself. */
    provision: (body: { name: string; slug: string; owner_phone: string; owner_name: string }) =>
      post<ProvisionResult>('/platform/tenants/provision/', body),
    /** One click stands up (or refreshes) the read-only demo tenant. */
    createDemo: () => post<ProvisionResult>('/platform/tenants/create-demo/', {}),
    /** Credit (+) or debit (-) a tenant's wallet with an audited reason. Owner-only. */
    adjust: (id: number, amount: string, reason: string) =>
      post<{ detail: string; amount: string }>(`/platform/tenants/${id}/adjust/`, { amount, reason }),
    detail: (id: number) => get<TenantDetail>(`/platform/tenants/${id}/detail_stats/`),
    update: (id: number, body: Partial<Tenant>) => patch<Tenant>(`/platform/tenants/${id}/`, body),
    approve: (id: number) => post<unknown>(`/platform/tenants/${id}/approve/`),
    /** The last resort — a full lockout, always a person's decision. `reason` is recorded
     *  and shown to the ISP (so a non-payer is told to settle, not left guessing). */
    suspend: (id: number, reason: string) =>
      post<unknown>(`/platform/tenants/${id}/suspend/`, { reason }),
    restore: (id: number) => post<unknown>(`/platform/tenants/${id}/restore/`),
    chargeSetup: (id: number) =>
      post<{ charged: boolean; detail: string }>(`/platform/tenants/${id}/charge-setup/`),
    /** Begin offboarding: freeze the console + open a reversible grace window. Owner-only. */
    offboard: (id: number, reason: string) =>
      post<{ detail: string; grace_until: string; snapshot_withdrawable: string; snapshot_owed: string }>(
        `/platform/tenants/${id}/offboard/`, { reason }),
    /** Reinstate a tenant still in its grace window. */
    offboardAbort: (id: number) => post<{ detail: string }>(`/platform/tenants/${id}/offboard-abort/`),
    /** Terminal: tear every subscriber off the router + CANCELLED. `force` skips the grace.
     *  Returns the final settlement — fees recovered from held balance, net paid to the ISP,
     *  and any residual bad debt. */
    offboardComplete: (id: number, force: boolean) =>
      post<{
        detail: string;
        subscribers_torn_down: number;
        fees_recovered: string;
        net_settlement: string;
        residual_owed: string;
      }>(`/platform/tenants/${id}/offboard-complete/`, { force }),
    /** A portable JSON snapshot of the tenant's own data (owner-only; contains PII). */
    exportData: (id: number) => get<Record<string, unknown>>(`/platform/tenants/${id}/export/`),
    /** THE LOST PHONE. Clears an ISP owner's authenticator so they can enrol a new one.
     *  Owner-only, audited, emails them, and freezes their withdrawals for 24h — this
     *  is a human switching off somebody else's second factor, so it is never quiet. */
    resetMfa: (slug: string, reason: string) =>
      post<{ detail: string; freeze_hours: number }>('/platform/reset-mfa/', { slug, reason }),
  },

  audit: {
    list: (params: { tenant?: string; action?: string; page?: number } = {}) => {
      const qs = new URLSearchParams(
        Object.entries(params).filter(([, v]) => v !== undefined && v !== '')
          .map(([k, v]) => [k, String(v)]) as [string, string][]
      ).toString();
      return get<Page<AuditRow>>(`/platform/audit/${qs ? `?${qs}` : ''}`);
    },
    actions: () => get<string[]>('/platform/audit/actions/'),
  },

  impersonation: {
    history: (live?: boolean, page = 1) => {
      const p = new URLSearchParams({ page: String(page) });
      if (live) p.set('live', 'true');
      return get<Page<Grant>>(`/platform/impersonation/?${p.toString()}`);
    },
    /** Opens an AUDITED, time-boxed door into one ISP's console. Reason required. */
    start: (tenant: string, reason: string, minutes = 60) =>
      post<Grant>('/platform/impersonation/start/', { tenant, reason, minutes }),
    end: (tenant?: string) => post<{ ended: number }>('/platform/impersonation/end/', { tenant }),
  },

  payouts: {
    list: (status = '') =>
      get<Page<Payout>>(`/billing/platform/payouts/${status ? `?status=${status}` : ''}`),
    /** We pay the ISP manually (M-Pesa / bank), then record the reference here. */
    markPaid: (id: number, mpesa_reference: string) =>
      post<Payout>(`/billing/platform/payouts/${id}/mark_paid/`, { mpesa_reference }),
    /** Rejecting returns the held funds to the ISP's wallet. */
    reject: (id: number, note: string) =>
      post<Payout>(`/billing/platform/payouts/${id}/reject/`, { note }),
    /** Send through M-Pesa (B2C/B2B) now. Needs the owner's authenticator code. */
    send: (id: number, mfa_code: string) =>
      post<Payout>(`/billing/platform/payouts/${id}/send/`, { mfa_code }),
    /** A send Safaricom never answered, checked against the statement: it did not leave. */
    returnToQueue: (id: number, note: string) =>
      post<Payout>(`/billing/platform/payouts/${id}/return_to_queue/`, { note }),
    automation: () => get<PayoutAutomation>('/billing/platform/payout-automation/'),
    updateAutomation: (body: Partial<PayoutAutomation> & { mfa_code: string }) =>
      patch<PayoutAutomation>('/billing/platform/payout-automation/', body),
  },

  /** The cross-tenant AI key — the shared key every free/Pro tenant rides, rate-limited so a
   *  spike across ISPs can't run up the platform bill. Owner-only. */
  aiSettings: {
    get: () => get<PlatformAISettings>('/platform/ai-settings/'),
    update: (body: Partial<PlatformAISettingsInput>) =>
      patch<PlatformAISettings>('/platform/ai-settings/', body),
  },

  /** The docs-gaps report: what tenants ask and where the assistant had no grounded answer. */
  docsGaps: (days = 30) => get<DocsGaps>(`/platform/ai-docs-gaps/?days=${days}`),
};

// ---- formatting --------------------------------------------------------------

export const ksh = (v: Money | undefined | null, compact = false): string => {
  const n = Number(v ?? 0);
  if (compact && Math.abs(n) >= 1000) {
    return `KSh ${new Intl.NumberFormat('en-KE', {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(n)}`;
  }
  return `KSh ${new Intl.NumberFormat('en-KE', { maximumFractionDigits: 0 }).format(n)}`;
};

export const num = (v: number | undefined | null): string =>
  new Intl.NumberFormat('en-KE').format(Number(v ?? 0));

export const dt = (iso: string | null): string =>
  iso ? new Date(iso).toLocaleString('en-KE', { dateStyle: 'medium', timeStyle: 'short' }) : '—';

export const day = (iso: string): string =>
  new Date(iso).toLocaleDateString('en-KE', { month: 'short', day: 'numeric' });

// ---- login troubleshooting --------------------------------------------------------------

export type LoginAction =
  | 'clear-lockout'
  | 'revoke-sessions'
  | 'reactivate'
  | 'temp-password'
  | 'send-reset-link';

export type LoginOutcome =
  | 'success'
  | 'wrong_password'
  | 'unknown_account'
  | 'inactive_account'
  | 'locked_out'
  | 'reset_requested'
  | 'reset_completed';

export interface LoginAttemptRow {
  id: number;
  at: string;
  identifier: string;
  outcome: LoginOutcome;
  outcome_label: string;
  failed: boolean;
  channel: 'console' | 'token';
  ip: string | null;
  user_agent: string;
  host: string;
  user_id: number | null;
  operator: string | null;
}

export interface LoginFinding {
  level: 'error' | 'warn' | 'info' | 'ok';
  code: string;
  text: string;
}

export interface LoginLockout {
  failures: number;
  threshold: number;
  locked: boolean;
  seconds_left: number | null;
}

export interface LoginDiagnosis {
  query: string;
  identifier: string;
  account: null | {
    id: number;
    name: string;
    phone: string;
    email: string;
    role: string;
    role_label: string;
    is_active: boolean;
    is_platform_staff: boolean;
    must_change_password: boolean;
    mfa_enrolled: boolean;
    last_login: string | null;
    date_joined: string;
    operator: null | { id: number; name: string; slug: string; status: string; is_active: boolean };
    console_url: string;
    manageable: boolean;
  };
  lockout: LoginLockout;
  findings: LoginFinding[];
  attempts: LoginAttemptRow[];
}

export interface LoginFeed {
  hours: number;
  totals: { attempts: number; failed: number; succeeded: number };
  top_identifiers: { identifier: string; n: number }[];
  top_ips: { ip: string; n: number; accounts: number }[];
  attempts: LoginAttemptRow[];
}
