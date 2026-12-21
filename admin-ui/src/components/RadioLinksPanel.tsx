import { Fragment, useState, type FormEvent } from 'react';
import { ArrowRight, Pencil, Plus, Radio, Trash2 } from 'lucide-react';
import { api, ApiError, RadioLink, Tower } from '../api/client';
import { Badge, Btn, Field, inputCls, Panel, TableShell, tdCls, toast, useList } from './ui';

/** The radios ISPs hang on masts. Keys match pppoe.RadioLink.RadioModel on the server, which
 *  fills the dish gain from the preset when it is left blank. */
export const RADIO_MODELS: { key: RadioLink['radio_model']; label: string }[] = [
  { key: 'litebeam_5ac_gen2', label: 'Ubiquiti LiteBeam 5AC Gen2 (23 dBi)' },
  { key: 'litebeam_5ac_lr', label: 'Ubiquiti LiteBeam 5AC LR (26 dBi)' },
  { key: 'powerbeam_5ac_gen2', label: 'Ubiquiti PowerBeam 5AC Gen2 (25 dBi)' },
  { key: 'nanobeam_5ac_gen2', label: 'Ubiquiti NanoBeam 5AC Gen2 (19 dBi)' },
  { key: 'other', label: 'Other radio (enter gains)' },
];

const BLANK = {
  name: '', a_tower: '', b_tower: '', radio_model: 'litebeam_5ac_gen2' as RadioLink['radio_model'],
  frequency_mhz: '5800', channel_width_mhz: '40', tx_power_dbm: '20',
  a_gain_dbi: '', b_gain_dbi: '', a_height_m: '', b_height_m: '',
  a_ip: '', b_ip: '', status: 'planned' as RadioLink['status'], measured_signal_dbm: '', notes: '',
};

const VERDICT_COLOR: Record<string, 'green' | 'amber' | 'red' | 'blue' | 'gray'> = {
  excellent: 'green', good: 'green', marginal: 'amber', below_plan: 'amber',
  too_strong: 'amber', poor: 'red',
};
const STATUS_COLOR: Record<RadioLink['status'], 'gray' | 'green' | 'red'> = {
  planned: 'gray', active: 'green', down: 'red',
};

const num = (v: string) => (v.trim() === '' ? null : Number(v));
const dbm = (v: number | null | undefined) => (v == null ? '—' : `${Math.round(v)} dBm`);
const deg = (v: number) => `${Math.round(v)}°`;

/** Point-to-point backhaul between towers: where to aim, what signal to expect, and how the
 *  real link compares once it is up. Lives on the Network page under the towers. */
