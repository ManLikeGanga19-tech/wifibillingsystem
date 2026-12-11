import { useState } from 'react';
import { KeyRound, LogOut, Mail, Search, ShieldCheck, Unlock, UserCheck } from 'lucide-react';
import {
  ApiError,
  api,
  dt,
  num,
  type LoginAction,
  type LoginAttemptRow,
  type LoginDiagnosis,
  type LoginFinding,
} from '../api/client';
import { Badge, Btn, Empty, ErrorBox, Panel, RefreshBtn, Spinner, toast, useLoad, type Tone } from '../components/ui';

/**
 * Logins: "I can't log in", answered without a shell.
 *
 * The login box tells everyone the same vague thing, on purpose. Here support sees the
 * real reason: wrong password, deactivated, locked out, an email that isn't on any account,
 * a suspended ISP. And the owner can fix it: unlock, reactivate, sign out everywhere, email
 * a reset link, or set a temporary password. Every action needs a reason and is audited.
 */

const LEVEL_TONE: Record<LoginFinding['level'], Tone> = { error: 'red', warn: 'amber', info: 'gray', ok: 'green' };
const sel = 'w-auto border border-[#141414]/25 bg-white px-2 py-1.5 text-xs';

const ACTIONS: { key: LoginAction; label: string; icon: typeof Unlock; blurb: string; danger?: boolean }[] = [
  { key: 'clear-lockout', label: 'Clear lockout', icon: Unlock, blurb: 'Lifts the 15-minute lock after 10 failed attempts.' },
  { key: 'reactivate', label: 'Reactivate', icon: UserCheck, blurb: 'Turns a deactivated account back on. Check with the ISP owner first if their own staff member was switched off on purpose.' },
  { key: 'send-reset-link', label: 'Email reset link', icon: Mail, blurb: 'Emails a 30-minute, single-use link to the address on the account.' },
  { key: 'revoke-sessions', label: 'Sign out everywhere', icon: LogOut, blurb: 'Ends every session on every device, and voids any reset links already sent.' },
  { key: 'temp-password', label: 'Set temporary password', icon: KeyRound, danger: true, blurb: 'Sets a password you read to them over the phone, AFTER confirming who they are on the number on file. They must change it at sign-in. They are emailed (without the password), every session ends, and it is shown to you once.' },
];

function AttemptRows({ rows, showWho }: { rows: LoginAttemptRow[]; showWho: boolean }) {
  if (rows.length === 0) return <Empty message="No sign-in attempts in this window." />;
  return (
    <div className="divide-y divide-[#141414]/10">
      {rows.map((a) => (
        <div key={a.id} className="py-2 flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="text-[11px] tnum whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>{dt(a.at)}</span>
          <Badge tone={a.outcome === 'success' || a.outcome === 'reset_completed' ? 'green' : a.failed ? 'red' : 'gray'}>
            {a.outcome_label}
          </Badge>
          {showWho && <span className="text-xs font-mono font-bold break-all">{a.identifier}</span>}
          {showWho && a.operator && <span className="text-[11px]" style={{ color: 'var(--text-secondary)' }}>{a.operator}</span>}
          {a.channel === 'token' && <Badge tone="amber">API token</Badge>}
          <span className="text-[11px] font-mono" style={{ color: 'var(--text-secondary)' }}>{a.ip ?? '-'}</span>
          <span className="text-[10px] truncate max-w-[22rem]" style={{ color: 'var(--text-muted)' }} title={a.user_agent}>
            {a.host}
            {a.user_agent ? ` · ${a.user_agent}` : ''}
          </span>
        </div>
      ))}
    </div>
  );
}

