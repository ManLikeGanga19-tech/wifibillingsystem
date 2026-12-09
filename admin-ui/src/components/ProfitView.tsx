import { Fragment, useEffect, useState, type ReactNode } from 'react';
import { Info, Scale } from 'lucide-react';
import { api, ApiError, ProfitReport } from '../api/client';
import { Panel, ViewHeader, fmtKsh, inputCls, toast } from './ui';

/** YYYY-MM for a month offset from now (0 = this month, -1 = last month). */
function monthAt(offset: number): string {
  const d = new Date();
  d.setDate(1);
  d.setMonth(d.getMonth() + offset);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
}

const PRESETS: { label: string; from: () => string; to: () => string }[] = [
  { label: 'This month', from: () => monthAt(0), to: () => monthAt(0) },
  { label: 'Last month', from: () => monthAt(-1), to: () => monthAt(-1) },
  { label: 'Last 3 months', from: () => monthAt(-2), to: () => monthAt(0) },
  { label: 'Last 12 months', from: () => monthAt(-11), to: () => monthAt(0) },
];

const COST_LABELS: Record<string, string> = {
  bandwidth: 'Bandwidth / upstream',
  power: 'Power',
  rent: 'Site rent',
  salaries: 'Salaries',
  transport: 'Transport',
  equipment: 'Small equipment (expensed)',
  other: 'Other',
};

/** Signed money: losses in red with a minus sign, so a loss can never read as a profit. */
function Money({ v, strong = false }: { v: number | null; strong?: boolean }) {
  if (v === null) return <span className="font-mono text-[#141414]/40">—</span>;
  const neg = v < 0;
  return (
    <span className={`font-mono whitespace-nowrap ${strong ? 'font-bold' : ''} ${neg ? 'text-[#B22222]' : ''}`}>
      {neg ? '−' : ''}{fmtKsh(Math.abs(v))}
    </span>
  );
}

function Tile({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: string; tone?: 'good' | 'bad' }) {
  const color = tone === 'good' ? 'text-[#228B22]' : tone === 'bad' ? 'text-[#B22222]' : '';
  return (
    <div className="bg-white border border-[#141414] p-3.5">
      <p className="text-[11px] font-mono uppercase text-[#141414]/60">{label}</p>
      <p className={`text-xl font-black font-mono mt-1 ${color}`}>{value}</p>
      {sub && <p className="text-[10px] font-mono text-[#141414]/45 mt-0.5">{sub}</p>}
    </div>
  );
}

