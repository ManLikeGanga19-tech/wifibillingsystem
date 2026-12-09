import { useState, type FormEvent, type ReactNode } from 'react';
import { Ban, Check, RotateCcw, Send, Zap } from 'lucide-react';
import { ApiError, api, dt, ksh, type Payout, type PayoutAutomation } from '../api/client';
import {
  Badge,
  Btn,
  Empty,
  ErrorBox,
  Panel,
  RefreshBtn,
  Spinner,
  STATUS_TONE,
  Table,
  td,
  toast,
  useLoad,
} from '../components/ui';

const FILTERS = ['requested', 'sending', 'paid', 'rejected', ''] as const;
const LABEL: Record<string, string> = {
  requested: 'Pending',
  sending: 'Sending',
  paid: 'Paid',
  rejected: 'Rejected',
  '': 'All',
};

type Action = 'send' | 'paid' | 'reject' | 'return';

const input =
  'bg-white border border-[#141414] px-2 py-1.5 text-xs font-mono outline-none focus:bg-[#f8f8f6]';

function errText(e: unknown, fallback: string) {
  if (e instanceof ApiError) {
    const b = e.body as Record<string, unknown> | null;
    if (b?.mfa_required && b.enrolled === false)
      return 'Set up an authenticator app on your account first (ISP console > Security).';
    if (b && typeof b === 'object') {
      const first = Object.values(b).find((v) => typeof v === 'string');
      if (first) return String(first);
    }
    return e.message;
  }
  return fallback;
}

/**
 * The payout queue. Money leaves Danamo's custody here, so this is the most consequential
 * screen in the console. Funds are already held from the ISP's wallet when they ask, so
 * paying is a settlement, and rejecting returns the money to them.
 *
 * M-Pesa and paybill payouts to a CONFIRMED destination can be sent through Safaricom
 * (Send, or automatically when switched on). "Sending" means Safaricom has it: money MAY
 * have left, so nothing here offers to send it again. Only the statement settles it.
 */
export default function PayoutsPanel() {
  const [filter, setFilter] = useState<string>('requested');
  const { data, error, reload } = useLoad(() => api.payouts.list(filter), [filter]);
  const auto = useLoad(() => api.payouts.automation(), []);
  const [open, setOpen] = useState<{ id: number; action: Action } | null>(null);

  const refresh = () => {
    reload();
    auto.reload();
  };

  if (error) return <ErrorBox message={error} onRetry={reload} />;

  return (
    <div className="space-y-4">
      {auto.data && <AutomationCard a={auto.data} onSaved={auto.reload} />}
      <Panel
        title="Payout queue"
        subtitle="ISPs withdrawing from their wallet. Funds are already held. Send through M-Pesa, or pay by hand and record the reference."
        right={<RefreshBtn onClick={refresh} />}
      >
        <div className="flex flex-wrap gap-1.5 mb-4">
          {FILTERS.map((f) => (
            <Btn key={f} variant={filter === f ? 'dark' : 'outline'} onClick={() => setFilter(f)}>
              {LABEL[f]}
            </Btn>
          ))}
        </div>

        {!data ? (
          <Spinner />
        ) : data.results.length === 0 ? (
          <Empty message="Nothing in this queue." />
        ) : (
          <Table head={['Requested', 'ISP', 'Amount', 'Destination', 'Status', '']}>
            {data.results.map((p) => (
              <Row
                key={p.id}
                p={p}
                open={open?.id === p.id ? open.action : null}
                onOpen={(action) => setOpen(action ? { id: p.id, action } : null)}
                onDone={() => {
                  setOpen(null);
                  refresh();
                }}
              />
            ))}
          </Table>
        )}
      </Panel>
    </div>
  );
}