function ActionDialog({
  diag,
  action,
  onClose,
  onDone,
}: {
  diag: LoginDiagnosis;
  action: (typeof ACTIONS)[number];
  onClose: () => void;
  onDone: () => void;
}) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [temp, setTemp] = useState<string | null>(null);
  const acct = diag.account!;

  const submit = async () => {
    if (busy || reason.trim().length < 5) return;
    setBusy(true);
    try {
      const r = await api.loginAction(acct.id, action.key, reason.trim());
      if (r.temporary_password) {
        setTemp(r.temporary_password);
      } else {
        toast('green', r.detail);
        onDone();
      }
    } catch (e) {
      toast(
        'red',
        e instanceof ApiError && e.status === 403
          ? 'Only the platform owner can change accounts.'
          : e instanceof Error
            ? e.message
            : 'That did not work.',
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div className="w-full max-w-md border p-5" style={{ background: 'var(--surface-1)', borderColor: 'var(--hairline-strong)' }}>
        <p className="text-sm font-bold">
          {action.label}: {acct.name || acct.phone}
        </p>
        {temp ? (
          <>
            <p className="mt-2 text-xs leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
              Read this to them now. It is not shown again, and they must change it when they sign in at{' '}
              <span className="font-mono">{acct.console_url}</span>.
            </p>
            <p className="mt-3 text-center text-lg font-mono font-bold tracking-wider select-all border border-[#141414]/25 py-2">{temp}</p>
            <div className="mt-4 flex justify-end">
              <Btn variant="dark" onClick={onDone}>Done</Btn>
            </div>
          </>
        ) : (
          <>
            <p className="mt-2 text-xs leading-relaxed" style={{ color: 'var(--text-secondary)' }}>{action.blurb}</p>
            <label className="mt-4 block">
              <span className="text-[11px] uppercase tracking-wider" style={{ color: 'var(--text-muted)' }}>Reason (audited)</span>
              <input
                autoFocus
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && submit()}
                placeholder="Owner called from 0712… and confirmed identity"
                className="mt-1 w-full"
              />
            </label>
            <div className="mt-4 flex justify-end gap-2">
              <Btn onClick={onClose}>Cancel</Btn>
              <Btn variant={action.danger ? 'danger' : 'dark'} onClick={submit} disabled={busy || reason.trim().length < 5}>
                {busy ? 'Working…' : action.label}
              </Btn>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function Diagnosis({ q, onChanged }: { q: string; onChanged: () => void }) {
  const { data, error, reload } = useLoad(() => api.loginLookup(q), [q]);
  const [acting, setActing] = useState<(typeof ACTIONS)[number] | null>(null);
  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (!data) return <Spinner />;
  const acct = data.account;

  const relevant = (k: LoginAction) => {
    if (!acct) return false;
    if (k === 'clear-lockout') return data.lockout.failures > 0;
    if (k === 'reactivate') return !acct.is_active;
    if (k === 'send-reset-link') return acct.is_active && !!acct.email;
    return true;
  };

  return (
    <div className="space-y-4 mt-4">
      {acct && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1 text-xs">
          <p><span style={{ color: 'var(--text-muted)' }}>Account</span> <b>{acct.name || '(no name)'}</b> · {acct.role_label}</p>
          <p><span style={{ color: 'var(--text-muted)' }}>ISP</span> {acct.operator ? `${acct.operator.name} (${acct.operator.status})` : 'Platform'}</p>
          <p className="font-mono"><span className="font-sans" style={{ color: 'var(--text-muted)' }}>Phone</span> {acct.phone}</p>
          <p className="font-mono break-all"><span className="font-sans" style={{ color: 'var(--text-muted)' }}>Email</span> {acct.email || '-'}</p>
          <p><span style={{ color: 'var(--text-muted)' }}>Last sign-in</span> {acct.last_login ? dt(acct.last_login) : 'never'}</p>
          <p className="font-mono break-all"><span className="font-sans" style={{ color: 'var(--text-muted)' }}>Signs in at</span> {acct.console_url}</p>
          <p>
            <span style={{ color: 'var(--text-muted)' }}>2FA</span>{' '}
            {acct.mfa_enrolled ? <ShieldCheck className="inline h-3.5 w-3.5 text-[#228B22]" /> : 'not set up'}
          </p>
          <p>
            <span style={{ color: 'var(--text-muted)' }}>Failed attempts now</span>{' '}
            <span className="tnum">{num(data.lockout.failures)}/{data.lockout.threshold}</span>
          </p>
        </div>
      )}

      <div className="space-y-1.5">
        {data.findings.map((f) => (
          <div key={f.code} className="flex items-start gap-2 border border-[#141414]/15 px-3 py-2">
            <Badge tone={LEVEL_TONE[f.level]}>{f.level === 'ok' ? 'ok' : f.level}</Badge>
            <span className="text-xs leading-snug">{f.text}</span>
          </div>
        ))}
      </div>

      {acct && acct.manageable && (
        <div className="flex flex-wrap gap-2">
          {ACTIONS.filter((a) => relevant(a.key)).map((a) => (
            <Btn key={a.key} variant={a.danger ? 'danger' : undefined} onClick={() => setActing(a)} title={a.blurb}>
              <a.icon className="h-3.5 w-3.5" /> {a.label}
            </Btn>
          ))}
        </div>
      )}
      {acct && !acct.manageable && (
        <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>Platform staff accounts are not managed from this panel.</p>
      )}

      <div>
        <p className="text-[11px] uppercase tracking-wider mb-1" style={{ color: 'var(--text-muted)' }}>
          Their sign-in attempts (last 30 days)
        </p>
        <AttemptRows rows={data.attempts} showWho={false} />
      </div>

      {acting && (
        <ActionDialog
          diag={data}
          action={acting}
          onClose={() => setActing(null)}
          onDone={() => {
            setActing(null);
            reload();
            onChanged();
          }}
        />
      )}
    </div>
  );
}

export default function LoginsPanel() {
  const [draft, setDraft] = useState('');
  const [q, setQ] = useState('');
  const [hours, setHours] = useState(24);
  const [outcome, setOutcome] = useState('failed');
  const { data, error, reload } = useLoad(() => api.loginFeed(hours, outcome), [hours, outcome]);

  return (
    <div className="space-y-5">
      <Panel
        title="Why can't they sign in?"
        subtitle="Search the phone or email they're typing. You see the real reason the login box hides from them."
      >
        <form
          className="flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            setQ(draft.trim());
          }}
        >
          <input className={`${sel} w-72`} placeholder="0712… or owner@isp.co.ke" value={draft} onChange={(e) => setDraft(e.target.value)} />
          <Btn type="submit" title="Look up">
            <Search className="h-3.5 w-3.5" /> Look up
          </Btn>
        </form>
        {q && <Diagnosis q={q} onChanged={reload} />}
      </Panel>

      <Panel
        title="Sign-in attempts"
        subtitle={
          data
            ? `Every ISP, last ${data.hours === 1 ? 'hour' : data.hours === 24 ? '24 h' : '7 days'}: ${num(data.totals.attempts)} attempts, ${num(data.totals.failed)} failed, ${num(data.totals.succeeded)} signed in.`
            : 'Every ISP.'
        }
        right={
          <div className="flex items-center gap-2">
            <select className={sel} value={outcome} onChange={(e) => setOutcome(e.target.value)}>
              <option value="failed">Failed</option>
              <option value="success">Signed in</option>
              <option value="locked_out">Locked out</option>
              <option value="reset_requested">Reset requested</option>
              <option value="all">All</option>
            </select>
            <select className={sel} value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              <option value={1}>Last hour</option>
              <option value={24}>Last 24 h</option>
              <option value={168}>Last 7 days</option>
            </select>
            <RefreshBtn onClick={reload} />
          </div>
        }
      >
        {error ? (
          <ErrorBox message={error} onRetry={reload} />
        ) : !data ? (
          <Spinner />
        ) : (
          <>
            {(data.top_ips.length > 0 || data.top_identifiers.length > 0) && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mb-4">
                <div>
                  <p className="text-[11px] uppercase tracking-wider mb-1" style={{ color: 'var(--text-muted)' }}>Most-failed logins</p>
                  {data.top_identifiers.map((t) => (
                    <button
                      key={t.identifier}
                      onClick={() => {
                        setDraft(t.identifier);
                        setQ(t.identifier);
                      }}
                      className="flex w-full justify-between text-xs font-mono py-0.5 hover:underline cursor-pointer"
                      title="Look this up"
                    >
                      <span className="break-all text-left">{t.identifier}</span>
                      <span className="tnum">{num(t.n)}</span>
                    </button>
                  ))}
                </div>
                <div>
                  <p className="text-[11px] uppercase tracking-wider mb-1" style={{ color: 'var(--text-muted)' }}>
                    Noisiest IPs (one IP failing on many accounts = password spraying)
                  </p>
                  {data.top_ips.map((t) => (
                    <p key={t.ip} className="flex justify-between text-xs font-mono py-0.5">
                      <span>{t.ip}</span>
                      <span className="tnum">
                        {num(t.n)} fails · {num(t.accounts)} account{t.accounts === 1 ? '' : 's'}
                        {t.accounts >= 5 && <Badge tone="red">spray?</Badge>}
                      </span>
                    </p>
                  ))}
                </div>
              </div>
            )}
            <AttemptRows rows={data.attempts} showWho />
          </>
        )}
      </Panel>
    </div>
  );
}