export default function ProfitView() {
  const [from, setFrom] = useState(monthAt(0));
  const [to, setTo] = useState(monthAt(0));
  const [site, setSite] = useState<number | null>(null);
  const [report, setReport] = useState<ProfitReport | null>(null);
  const [loading, setLoading] = useState(true);
  // The site list comes from the company-wide report itself, so anyone who can see profit can
  // filter by site without also needing router access.
  const [sites, setSites] = useState<{ id: number; name: string }[]>([]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api.profit({ from, to, router: site })
      .then((r) => {
        if (!alive) return;
        setReport(r);
        if (r.sites) {
          setSites(r.sites.filter((s) => s.router !== null).map((s) => ({ id: s.router as number, name: s.name })));
        }
      })
      .catch((err) => {
        if (alive) toast('error', err instanceof ApiError ? err.message : 'Could not load profit & loss.');
      })
      .finally(() => alive && setLoading(false));
    return () => { alive = false; };
  }, [from, to, site]);

  const st = report?.statement;
  const cash = report?.cash;
  const k = report?.kpis;
  const profitTone = st ? (st.profit >= 0 ? 'good' : 'bad') : undefined;
  const period = report ? (report.from === report.to ? report.from : `${report.from} → ${report.to}`) : '';

  return (
    <div className="space-y-5 text-[#141414]">
      <ViewHeader
        icon={<Scale className="h-4.5 w-4.5" />}
        title="Profit & Loss"
        subtitle="Revenue against every cost — bandwidth, running costs, WIFI.OS fees and equipment — for the whole business or one site."
      />

      <div className="bg-white border border-[#141414] p-3 flex flex-wrap items-end gap-3">
        <label className="text-[11px] font-mono uppercase text-[#141414]/60">
          From
          <input type="month" value={from} max={to} onChange={(e) => e.target.value && setFrom(e.target.value)} className={`${inputCls} mt-1 block`} />
        </label>
        <label className="text-[11px] font-mono uppercase text-[#141414]/60">
          To
          <input type="month" value={to} min={from} onChange={(e) => e.target.value && setTo(e.target.value)} className={`${inputCls} mt-1 block`} />
        </label>
        <label className="text-[11px] font-mono uppercase text-[#141414]/60">
          Site
          <select
            value={site ?? ''}
            onChange={(e) => setSite(e.target.value ? Number(e.target.value) : null)}
            className={`${inputCls} mt-1 block min-w-44`}
          >
            <option value="">Whole company</option>
            {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </label>
        <div className="flex flex-wrap gap-1.5 ml-auto">
          {PRESETS.map((p) => {
            const on = from === p.from() && to === p.to();
            return (
              <button
                key={p.label}
                type="button"
                onClick={() => { setFrom(p.from()); setTo(p.to()); }}
                className={`px-2.5 py-1 border text-[11px] font-mono uppercase ${on ? 'bg-[#141414] text-white border-[#141414]' : 'border-[#141414]/40 hover:border-[#141414]'}`}
              >
                {p.label}
              </button>
            );
          })}
        </div>
      </div>

      {!report || !st || !cash || !k ? (
        <p className="text-xs font-mono text-[#141414]/50">{loading ? 'Loading…' : 'No data.'}</p>
      ) : (
        <div className={`space-y-5 ${loading ? 'opacity-60' : ''}`}>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <Tile label="Revenue" value={fmtKsh(st.revenue.total)} sub={period} />
            <Tile label="Total costs" value={fmtKsh(st.total_costs)} sub="equipment spread over its life" />
            <Tile
              label={st.profit >= 0 ? 'Profit' : 'Loss'}
              value={<Money v={st.profit} />}
              sub={st.margin_pct !== null ? `${st.margin_pct}% margin` : 'no revenue yet'}
              tone={profitTone}
            />
            <Tile
              label="Cash in − out"
              value={<Money v={cash.net} />}
              sub="equipment counted when bought"
              tone={cash.net >= 0 ? 'good' : 'bad'}
            />
          </div>

          {report.shared_costs !== undefined && report.shared_costs > 0 && (
            <p className="text-xs text-[#141414]/70 flex items-start gap-1.5 border border-[#141414]/20 bg-[#f4f4f2] p-2.5">
              <Info className="h-3.5 w-3.5 mt-0.5 shrink-0" />
              <span>
                This is <b>{report.site_name}</b>'s own contribution. A further{' '}
                <b>{fmtKsh(report.shared_costs)}</b> of costs belong to no site (head-office salaries,
                WIFI.OS fees…) and are not charged to it — see <b>Whole company</b> for the full picture.
              </span>
            </p>
          )}

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
            <Panel title="Statement" className="lg:col-span-2">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[#141414] text-[11px] font-mono uppercase text-[#141414]/60">
                    <th className="text-left py-1.5 font-normal">&nbsp;</th>
                    <th className="text-right py-1.5 font-normal" title="Equipment spread over its working life">Profit view</th>
                    <th className="text-right py-1.5 font-normal" title="Equipment counted in full the month it was bought">Cash view</th>
                  </tr>
                </thead>
                <tbody>
                  <Row label="Hotspot sales" a={st.revenue.hotspot} b={st.revenue.hotspot} />
                  <Row label="Broadband (PPPoE) payments" a={st.revenue.pppoe} b={st.revenue.pppoe} />
                  <Row label="Revenue" a={st.revenue.total} b={cash.money_in} total />
                  {Object.entries(COST_LABELS).map(([key, label]) => {
                    const v = st.costs[key as keyof typeof st.costs];
                    return v ? <Fragment key={key}><Row label={label} a={v} b={v} /></Fragment> : null;
                  })}
                  {st.platform_fees > 0 && <Row label="WIFI.OS fees" a={st.platform_fees} b={cash.platform_fees} />}
                  <Row label="Equipment depreciation" a={st.depreciation} b={null} hint="cost ÷ working life, each month" />
                  {st.write_offs > 0 && <Row label="Written off (faulty / retired)" a={st.write_offs} b={null} />}
                  <Row label="Equipment bought" a={null} b={cash.equipment_bought} />
                  <Row label="Total costs" a={st.total_costs} b={cash.money_out} total />
                  <Row label={st.profit >= 0 ? 'Profit' : 'Loss'} a={st.profit} b={cash.net} total strong />
                </tbody>
              </table>
            </Panel>

            <Panel title="Unit economics">
              <dl className="text-xs space-y-2">
                <Kpi label="Customers" value={`${k.subscribers}`} hint={`${k.pppoe_active} active broadband now · ${k.hotspot_buyers} hotspot buyers in the period`} />
                <Kpi label="Revenue per customer / month" value={k.arpu !== null ? fmtKsh(k.arpu) : '—'} />
                <Kpi label="Cost per customer / month" value={k.cost_per_subscriber !== null ? fmtKsh(k.cost_per_subscriber) : '—'} />
                <Kpi
                  label="Bandwidth bought"
                  value={k.bandwidth_mbps ? `${k.bandwidth_mbps} Mbps` : '—'}
                  hint={k.bandwidth_mbps ? `${fmtKsh(k.bandwidth_monthly_cost)}/month · ${fmtKsh(k.cost_per_mbps)} per Mbps` : 'Add your bandwidth contract under Expenses → Recurring costs'}
                />
                <Kpi
                  label="Sold on top of it"
                  value={`${k.sold_mbps} Mbps`}
                  hint={k.oversubscription !== null ? `${k.oversubscription}× the bandwidth bought (broadband plans)` : undefined}
                />
              </dl>
            </Panel>
          </div>

          {report.months > 1 && (
            <Panel title="By month">
              <MiniTable
                head={['Month', 'Revenue', 'Costs', 'Profit', 'Cash in − out']}
                rows={report.monthly.map((m) => [m.month, m.revenue, m.costs, m.profit, m.cash_net])}
              />
            </Panel>
          )}

          {report.sites && report.sites.length > 0 && (
            <Panel title="By site">
              <MiniTable
                head={['Site', 'Revenue', 'Costs', 'Profit']}
                rows={report.sites.map((s) => [s.name, s.revenue, s.costs, s.profit])}
              />
              <p className="text-[10px] font-mono text-[#141414]/45 mt-2">
                "Company-wide" holds costs and sales not tied to a site. The rows add up to the whole company.
              </p>
            </Panel>
          )}
        </div>
      )}
    </div>
  );
}

function Row({ label, a, b, total = false, strong = false, hint }: {
  label: string; a: number | null; b: number | null; total?: boolean; strong?: boolean; hint?: string;
}) {
  return (
    <tr className={total ? 'border-t border-[#141414]/40' : 'border-b border-[#141414]/5'}>
      <td className={`py-1.5 ${total ? 'font-bold' : ''}`}>
        {label}
        {hint && <span className="block text-[10px] font-mono text-[#141414]/45">{hint}</span>}
      </td>
      <td className="py-1.5 text-right"><Money v={a} strong={total || strong} /></td>
      <td className="py-1.5 text-right"><Money v={b} strong={total || strong} /></td>
    </tr>
  );
}

function Kpi({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-[#141414]/5 pb-1.5 last:border-0">
      <dt>
        {label}
        {hint && <span className="block text-[10px] font-mono text-[#141414]/45">{hint}</span>}
      </dt>
      <dd className="font-mono font-bold whitespace-nowrap">{value}</dd>
    </div>
  );
}

function MiniTable({ head, rows }: { head: string[]; rows: (string | number)[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead>
          <tr className="border-b border-[#141414] text-[11px] font-mono uppercase text-[#141414]/60">
            {head.map((h, i) => (
              <th key={h} className={`py-1.5 font-normal ${i === 0 ? 'text-left' : 'text-right'}`}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={String(r[0])} className="border-b border-[#141414]/5 last:border-0">
              {r.map((cell, i) => (
                <td key={i} className={`py-1.5 ${i === 0 ? '' : 'text-right'}`}>
                  {typeof cell === 'number' ? <Money v={cell} strong={i === r.length - 1 || head[i] === 'Profit'} /> : cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
