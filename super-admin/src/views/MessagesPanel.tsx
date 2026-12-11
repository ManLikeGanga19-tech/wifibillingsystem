import { useState } from 'react';
import { RotateCcw, Search } from 'lucide-react';
import {
  ApiError,
  api,
  dt,
  ksh,
  num,
  type MessagesQuery,
  type MsgFault,
  type MsgRow,
} from '../api/client';
import { Badge, Btn, Empty, ErrorBox, Panel, RefreshBtn, Spinner, Table, td, toast, useLoad, type Tone } from '../components/ui';

/**
 * Messages: did the SMS / email actually go out, and if not, whose problem is it?
 *
 * "I paid and never got the text", "our expiry warnings stopped": answered here without a
 * shell. Every failure is classified, and blamed on the party who has to act: US (the
 * managed gateway / platform mailer), the ISP (their own gateway, their empty prepaid
 * balance), or the DATA (no usable number on the customer).
 */

const FAULT: Record<Exclude<MsgFault, ''>, { tone: Tone; label: string }> = {
  platform: { tone: 'red', label: 'ours' },
  isp: { tone: 'amber', label: 'ISP' },
  data: { tone: 'gray', label: 'data' },
};
const STATUS_TONE: Record<MsgRow['status'], Tone> = { sent: 'green', failed: 'red', queued: 'amber' };
const CHANNEL_LABEL = { sms: 'SMS', email: 'Email', whatsapp: 'WhatsApp' } as const;

const sel = 'w-auto border border-[#141414]/25 bg-white px-2 py-1.5 text-xs';