function Row({
  p,
  open,
  onOpen,
  onDone,
}: {
  p: Payout;
  open: Action | null;
  onOpen: (a: Action | null) => void;
  onDone: () => void;
}) {
  const isOpen = p.status === 'requested' || p.status === 'sending';
  return (
    <>
      <tr className="hover:bg-[#f0efec] transition align-top">
        <td className={`${td} whitespace-nowrap tnum`} style={{ color: 'var(--text-muted)' }}>
          {dt(p.created_at)}
        </td>
        <td className={td}>{p.operator_name}</td>
        <td className={`${td} tnum font-medium whitespace-nowrap`}>
          {ksh(p.amount)}
          <span className="block text-[10px] font-normal" style={{ color: 'var(--text-muted)' }}>
            {ksh(p.net_amount)} reaches them
          </span>
        </td>
        <td
          className={`${td} tnum max-w-[16rem]`}
          style={{ color: 'var(--text-secondary)' }}
          title={p.destination}
        >
          <span className="block truncate">{p.destination}</span>
          <span className="block text-[10px] uppercase">{p.method}</span>
        </td>
        <td className={`${td} max-w-[18rem]`}>
          <Badge tone={STATUS_TONE[p.status] ?? 'gray'}>{p.status}</Badge>
          {p.automatic && (
            <span className="ml-1 text-[10px] font-mono uppercase" style={{ color: 'var(--text-muted)' }}>
              auto
            </span>
          )}
          {p.mpesa_reference && (
            <span className="block text-[10px] tnum mt-0.5" style={{ color: 'var(--text-muted)' }}>
              {p.mpesa_reference}
            </span>
          )}
          {p.dispatch_error && (
            <span className="block text-[10px] mt-1 leading-snug text-[#B26B00]">
              {p.dispatch_error}
            </span>
          )}
          {p.status === 'sending' && p.dispatched_at && (
            <span className="block text-[10px] mt-1" style={{ color: 'var(--text-muted)' }}>
              With Safaricom since {dt(p.dispatched_at)}
            </span>
          )}
        </td>
        <td className={td}>
          {isOpen && (
            <div className="flex flex-wrap gap-1.5 justify-end">
              {p.status === 'requested' && (
                <Btn
                  variant="green"
                  disabled={!!p.send_blocked}
                  title={p.send_blocked || 'Send through M-Pesa now'}
                  onClick={() => onOpen(open === 'send' ? null : 'send')}
                >
                  <Send className="h-3.5 w-3.5" /> Send
                </Btn>
              )}
              <Btn variant="dark" onClick={() => onOpen(open === 'paid' ? null : 'paid')}>
                <Check className="h-3.5 w-3.5" /> Mark paid
              </Btn>
              {p.status === 'sending' && (
                <Btn onClick={() => onOpen(open === 'return' ? null : 'return')}>
                  <RotateCcw className="h-3.5 w-3.5" /> Didn't leave
                </Btn>
              )}
              <Btn variant="danger" onClick={() => onOpen(open === 'reject' ? null : 'reject')}>
                <Ban className="h-3.5 w-3.5" /> Reject
              </Btn>
            </div>
          )}
          {p.status === 'requested' && p.send_blocked && (
            <span className="block text-[10px] mt-1 text-right" style={{ color: 'var(--text-muted)' }}>
              {p.send_blocked}
            </span>
          )}
        </td>
      </tr>
      {open && (
        <tr>
          <td colSpan={6} className="px-3 pb-3 bg-[#f8f8f6] border-b border-[#141414]/10">
            <ActionForm p={p} action={open} onCancel={() => onOpen(null)} onDone={onDone} />
          </td>
        </tr>
      )}
    </>
  );
}

const PROMPT: Record<Action, { label: string; placeholder: string; help: (p: Payout) => string }> = {
  send: {
    label: 'Authenticator code',
    placeholder: '123456',
    help: (p) =>
      `Sends ${ksh(p.net_amount)} to ${p.destination} through M-Pesa now. Once sent it cannot be pulled back.`,
  },
  paid: {
    label: 'Transfer reference',
    placeholder: 'SLK4H7XQ2B',
    help: (p) =>
      p.status === 'sending'
        ? 'Only if the M-Pesa statement shows this payout went out. Enter its transaction code.'
        : `Pay ${ksh(p.net_amount)} to ${p.destination} by hand first, then enter the reference.`,
  },
  return: {
    label: 'What did you check?',
    placeholder: 'Not on the M-Pesa statement for 17 Nov',
    help: () =>
      'Only when the statement shows it did NOT leave. It goes back to the queue; it will not be sent again by itself.',
  },
  reject: {
    label: 'Reason',
    placeholder: 'Reason for rejecting',
    help: (p) =>
      p.status === 'sending'
        ? 'Safaricom has this payout. Reject only if the statement shows it did NOT leave: the money returns to their wallet.'
        : `The ${ksh(p.amount)} returns to ${p.operator_name}'s wallet.`,
  },
};

