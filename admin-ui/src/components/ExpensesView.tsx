import { useEffect, useState, type FormEvent } from 'react';
import { Wallet, Plus, Building2, Repeat, Pencil, Trash2 } from 'lucide-react';
import { api, ApiError, ApiExpense, ApiRecurringCost, PlatformFees } from '../api/client';
import {
  Badge, Btn, Field, inputCls, Panel, toast, ViewHeader, fmtKsh,
} from './ui';
import DataTable, { type Column } from './DataTable';

const CATEGORIES = ['bandwidth', 'power', 'rent', 'salaries', 'equipment', 'transport', 'other'] as const;
const RECURRING_CATEGORIES = CATEGORIES.filter((c) => c !== 'equipment');

/** The ISP's sites, for "which site is this cost for". Best-effort: without router access the
 *  picker just offers "Whole company". */
function useSites() {
  const [sites, setSites] = useState<{ id: number; name: string }[]>([]);
  useEffect(() => {
    api.routers.list('?page_size=100')
      .then((r) => setSites(r.results.map((x) => ({ id: x.id, name: x.name }))))
      .catch(() => setSites([]));
  }, []);
  return sites;
}

function SiteSelect({ sites, value, onChange }: {
  sites: { id: number; name: string }[]; value: number | null; onChange: (v: number | null) => void;
}) {
  return (
    <select value={value ?? ''} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)} className={inputCls}>
      <option value="">Whole company</option>
      {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
    </select>
  );
}

export default function ExpensesView() {
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({
    date: new Date().toISOString().slice(0, 10),
    category: 'other' as ApiExpense['category'],
    description: '',
    amount: '',
    router: null as number | null,
  });
  const sites = useSites();
  const [refresh, setRefresh] = useState(0);
  const reload = () => setRefresh((n) => n + 1);

  // Auto side: what the ISP paid WIFI.OS (Danamo) this month, pulled live from billing.
  const [platform, setPlatform] = useState<PlatformFees | null>(null);
  // Server-side month total + entry count — correct no matter how the table paginates.
  const [monthTotal, setMonthTotal] = useState(0);
  const [count, setCount] = useState<number | null>(null);
  useEffect(() => {
    api.expenses.platformFees().then(setPlatform).catch(() => setPlatform(null));
    api.expenses.summary().then((s) => setMonthTotal(Number(s.month_total))).catch(() => setMonthTotal(0));
  }, [refresh]);

  const platformTotal = platform ? Number(platform.total) : 0;
  const platformLines = (platform?.lines ?? []).filter((l) => Number(l.amount) > 0);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await api.expenses.create({ ...form, amount: form.amount });
      toast('success', 'Expense recorded.');
      setForm({ ...form, description: '', amount: '' });
      setShowForm(false);
      reload();
    } catch {
      toast('error', 'Failed to record expense.');
    }
  };

  return (
    <div className="space-y-5 text-[#141414]">
      <ViewHeader
        icon={<Wallet className="h-4.5 w-4.5" />}
        title="Expenses"
        subtitle="Track running costs per site so you know your real profit, not just revenue."
      >
        <Btn onClick={() => setShowForm(!showForm)}>
          <Plus className="h-3.5 w-3.5" /> Record Expense
        </Btn>
      </ViewHeader>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <div className="bg-white border border-[#141414] p-3.5">
          <p className="text-[11px] font-mono uppercase text-[#141414]/60">Total This Month</p>
          <p className="text-xl font-black font-mono mt-1 text-[#B22222]">
            {fmtKsh(monthTotal + platformTotal)}
          </p>
          <p className="text-[10px] font-mono text-[#141414]/45 mt-0.5">
            incl. {fmtKsh(platformTotal)} WIFI.OS fees
          </p>
        </div>
        <div className="bg-white border border-[#141414] p-3.5">
          <p className="text-[11px] font-mono uppercase text-[#141414]/60">Recorded By You</p>
          <p className="text-xl font-black font-mono mt-1">{fmtKsh(monthTotal)}</p>
        </div>
        <div className="bg-white border border-[#141414] p-3.5">
          <p className="text-[11px] font-mono uppercase text-[#141414]/60">WIFI.OS Fees</p>
          <p className="text-xl font-black font-mono mt-1">{fmtKsh(platformTotal)}</p>
          <p className="text-[10px] font-mono text-[#141414]/45 mt-0.5">auto</p>
        </div>
        <div className="bg-white border border-[#141414] p-3.5">
          <p className="text-[11px] font-mono uppercase text-[#141414]/60">Entries</p>
          <p className="text-xl font-black font-mono mt-1">{count ?? '—'}</p>
        </div>
      </div>

      {/* Auto: what the ISP paid WIFI.OS this month — computed from billing, not editable. */}
      <Panel title="WIFI.OS platform fees · this month">
        <p className="text-xs text-[#141414]/60 -mt-1 mb-3 flex items-start gap-1.5">
          <Building2 className="h-3.5 w-3.5 mt-0.5 shrink-0" />
          <span>
            What you paid WIFI.OS this month — calculated automatically from your billing, so your
            real profit already accounts for it. You don't record these yourself.
          </span>
        </p>
        {platformLines.length === 0 ? (
          <p className="text-xs text-[#141414]/45">No platform fees charged yet this month.</p>
        ) : (
          <div className="border border-[#141414]/15">
            {platformLines.map((l) => (
              <div
                key={l.key}
                className="flex items-center justify-between border-b border-[#141414]/5 px-3 py-1.5 text-xs last:border-0"
              >
                <span>{l.label}</span>
                <span className="font-mono">{fmtKsh(Number(l.amount))}</span>
              </div>
            ))}
            <div className="flex items-center justify-between bg-[#f4f4f2] px-3 py-2 text-xs font-bold">
              <span>Total to WIFI.OS</span>
              <span className="font-mono">{fmtKsh(platformTotal)}</span>
            </div>
          </div>
        )}
      </Panel>

      {showForm && (
        <Panel title="Record expense">
          <form onSubmit={create} className="grid grid-cols-1 md:grid-cols-6 gap-3 items-end">
            <Field label="Date">
              <input type="date" required value={form.date} onChange={(e) => setForm({ ...form, date: e.target.value })} className={inputCls} />
            </Field>
            <Field label="Category">
              <select value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value as ApiExpense['category'] })} className={inputCls}>
                {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            </Field>
            <Field label="Description">
              <input required value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className={inputCls} placeholder="e.g. Fuel for generator" />
            </Field>
            <Field label="Amount (KSh)">
              <input type="number" min="1" step="0.01" required value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} className={inputCls} />
            </Field>
            <Field label="Site">
              <SiteSelect sites={sites} value={form.router} onChange={(router) => setForm({ ...form, router })} />
            </Field>
            <Btn type="submit" variant="green">Save</Btn>
          </form>
        </Panel>
      )}

      <RecurringCostsPanel sites={sites} onChange={reload} />

      <DataTable<ApiExpense>
        fetcher={(q) => api.expenses.list(q)}
        columns={expenseColumns}
        rowKey={(e) => e.id}
        searchPlaceholder="Search expenses…"
        emptyMessage="No expenses recorded yet."
        initialOrdering="-date"
        refreshSignal={refresh}
        onLoaded={setCount}
      />
    </div>
  );
}

