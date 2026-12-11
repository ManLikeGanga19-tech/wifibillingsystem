import { useState } from 'react';
import { Route, Search } from 'lucide-react';
import { api, dt, ksh, type SearchResults, type TraceKind } from '../api/client';
import PaymentTraceDrawer from '../components/PaymentTraceDrawer';
import { Badge, Btn, Empty, Panel, Spinner, STATUS_TONE, Table, td } from '../components/ui';

/**
 * Cross-tenant search.
 *
 * The support tool that makes impersonation rare: find a payment, a phone, an
 * account number, a router — across EVERY ISP — without opening anyone's console.
 * Every hit names the tenant it belongs to, so you always know whose data you are
 * looking at. A payment hit opens its journey: every step, and where it stopped.
 */
export default function SearchView() {
  const [q, setQ] = useState('');
  const [data, setData] = useState<SearchResults | null>(null);
  const [busy, setBusy] = useState(false);
  const [tracing, setTracing] = useState<{ kind: TraceKind; id: number } | null>(null);

  const run = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (q.trim().length < 3) return;
    setBusy(true);
    try {
      setData(await api.search(q.trim()));
    } finally {
      setBusy(false);
    }
  };

  const r = data?.results;

  return (
    <div className="space-y-5">
      <Panel
        title="Find anything, across every ISP"
        subtitle="M-Pesa receipt · phone · account number · PPPoE username · router · ISP name. Open a payment to see where it stopped."
      >
        <form onSubmit={run} className="flex gap-2">
          <input
            autoFocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="e.g. QWE123XYZ, 254712345678, HOME10432…"
          />
          <Btn variant="dark" type="submit" disabled={busy || q.trim().length < 3}>
            <Search className="h-3.5 w-3.5" />
            {busy ? 'Searching…' : 'Search'}
          </Btn>
        </form>
        {q.trim().length > 0 && q.trim().length < 3 && (
          <p className="text-[11px] mt-2" style={{ color: 'var(--text-muted)' }}>
            Enter at least 3 characters.
          </p>
        )}
      </Panel>

      {busy && <Spinner />}

      {data && !busy && (
        <>
          <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
            {data.total} result{data.total === 1 ? '' : 's'} for “{data.q}”
          </p>
          {data.total === 0 && <Empty message="Nothing found anywhere on the platform." />}

          {!!r?.transactions?.length && (
            <Panel title="Hotspot payments">
              <Table head={['ISP', 'Phone', 'Amount', 'Receipt', 'Status', 'When', '']}>
                {r.transactions.map((t) => (
                  <tr key={t.id}>
                    <Tenant slug={t.tenant} />
                    <td className={`${td} tnum`}>
                      {t.phone}
                    </td>
                    <td className={`${td} tnum`}>
                      {ksh(t.amount)}
                    </td>
                    <td className={`${td} tnum`}>
                      {t.mpesa_receipt || '—'}
                    </td>
                    <td className={td}>
                      <Badge tone={STATUS_TONE[t.status] ?? 'gray'}>{t.status}</Badge>
                    </td>
                    <Muted>{dt(t.created_at)}</Muted>
                    <TraceCell onClick={() => setTracing({ kind: 'hotspot', id: t.id })} />
                  </tr>
                ))}
              </Table>
            </Panel>
          )}

          {!!r?.c2b_payments?.length && (
            <Panel
              title="Broadband payments (C2B)"
              subtitle="Unmatched rows are money that arrived with an account number we don't recognise."
            >
              <Table head={['ISP', 'TransID', 'Account ref', 'Payer', 'Amount', 'Status', 'When', '']}>
                {r.c2b_payments.map((p) => (
                  <tr key={p.id}>
                    <Tenant slug={p.tenant} />
                    <td className={`${td} tnum`}>
                      {p.trans_id}
                    </td>
                    <td className={`${td} tnum`}>
                      {p.bill_ref}
                    </td>
                    <td className={`${td} tnum`}>
                      {p.msisdn}
                    </td>
                    <td className={`${td} tnum`}>
                      {ksh(p.amount)}
                    </td>
                    <td className={td}>
                      <Badge tone={STATUS_TONE[p.status] ?? 'gray'}>{p.status}</Badge>
                    </td>
                    <Muted>{dt(p.received_at)}</Muted>
                    <TraceCell onClick={() => setTracing({ kind: 'c2b', id: p.id })} />
                  </tr>
                ))}
              </Table>
            </Panel>
          )}

          {!!r?.topups?.length && (
            <Panel
              title="ISP top-ups"
              subtitle="An ISP paying WIFI.OS: SMS credit or what they owe, by phone or business till."
            >
              <Table head={['ISP', 'From', 'Amount', 'Receipt', 'Status', 'When', '']}>
                {r.topups.map((t) => (
                  <tr key={t.id}>
                    <Tenant slug={t.tenant} />
                    <td className={`${td} tnum`}>{t.phone || '—'}</td>
                    <td className={`${td} tnum`}>{ksh(t.amount)}</td>
                    <td className={`${td} tnum`}>{t.mpesa_receipt || '—'}</td>
                    <td className={td}>
                      <Badge tone={STATUS_TONE[t.status] ?? 'gray'}>{t.status}</Badge>
                    </td>
                    <Muted>{dt(t.created_at)}</Muted>
                    <TraceCell onClick={() => setTracing({ kind: 'topup', id: t.id })} />
                  </tr>
                ))}
              </Table>
            </Panel>
          )}

          {!!r?.pppoe_clients?.length && (
            <Panel title="Broadband clients">
              <Table head={['ISP', 'Account', 'Name', 'Phone', 'Plan', 'Status']}>
                {r.pppoe_clients.map((c) => (
                  <tr key={c.id}>
                    <Tenant slug={c.tenant} />
                    <td className={`${td} tnum`}>
                      {c.account_number}
                    </td>
                    <td className={td}>
                      {c.full_name}
                    </td>
                    <td className={`${td} tnum`}>
                      {c.phone || '—'}
                    </td>
                    <Muted>{c.plan}</Muted>
                    <td className={td}>
                      <Badge tone={STATUS_TONE[c.status] ?? 'gray'}>{c.status}</Badge>
                    </td>
                  </tr>
                ))}
              </Table>
            </Panel>
          )}

          {!!r?.subscribers?.length && (
            <Panel title="Hotspot customers">
              <Table head={['ISP', 'Phone', 'Name']}>
                {r.subscribers.map((s) => (
                  <tr key={s.id}>
                    <Tenant slug={s.tenant} />
                    <td className={`${td} tnum`}>
                      {s.phone}
                    </td>
                    <td className={td}>
                      {s.name || '—'}
                    </td>
                  </tr>
                ))}
              </Table>
            </Panel>
          )}

          {!!r?.routers?.length && (
            <Panel title="Routers">
              <Table head={['ISP', 'Name', 'Host', 'Status']}>
                {r.routers.map((x) => (
                  <tr key={x.id}>
                    <Tenant slug={x.tenant} />
                    <td className={td}>
                      {x.name}
                    </td>
                    <td className={`${td} tnum`}>
                      {x.host}
                    </td>
                    <td className={td}>
                      <Badge tone={STATUS_TONE[x.status] ?? 'gray'}>{x.status}</Badge>
                    </td>
                  </tr>
                ))}
              </Table>
            </Panel>
          )}

          {!!r?.tenants?.length && (
            <Panel title="ISPs">
              <Table head={['Name', 'Slug', 'Status']}>
                {r.tenants.map((t) => (
                  <tr key={t.id}>
                    <td className={td}>
                      {t.name}
                    </td>
                    <td className={`${td} tnum`}>
                      {t.slug}
                    </td>
                    <td className={td}>
                      <Badge tone={STATUS_TONE[t.status] ?? 'gray'}>{t.status}</Badge>
                    </td>
                  </tr>
                ))}
              </Table>
            </Panel>
          )}
        </>
      )}

      {tracing && (
        <PaymentTraceDrawer
          kind={tracing.kind}
          id={tracing.id}
          onClose={() => setTracing(null)}
        />
      )}
    </div>
  );
}

/** Opens the payment's journey: every step it went through, and where it stopped. */
function TraceCell({ onClick }: { onClick: () => void }) {
  return (
    <td className={`${td} text-right`}>
      <Btn onClick={onClick} title="See every step of this payment">
        <Route className="h-3.5 w-3.5" />
        Trace
      </Btn>
    </td>
  );
}

/** Every hit says whose data it is — you should never be unsure. */
function Tenant({ slug }: { slug: string }) {
  return (
    <td className={td}>
      <Badge tone="blue">{slug || 'unmatched'}</Badge>
    </td>
  );
}

function Muted({ children }: { children: React.ReactNode }) {
  return (
    <td
      className={`${td} whitespace-nowrap tnum`}
      style={{ color: 'var(--text-muted)' }}
    >
      {children}
    </td>
  );
}