export default function RadioLinksPanel({ towers }: { towers: Tower[] }) {
  const links = useList(() => api.pppoe.radioLinks.list('?page_size=100'));
  const [show, setShow] = useState(false);
  const [editing, setEditing] = useState<RadioLink | null>(null);
  const [form, setForm] = useState({ ...BLANK });
  const set = (k: keyof typeof BLANK) => (e: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  const placed = (id: number) => {
    const t = towers.find((x) => x.id === id);
    return !!t && t.gps_lat != null && t.gps_lng != null;
  };

  const openNew = () => { setEditing(null); setForm({ ...BLANK }); setShow(true); };
  const openEdit = (l: RadioLink) => {
    setEditing(l);
    const s = (v: number | string | null) => (v == null ? '' : String(v));
    setForm({
      name: l.name, a_tower: String(l.a_tower), b_tower: String(l.b_tower),
      radio_model: l.radio_model, frequency_mhz: s(l.frequency_mhz),
      channel_width_mhz: s(l.channel_width_mhz), tx_power_dbm: s(l.tx_power_dbm),
      a_gain_dbi: s(l.a_gain_dbi), b_gain_dbi: s(l.b_gain_dbi),
      a_height_m: s(l.a_height_m), b_height_m: s(l.b_height_m),
      a_ip: l.a_ip ?? '', b_ip: l.b_ip ?? '', status: l.status,
      measured_signal_dbm: s(l.measured_signal_dbm), notes: l.notes,
    });
    setShow(true);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body: Partial<RadioLink> = {
      name: form.name, a_tower: Number(form.a_tower), b_tower: Number(form.b_tower),
      radio_model: form.radio_model, frequency_mhz: Number(form.frequency_mhz),
      channel_width_mhz: Number(form.channel_width_mhz) as RadioLink['channel_width_mhz'],
      tx_power_dbm: Number(form.tx_power_dbm),
      a_gain_dbi: num(form.a_gain_dbi), b_gain_dbi: num(form.b_gain_dbi),
      a_height_m: num(form.a_height_m), b_height_m: num(form.b_height_m),
      a_ip: form.a_ip || null, b_ip: form.b_ip || null, status: form.status,
      measured_signal_dbm: num(form.measured_signal_dbm), notes: form.notes,
    };
    try {
      if (editing) await api.pppoe.radioLinks.update(editing.id, body);
      else await api.pppoe.radioLinks.create(body);
      toast('success', editing ? 'Link updated.' : 'Link added.');
      setShow(false); setEditing(null); setForm({ ...BLANK });
      links.reload();
    } catch (err) {
      toast('error', err instanceof ApiError ? err.message : 'Failed to save the link.');
    }
  };

  const remove = async (l: RadioLink) => {
    if (!confirm(`Delete link "${l.name}"? This only removes the record, not the radios.`)) return;
    try {
      await api.pppoe.radioLinks.remove(l.id);
      toast('success', 'Link deleted.');
      links.reload();
    } catch (err) {
      toast('error', err instanceof ApiError ? err.message : 'Could not delete the link.');
    }
  };

  const unplacedPick = form.a_tower && form.b_tower
    && (!placed(Number(form.a_tower)) || !placed(Number(form.b_tower)));

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-bold uppercase font-mono flex items-center gap-2">
          <Radio className="h-4 w-4" /> Radio links (PtP backhaul)
        </h2>
        <Btn onClick={openNew}><Plus className="h-3.5 w-3.5" /> Link</Btn>
      </div>

      {show && (
        <Panel title={editing ? `Edit ${editing.name}` : 'Add point-to-point link'}>
          <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-6 gap-3 items-end">
            <Field label="Name" className="md:col-span-2"><input required value={form.name} onChange={set('name')} className={inputCls} placeholder="Main → Second station" /></Field>
            <Field label="From tower (AP end)">
              <select required value={form.a_tower} onChange={set('a_tower')} className={inputCls}>
                <option value="">Select…</option>
                {towers.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </Field>
            <Field label="To tower (station end)">
              <select required value={form.b_tower} onChange={set('b_tower')} className={inputCls}>
                <option value="">Select…</option>
                {towers.filter((t) => String(t.id) !== form.a_tower).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </Field>
            <Field label="Radio" className="md:col-span-2">
              <select value={form.radio_model} onChange={set('radio_model')} className={inputCls}>
                {RADIO_MODELS.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
              </select>
            </Field>
            <Field label="Frequency (MHz)"><input type="number" min={2400} max={6100} required value={form.frequency_mhz} onChange={set('frequency_mhz')} className={inputCls} /></Field>
            <Field label="Channel width">
              <select value={form.channel_width_mhz} onChange={set('channel_width_mhz')} className={inputCls}>
                <option value="20">20 MHz</option><option value="40">40 MHz</option><option value="80">80 MHz</option>
              </select>
            </Field>
            <Field label="TX power (dBm)"><input type="number" min={0} max={30} required value={form.tx_power_dbm} onChange={set('tx_power_dbm')} className={inputCls} /></Field>
            <Field label="Gain A / B (dBi)">
              <span className="flex gap-1">
                <input type="number" value={form.a_gain_dbi} onChange={set('a_gain_dbi')} className={inputCls} placeholder="preset" />
                <input type="number" value={form.b_gain_dbi} onChange={set('b_gain_dbi')} className={inputCls} placeholder="preset" />
              </span>
            </Field>
            <Field label="Height A / B (m)">
              <span className="flex gap-1">
                <input type="number" min={0} value={form.a_height_m} onChange={set('a_height_m')} className={inputCls} />
                <input type="number" min={0} value={form.b_height_m} onChange={set('b_height_m')} className={inputCls} />
              </span>
            </Field>
            <Field label="Status">
              <select value={form.status} onChange={set('status')} className={inputCls}>
                <option value="planned">Planned</option><option value="active">Active</option><option value="down">Down</option>
              </select>
            </Field>
            <Field label="Mgmt IP A"><input value={form.a_ip} onChange={set('a_ip')} className={inputCls} placeholder="192.168.1.20" /></Field>
            <Field label="Mgmt IP B"><input value={form.b_ip} onChange={set('b_ip')} className={inputCls} placeholder="192.168.1.21" /></Field>
            <Field label="Measured signal (dBm)"><input type="number" max={0} value={form.measured_signal_dbm} onChange={set('measured_signal_dbm')} className={inputCls} placeholder="from airOS" /></Field>
            <Field label="Notes" className="md:col-span-2"><input value={form.notes} onChange={set('notes')} className={inputCls} /></Field>
            <div className="flex gap-2">
              <Btn type="submit" variant="green">{editing ? 'Save' : 'Add'}</Btn>
              <Btn type="button" variant="outline" onClick={() => { setShow(false); setEditing(null); }}>Cancel</Btn>
            </div>
            {unplacedPick && (
              <p className="md:col-span-6 text-[11px] font-mono text-[#B26B00]">
                One of these towers has no location yet. Set it (edit the tower, drop the pin) to get distance, aim and signal.
              </p>
            )}
          </form>
        </Panel>
      )}

      <TableShell
        headers={['Link', 'Distance', 'Aim A → B / B → A', 'Expected', 'Measured', 'Est. throughput', 'Verdict', 'Status', '']}
        loading={links.rows === null}
        error={links.error}
        empty="No radio links yet. Add one to plan a backhaul between two towers."
      >
        {(links.rows ?? []).map((l: RadioLink) => {
          const b = l.budget;
          const shown = l.measured ?? (b ? { verdict: b.verdict, advice: b.advice } : null);
          return (
            <Fragment key={l.id}>
              <tr className="hover:bg-[#f0efec]/40 transition">
                <td className={tdCls}>
                  <div className="font-bold">{l.name}</div>
                  <div className="text-[11px] text-[#141414]/55 inline-flex items-center gap-1">
                    {l.a_tower_name} <ArrowRight className="h-3 w-3" /> {l.b_tower_name}
                  </div>
                </td>
                <td className={`${tdCls} font-mono`}>{b ? `${b.distance_km.toFixed(2)} km` : '—'}</td>
                <td className={`${tdCls} font-mono`}>{b ? `${deg(b.azimuth_a_to_b)} / ${deg(b.azimuth_b_to_a)}` : '—'}</td>
                <td className={`${tdCls} font-mono`}>{dbm(b?.expected_signal_dbm)}</td>
                <td className={`${tdCls} font-mono`}>
                  {dbm(l.measured_signal_dbm)}
                  {l.measured && <span className={`ml-1 text-[11px] ${l.measured.delta_db < -10 ? 'text-[#B22222]' : 'text-[#141414]/50'}`}>({l.measured.delta_db > 0 ? '+' : ''}{l.measured.delta_db})</span>}
                </td>
                <td className={`${tdCls} font-mono`}>{b && b.design_mcs != null ? `~${Math.round(b.est_throughput_mbps)} Mbps (MCS${b.design_mcs})` : '—'}</td>
                <td className={tdCls}>{shown ? <Badge color={VERDICT_COLOR[shown.verdict] ?? 'gray'}>{shown.verdict.replace('_', ' ')}</Badge> : '—'}</td>
                <td className={tdCls}><Badge color={STATUS_COLOR[l.status]}>{l.status}</Badge></td>
                <td className={tdCls}>
                  <div className="flex gap-1.5">
                    <Btn variant="outline" onClick={() => openEdit(l)} title="Edit link"><Pencil className="h-3.5 w-3.5" /></Btn>
                    <Btn variant="danger" onClick={() => remove(l)} title="Delete link"><Trash2 className="h-3.5 w-3.5" /></Btn>
                  </div>
                </td>
              </tr>
              <tr>
                <td className={`${tdCls} pt-0 text-[11px] text-[#141414]/60`} colSpan={9}>
                  {b ? (
                    <>
                      {shown?.advice} Keep the path clear by <b>{b.clearance_needed_m.toFixed(1)} m</b> around the line of sight at the midpoint
                      (60% Fresnel zone + earth bulge). Free-space loss {b.fspl_db.toFixed(1)} dB.
                    </>
                  ) : 'Place both towers on the map to plan this link.'}
                </td>
              </tr>
            </Fragment>
          );
        })}
      </TableShell>
      <p className="text-[11px] font-mono text-[#141414]/45">
        Planning estimates from free-space physics and typical datasheet figures; they assume clear line of sight.
        Enter the signal airOS shows after alignment to compare against plan.
      </p>
    </div>
  );
}
