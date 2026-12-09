import { useState } from 'react';
import { ShieldCheck, AlertTriangle } from 'lucide-react';
import { api, dt, ksh, type HeldPayment } from '../api/client';
import { Btn, Empty, ErrorBox, Panel, RefreshBtn, Spinner, Table, td, toast, useLoad } from '../components/ui';

/**
 * Money held for verification. A callback said "paid", so the customer is online and the
 * money is credited, but it can't be WITHDRAWN until the provider itself confirms it
 * (checked automatically every 2 minutes) or the owner matches it to the statement here.
 * A row that stays here means the provider could not confirm it: check the statement before
 * verifying. Every verification is recorded with your name and note.
 */
export default function HeldPanel() {
  const { data, error, reload } = useLoad(() => api.held.list(), []);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);

  const key = (p: HeldPayment) => `${p.kind}-${p.id}`;
  const verify = async (p: HeldPayment) => {
    const note = (notes[key(p)] || '').trim();
    if (note.length < 4) {
      toast('red', 'Say how you checked it, e.g. "seen on M-Pesa statement".');
      return;
    }
    setBusy(key(p));
    try {
      const r = await api.held.verify(p.kind, p.id, note);
      toast('green', r.detail);
      reload();
    } catch (e) {
      toast('red', e instanceof Error ? e.message : 'Could not verify that payment.');
    } finally {
      setBusy(null);
    }
  };

  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (!data) return <Spinner />;

  return (
    <Panel
      title="Held for verification"
      subtitle="Credited but not yet withdrawable: the provider hasn't confirmed it. Verify only what you can see on the statement."
      right={<RefreshBtn onClick={reload} />}
    >
      {data.results.length === 0 ? (
        <Empty message="Nothing held: every payment is confirmed by its provider." />
      ) : (
        <Table head={['Received', 'ISP', 'Type', 'Amount', 'Reference', 'Status', 'Verify against statement']}>
          {data.results.map((p) => (
            <tr key={key(p)} className="align-top">
              <td className={`${td} whitespace-nowrap tnum`}>{dt(p.at)}</td>
              <td className={td}>{p.isp || '—'}</td>
              <td className={`${td} text-xs uppercase`}>{p.kind === 'stk' ? 'Hotspot' : p.kind === 'b2b' ? 'Till top-up' : 'Paybill'}</td>
              <td className={`${td} tnum font-bold`}>{ksh(p.amount)}</td>
              <td className={td}>
                <div className="font-mono text-xs">{p.reference}</div>
                <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>{p.phone}</div>
              </td>
              <td className={`${td} text-[11px]`} style={{ color: 'var(--text-secondary)' }}>
                {p.note ? (
                  <span className="inline-flex items-start gap-1">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" /> {p.note}
                  </span>
                ) : (
                  `Checking with the provider (${p.attempts} tries)`
                )}
              </td>
              <td className={td}>
                <div className="flex items-center gap-1.5">
                  <input
                    value={notes[key(p)] || ''}
                    onChange={(e) => setNotes({ ...notes, [key(p)]: e.target.value })}
                    placeholder="How you checked"
                    className="w-40 border px-2 py-1 text-xs"
                    style={{ borderColor: 'var(--border)' }}
                  />
                  <Btn onClick={() => verify(p)} disabled={busy === key(p)}>
                    <ShieldCheck className="h-3.5 w-3.5" /> Verify
                  </Btn>
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Panel>
  );
}