function ActionForm({
  p,
  action,
  onCancel,
  onDone,
}: {
  p: Payout;
  action: Action;
  onCancel: () => void;
  onDone: () => void;
}) {
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const cfg = PROMPT[action];

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const v = value.trim();
      if (action === 'send') {
        const r = await api.payouts.send(p.id, v);
        toast(
          r.status === 'sending' ? 'green' : 'amber',
          r.status === 'sending'
            ? r.dispatch_error || `Sent to Safaricom. It shows Paid when they confirm.`
            : r.dispatch_error || 'Not sent.'
        );
      } else if (action === 'paid') {
        await api.payouts.markPaid(p.id, v.toUpperCase());
        toast('green', `Payout to ${p.operator_name} recorded as paid.`);
      } else if (action === 'return') {
        await api.payouts.returnToQueue(p.id, v);
        toast('amber', 'Back in the queue. It will not be sent again by itself.');
      } else {
        await api.payouts.reject(p.id, v || 'Rejected');
        toast('amber', 'Payout rejected. Funds returned to their wallet.');
      }
      onDone();
    } catch (err) {
      toast('red', errText(err, 'That did not work.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="pt-3 flex flex-col gap-2">
      <p className="text-[11px] font-mono leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
        {cfg.help(p)}
      </p>
      <div className="flex flex-col sm:flex-row gap-2 sm:items-center">
        <label className="text-[10px] font-mono uppercase font-bold">{cfg.label}</label>
        <input
          autoFocus
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={cfg.placeholder}
          inputMode={action === 'send' ? 'numeric' : undefined}
          className={`${input} w-full sm:max-w-[18rem]`}
        />
        <div className="flex gap-1.5">
          <Btn
            type="submit"
            variant={action === 'reject' ? 'danger' : action === 'send' ? 'green' : 'dark'}
            disabled={busy || (action !== 'reject' && value.trim().length < 4)}
          >
            {busy ? 'Working…' : 'Confirm'}
          </Btn>
          <Btn onClick={onCancel}>Cancel</Btn>
        </div>
      </div>
    </form>
  );
}

/** The automatic-payout switch. Off by default; changing anything needs the owner's code. */
function AutomationCard({ a, onSaved }: { a: PayoutAutomation; onSaved: () => void }) {
  const [editing, setEditing] = useState(false);
  const [on, setOn] = useState(a.auto_send);
  const [max, setMax] = useState(String(a.max_auto_amount));
  const [daily, setDaily] = useState(String(a.daily_auto_limit));
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await api.payouts.updateAutomation({
        auto_send: on,
        max_auto_amount: max,
        daily_auto_limit: daily,
        mfa_code: code.trim(),
      });
      toast('green', on ? 'Automatic payouts are ON.' : 'Automatic payouts are OFF.');
      setEditing(false);
      setCode('');
      onSaved();
    } catch (err) {
      toast('red', errText(err, 'Could not save.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel
      title="Automatic payouts"
      subtitle="M-Pesa and paybill payouts to a confirmed destination go out on their own, within these limits. The first payout to a new destination, bank payouts, and anything that failed always wait for you."
      right={
        <Btn onClick={() => setEditing((v) => !v)}>
          <Zap className="h-3.5 w-3.5" /> {editing ? 'Close' : 'Change'}
        </Btn>
      }
    >
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs font-mono">
        <Fact label="Status">
          <Badge tone={!a.configured ? 'red' : a.auto_send ? 'green' : 'gray'}>
            {!a.configured ? 'Not configured' : a.auto_send ? 'On' : 'Off'}
          </Badge>
        </Fact>
        <Fact label="Per payout up to">{ksh(a.max_auto_amount)}</Fact>
        <Fact label="Per day up to">{ksh(a.daily_auto_limit)}</Fact>
        <Fact label="Sent automatically today">{ksh(a.sent_automatically_today)}</Fact>
        <Fact label="With Safaricom now">{a.sending}</Fact>
      </div>
      {!a.configured && (
        <p className="mt-3 text-[11px] font-mono text-[#B22222] leading-relaxed">
          The server has no Daraja initiator yet (DARAJA_INITIATOR_NAME, DARAJA_SECURITY_CREDENTIAL,
          and DARAJA_B2C_SHORTCODE from Safaricom). Until then every payout is paid by hand.
        </p>
      )}
      {editing && (
        <form onSubmit={save} className="mt-4 flex flex-col sm:flex-row sm:flex-wrap gap-2 sm:items-end">
          <label className="flex items-center gap-2 text-xs font-mono">
            <input type="checkbox" checked={on} onChange={(e) => setOn(e.target.checked)} />
            Send automatically
          </label>
          <Num label="Per payout (KSh)" value={max} onChange={setMax} />
          <Num label="Per day (KSh)" value={daily} onChange={setDaily} />
          <Num label="Authenticator code" value={code} onChange={setCode} />
          <Btn type="submit" variant="dark" disabled={busy || code.trim().length < 6}>
            {busy ? 'Saving…' : 'Save'}
          </Btn>
        </form>
      )}
    </Panel>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <div className="text-[10px] uppercase" style={{ color: 'var(--text-muted)' }}>
        {label}
      </div>
      <div className="mt-1 tnum">{children}</div>
    </div>
  );
}

function Num({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <label className="flex flex-col gap-1 text-[10px] font-mono uppercase font-bold">
      {label}
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        inputMode="numeric"
        className={`${input} w-full sm:w-36`}
      />
    </label>
  );
}