export default function MessagesPanel() {
  const [f, setF] = useState<MessagesQuery>({
    hours: 24,
    status: 'failed',
    channel: '',
    operator: '',
    cause: '',
    q: '',
  });
  const [qDraft, setQDraft] = useState('');
  const [open, setOpen] = useState<number | null>(null);
  const { data, error, reload } = useLoad(() => api.messages(f), [JSON.stringify(f)]);
  const set = (patch: Partial<MessagesQuery>) => setF((cur) => ({ ...cur, ...patch }));

  const resend = async (m: MsgRow) => {
    try {
      await api.resendMessage(m.id);
      toast('green', `Queued again to ${m.recipient}. Refresh in a moment to see whether it went.`);
      reload();
    } catch (e) {
      toast(
        'red',
        e instanceof ApiError && e.status === 403
          ? 'Only the platform owner can resend messages.'
          : e instanceof Error
            ? e.message
            : 'Could not resend it.',
      );
    }
  };

  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (!data) return <Spinner />;

  const span = data.window_hours === 1 ? 'last hour' : data.window_hours === 24 ? 'last 24 h' : 'last 7 days';

  return (
    <div className="space-y-5">
      <Panel
        title="SMS & email delivery"
        subtitle={`Across every ISP, ${span}. ${num(data.stuck)} stuck in the queue over ${data.stuck_minutes} min, ${num(data.retrying)} retrying after a gateway error.`}
        right={
          <div className="flex items-center gap-2">
            <select className={sel} value={f.hours} onChange={(e) => set({ hours: Number(e.target.value) })}>
              <option value={1}>Last hour</option>
              <option value={24}>Last 24 h</option>
              <option value={168}>Last 7 days</option>
            </select>
            <RefreshBtn onClick={reload} />
          </div>
        }
      >
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {data.channels.map((c) => {
            const bad = c.failure_rate != null && c.failure_rate >= 20;
            return (
              <button
                key={c.channel}
                onClick={() => set({ channel: f.channel === c.channel ? '' : c.channel })}
                className={`text-left border p-3 cursor-pointer transition ${f.channel === c.channel ? 'border-[#141414] bg-[#f0efec]' : 'border-[#141414]/25 hover:border-[#141414]'}`}
              >
                <p className="text-[11px] uppercase tracking-wider" style={{ color: 'var(--text-muted)' }}>
                  {CHANNEL_LABEL[c.channel]}
                </p>
                <p className="text-lg font-bold tnum" style={{ color: bad ? '#B22222' : undefined }}>
                  {c.failure_rate == null ? '-' : `${c.failure_rate}% failed`}
                </p>
                <p className="text-[11px] tnum" style={{ color: 'var(--text-secondary)' }}>
                  {num(c.sent)} sent · {num(c.failed)} failed · {num(c.queued)} queued
                </p>
              </button>
            );
          })}
        </div>

        {data.causes.length > 0 && (
          <div className="mt-4 space-y-1.5">
            <p className="text-[11px] uppercase tracking-wider" style={{ color: 'var(--text-muted)' }}>
              Why they failed
            </p>
            {data.causes.map((c) => (
              <button
                key={c.cause}
                onClick={() => set({ cause: f.cause === c.cause ? '' : c.cause, status: 'failed' })}
                className={`block w-full text-left border px-3 py-2 cursor-pointer transition ${f.cause === c.cause ? 'border-[#141414] bg-[#f0efec]' : 'border-[#141414]/15 hover:border-[#141414]/60'}`}
              >
                <span className="text-xs font-bold">{c.label}</span>
                <span className="text-xs tnum ml-2" style={{ color: 'var(--text-secondary)' }}>
                  {num(c.count)}
                </span>
                <span className="block text-[11px] mt-0.5 leading-snug" style={{ color: 'var(--text-secondary)' }}>
                  {c.hint}
                </span>
              </button>
            ))}
          </div>
        )}
      </Panel>

      <Panel
        title="ISPs with failures"
        subtitle="Only ISPs with failed or stuck messages. Gateways are what each ISP uses NOW, not necessarily at send time."
      >
        {data.operators.length === 0 ? (
          <Empty message="No ISP has a failed or stuck message in this window." />
        ) : (
          <Table head={['ISP', 'Failed', 'Stuck', 'SMS gateway', 'Email', 'SMS balance', 'Top error']}>
            {data.operators.map((o) => (
              <tr
                key={o.id}
                className={`transition align-top cursor-pointer ${f.operator === o.slug ? 'bg-[#f0efec]' : 'hover:bg-[#f0efec]'}`}
                onClick={() => set({ operator: f.operator === o.slug ? '' : o.slug })}
                title="Show only this ISP's messages"
              >
                <td className={`${td} font-medium`}>{o.name}</td>
                <td className={`${td} tnum`}>
                  {num(o.failed)}
                  {o.failure_rate != null && (
                    <span className="block text-[10px]" style={{ color: 'var(--text-muted)' }}>
                      {o.failure_rate}%
                    </span>
                  )}
                </td>
                <td className={`${td} tnum`}>{o.stuck ? <Badge tone="amber">{num(o.stuck)}</Badge> : '-'}</td>
                <td className={`${td} text-[11px]`}>{o.gateways.sms.label}</td>
                <td className={`${td} text-[11px]`}>{o.gateways.email.label}</td>
                <td className={`${td} tnum text-[11px]`}>
                  {o.sms_balance == null ? (
                    <span style={{ color: 'var(--text-muted)' }}>with their provider</span>
                  ) : (
                    <span style={{ color: Number(o.sms_balance) <= 0 ? '#B22222' : undefined }}>{ksh(o.sms_balance)}</span>
                  )}
                </td>
                <td className={`${td} text-[11px] max-w-[18rem] break-words`} style={{ color: '#B22222' }}>
                  {o.top_error || '-'}
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>

      <Panel
        title="Messages"
        subtitle={'Newest first, up to 100. Search a customer\'s phone or email to answer "I never got the text".'}
      >
        <div className="flex flex-wrap items-center gap-2 mb-3">
          <select className={sel} value={f.status} onChange={(e) => set({ status: e.target.value as MessagesQuery['status'] })}>
            <option value="failed">Failed</option>
            <option value="stuck">Stuck in queue</option>
            <option value="retrying">Retrying</option>
            <option value="sent">Sent</option>
            <option value="all">All</option>
          </select>
          <form
            className="flex items-center gap-1"
            onSubmit={(e) => {
              e.preventDefault();
              set({ q: qDraft.trim() });
            }}
          >
            <input
              className={`${sel} w-52`}
              placeholder="Phone or email"
              value={qDraft}
              onChange={(e) => setQDraft(e.target.value)}
            />
            <Btn type="submit" title="Search recipient">
              <Search className="h-3.5 w-3.5" />
            </Btn>
          </form>
          {(f.channel || f.operator || f.cause || f.q) && (
            <Btn
              onClick={() => {
                setQDraft('');
                set({ channel: '', operator: '', cause: '', q: '' });
              }}
            >
              Clear filters
            </Btn>
          )}
          <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
            {[f.channel && CHANNEL_LABEL[f.channel as keyof typeof CHANNEL_LABEL], f.operator, f.cause.replace('_', ' '), f.q]
              .filter(Boolean)
              .join(' · ')}
          </span>
        </div>

        {data.messages.length === 0 ? (
          <Empty message="No messages match." />
        ) : (
          <div className="divide-y divide-[#141414]/10">
            {data.messages.map((m) => (
              <div key={m.id} className="py-2.5">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="text-[11px] tnum whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
                    {dt(m.created_at)}
                  </span>
                  <Badge tone={STATUS_TONE[m.status]}>{m.stuck ? 'stuck' : m.retrying ? 'retrying' : m.status}</Badge>
                  {m.fault && <Badge tone={FAULT[m.fault].tone}>fault: {FAULT[m.fault].label}</Badge>}
                  <span className="text-xs font-mono">{CHANNEL_LABEL[m.channel]}</span>
                  <span className="text-xs font-mono font-bold break-all">{m.recipient || '(no recipient)'}</span>
                  <span className="text-[11px]" style={{ color: 'var(--text-secondary)' }}>
                    {m.operator.name} · {m.category}
                    {m.campaign_id ? ` · campaign #${m.campaign_id}` : ''}
                  </span>
                  <span className="ml-auto flex items-center gap-2">
                    <button
                      className="text-[10px] font-mono underline cursor-pointer"
                      style={{ color: 'var(--text-secondary)' }}
                      onClick={() => setOpen(open === m.id ? null : m.id)}
                    >
                      {open === m.id ? 'Hide' : 'Show'} message
                    </button>
                    {m.status === 'failed' && (
                      <Btn
                        onClick={() => resend(m)}
                        disabled={!m.can_resend}
                        title={m.can_resend ? 'Send it again (owner only, audited)' : m.resend_blocker}
                      >
                        <RotateCcw className="h-3.5 w-3.5" /> Resend
                      </Btn>
                    )}
                  </span>
                </div>
                {m.error && <p className="text-xs text-[#B22222] mt-1 break-words">{m.error}</p>}
                {open === m.id && (
                  <div className="mt-2 p-2 text-[11px] bg-[#f8f8f6] border border-[#141414]/15 space-y-1">
                    {m.subject && <p className="font-bold">{m.subject}</p>}
                    <p className="whitespace-pre-wrap break-words">{m.body}</p>
                    <p className="font-mono text-[10px]" style={{ color: 'var(--text-muted)' }}>
                      #{m.id}
                      {m.provider_ref && ` · gateway ref ${m.provider_ref}`}
                      {m.sent_at && ` · sent ${dt(m.sent_at)}`}
                    </p>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Panel>
    </div>
  );
}