const expenseColumns: Column<ApiExpense>[] = [
  { header: 'Date', sortKey: 'date', render: (e) => <span className="font-mono whitespace-nowrap">{e.date}</span> },
  {
    header: 'Category',
    render: (e) => (
      <span className="inline-flex items-center gap-1">
        <Badge color="gray">{e.category}</Badge>
        {e.recurring && <span title="Posted automatically by a recurring cost"><Repeat className="h-3 w-3 text-[#141414]/50" /></span>}
      </span>
    ),
  },
  { header: 'Description', render: (e) => e.description },
  { header: 'Site', render: (e) => e.router_name || '—' },
  { header: 'Amount', sortKey: 'amount', className: 'text-right', render: (e) => <span className="font-mono font-bold whitespace-nowrap">{fmtKsh(e.amount)}</span> },
];

const BLANK_RECURRING = {
  category: 'bandwidth' as ApiRecurringCost['category'],
  description: '',
  amount: '',
  router: null as number | null,
  capacity_mbps: '',
  start_date: new Date().toISOString().slice(0, 10),
  end_date: '',
};

/** Costs entered once that post themselves into Expenses every month — bandwidth contract,
 *  site rent, salaries, power. The P&L reads them like any other expense. */
function RecurringCostsPanel({ sites, onChange }: { sites: { id: number; name: string }[]; onChange: () => void }) {
  const [items, setItems] = useState<ApiRecurringCost[]>([]);
  const [editing, setEditing] = useState<ApiRecurringCost | 'new' | null>(null);
  const [form, setForm] = useState({ ...BLANK_RECURRING });
  const [tick, setTick] = useState(0);

  useEffect(() => {
    api.recurringCosts.list('?page_size=100').then((r) => setItems(r.results)).catch(() => setItems([]));
  }, [tick]);

  const monthly = items.filter((i) => i.is_running).reduce((sum, i) => sum + Number(i.amount), 0);

  const openNew = () => { setForm({ ...BLANK_RECURRING }); setEditing('new'); };
  const openEdit = (i: ApiRecurringCost) => {
    setForm({
      category: i.category, description: i.description, amount: i.amount, router: i.router,
      capacity_mbps: i.capacity_mbps ? String(i.capacity_mbps) : '',
      start_date: i.start_date, end_date: i.end_date ?? '',
    });
    setEditing(i);
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const body = {
      ...form,
      capacity_mbps: form.category === 'bandwidth' && form.capacity_mbps ? Number(form.capacity_mbps) : null,
      end_date: form.end_date || null,
    };
    try {
      if (editing === 'new') {
        await api.recurringCosts.create(body);
        toast('success', 'Recurring cost added — this month is posted to Expenses.');
      } else if (editing) {
        await api.recurringCosts.update(editing.id, body);
        toast('success', 'Recurring cost updated — applies from this month.');
      }
      setEditing(null);
      setTick((n) => n + 1);
      onChange();
    } catch (err) {
      toast('error', err instanceof ApiError ? err.message : 'Could not save the recurring cost.');
    }
  };

  const remove = async (i: ApiRecurringCost) => {
    if (!confirm(`Stop "${i.description}"? Months already posted stay in Expenses.`)) return;
    try {
      await api.recurringCosts.remove(i.id);
      setTick((n) => n + 1);
      onChange();
    } catch (err) {
      toast('error', err instanceof ApiError ? err.message : 'Could not remove it.');
    }
  };

  return (
    <Panel title="Recurring costs · posted every month">
      <div className="flex items-start justify-between gap-3 -mt-1 mb-3">
        <p className="text-xs text-[#141414]/60 flex items-start gap-1.5">
          <Repeat className="h-3.5 w-3.5 mt-0.5 shrink-0" />
          <span>
            Enter a running cost once — your bandwidth contract, site rent, salaries, power — and it is
            added to Expenses on the 1st of every month. Running now: <b className="font-mono">{fmtKsh(monthly)}</b>/month.
          </span>
        </p>
        <Btn variant="outline" onClick={openNew}><Plus className="h-3.5 w-3.5" /> Add</Btn>
      </div>

      {editing && (
        <form onSubmit={save} className="grid grid-cols-1 md:grid-cols-4 gap-3 items-end border border-[#141414]/15 p-3 mb-3">
          <Field label="Category">
            <select value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value as ApiRecurringCost['category'] })} className={inputCls}>
              {RECURRING_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </Field>
          <Field label="Description">
            <input required value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className={inputCls}
              placeholder={form.category === 'bandwidth' ? 'e.g. Safaricom 30 Mbps fibre' : 'e.g. Mast rent'} />
          </Field>
          <Field label="Monthly amount (KSh)">
            <input type="number" min="1" step="0.01" required value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} className={inputCls} />
          </Field>
          <Field label="Site">
            <SiteSelect sites={sites} value={form.router} onChange={(router) => setForm({ ...form, router })} />
          </Field>
          {form.category === 'bandwidth' && (
            <Field label="Capacity bought (Mbps)">
              <input type="number" min="1" value={form.capacity_mbps} onChange={(e) => setForm({ ...form, capacity_mbps: e.target.value })} className={inputCls} placeholder="e.g. 30" />
            </Field>
          )}
          <Field label="Starts">
            <input type="date" required value={form.start_date} onChange={(e) => setForm({ ...form, start_date: e.target.value })} className={inputCls} />
          </Field>
          <Field label="Ends (blank = ongoing)">
            <input type="date" value={form.end_date} min={form.start_date} onChange={(e) => setForm({ ...form, end_date: e.target.value })} className={inputCls} />
          </Field>
          <div className="flex gap-2">
            <Btn type="submit" variant="green">Save</Btn>
            <Btn type="button" variant="outline" onClick={() => setEditing(null)}>Cancel</Btn>
          </div>
        </form>
      )}

      {items.length === 0 ? (
        <p className="text-xs text-[#141414]/45">No recurring costs yet. Start with your bandwidth contract — the Profit & Loss uses it for cost per Mbps.</p>
      ) : (
        <div className="border border-[#141414]/15">
          {items.map((i) => (
            <div key={i.id} className="flex items-center gap-3 border-b border-[#141414]/5 px-3 py-1.5 text-xs last:border-0">
              <Badge color={i.is_running ? 'green' : 'gray'}>{i.category}</Badge>
              <span className="flex-1 min-w-0 truncate">
                {i.description}
                {i.capacity_mbps ? <span className="font-mono text-[#141414]/50"> · {i.capacity_mbps} Mbps</span> : null}
                <span className="text-[#141414]/50"> · {i.router_name || 'Whole company'}</span>
                {!i.is_running && <span className="text-[#141414]/50"> · {i.end_date ? `ended ${i.end_date}` : `starts ${i.start_date}`}</span>}
              </span>
              <span className="font-mono font-bold whitespace-nowrap">{fmtKsh(i.amount)}/mo</span>
              <Btn variant="outline" onClick={() => openEdit(i)} title="Edit"><Pencil className="h-3.5 w-3.5" /></Btn>
              <Btn variant="danger" onClick={() => remove(i)} title="Stop and remove"><Trash2 className="h-3.5 w-3.5" /></Btn>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}
