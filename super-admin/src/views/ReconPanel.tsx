import { useState } from 'react';
import { Upload, CheckCircle2, AlertTriangle, Ban } from 'lucide-react';
import { api, dt, ksh, type ReconFlag, type StatementImport } from '../api/client';
import { Btn, Empty, ErrorBox, Panel, RefreshBtn, Spinner, Table, td, toast, useLoad } from '../components/ui';

/**
 * Reconciliation: our books against the money that actually moved.
 *
 * Import the M-Pesa organisation statement (and the I&M bank statement) as CSV. Every line is
 * matched to a payment or payout by reference AND amount; matched payments are released for
 * withdrawal; anything that disagrees becomes a flag. A flag against an ISP pauses their
 * withdrawals until it is resolved here, with a note recorded against your name.
 */
export default function ReconPanel() {
  const imports = useLoad(() => api.recon.statements(), []);
  const flags = useLoad(() => api.recon.flags(), []);
  const [source, setSource] = useState<'mpesa' | 'bank'>('mpesa');
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState<Record<number, string>>({});

  const reload = () => {
    imports.reload();
    flags.reload();
  };

  const upload = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    try {
      const content = await file.text();
      const r = await api.recon.importStatement({ source, filename: file.name, content });
      const s = r.summary;
      toast(
        s.open_flags ? 'red' : 'green',
        `Imported ${r.row_count} rows: ${s.matched} matched, ${s.mismatch} different, ${s.unknown} unknown, ${s.open_flags} flag(s).`,
      );
      reload();
    } catch (e) {
      toast('red', e instanceof Error ? e.message : 'Could not import that statement.');
    } finally {
      setBusy(false);
    }
  };

  const resolveFlag = async (f: ReconFlag) => {
    try {
      await api.recon.resolve(f.id, (notes[f.id] || '').trim());
      toast('green', 'Resolved.');
      reload();
    } catch (e) {
      toast('red', e instanceof Error ? e.message : 'Could not resolve.');
    }
  };

  const stale = (iso: string | null) => !iso || Date.now() - new Date(iso).getTime() > 2 * 86400000;

  return (
    <div className="space-y-5">
      <Panel
        title="Reconciliation"
        subtitle="Import statements to check every shilling against what actually moved. Matching payments are released for withdrawal; disagreements become flags."
        right={<RefreshBtn onClick={reload} />}
      >
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={source}
            onChange={(e) => setSource(e.target.value as 'mpesa' | 'bank')}
            className="border px-2 py-1.5 text-xs"
            style={{ borderColor: 'var(--border)' }}
          >
            <option value="mpesa">M-Pesa organisation statement (CSV)</option>
            <option value="bank">Bank statement, I&amp;M (CSV)</option>
          </select>
          <label className="inline-flex cursor-pointer items-center gap-1.5 border px-3 py-1.5 text-xs font-bold" style={{ borderColor: 'var(--border)' }}>
            <Upload className="h-3.5 w-3.5" /> {busy ? 'Importing…' : 'Import statement'}
            <input
              type="file"
              accept=".csv,text/csv"
              className="hidden"
              disabled={busy}
              onChange={(e) => { upload(e.target.files?.[0]); e.currentTarget.value = ''; }}
            />
          </label>
          {imports.data && (
            <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
              {(['mpesa', 'bank'] as const).map((s) => {
                const until = imports.data!.covered_until[s];
                return (
                  <span key={s} className="mr-3" style={{ color: stale(until) ? 'var(--danger, #B22222)' : undefined }}>
                    {s === 'mpesa' ? 'M-Pesa' : 'Bank'} covered until {until ? dt(until) : 'never'}
                    {stale(until) ? ' (import a newer statement)' : ''}
                  </span>
                );
              })}
            </span>
          )}
        </div>
      </Panel>

      <Panel title="Open flags" subtitle="Disagreements between the statement and our books. Those against an ISP pause that ISP's withdrawals.">
        {flags.error ? (
          <ErrorBox message={flags.error} onRetry={flags.reload} />
        ) : !flags.data ? (
          <Spinner />
        ) : flags.data.results.length === 0 ? (
          <Empty message="No open flags: the statements agree with our books." />
        ) : (
          <Table head={['Found', 'Problem', 'ISP', 'Reference', 'Amount', 'Detail', 'Resolve']}>
            {flags.data.results.map((f) => (
              <tr key={f.id} className="align-top">
                <td className={`${td} whitespace-nowrap tnum`}>{dt(f.detected_at)}</td>
                <td className={`${td} text-xs`}>
                  <span className="inline-flex items-center gap-1 font-bold">
                    <AlertTriangle className="h-3.5 w-3.5" /> {f.kind_label}
                  </span>
                  {f.blocks_withdrawals && (
                    <div className="mt-1 inline-flex items-center gap-1 text-[11px]" style={{ color: 'var(--danger, #B22222)' }}>
                      <Ban className="h-3 w-3" /> withdrawals paused
                    </div>
                  )}
                </td>
                <td className={td}>{f.isp || '—'}</td>
                <td className={`${td} font-mono text-xs`}>{f.reference}</td>
                <td className={`${td} tnum font-bold`}>{ksh(f.amount)}</td>
                <td className={`${td} text-[11px]`} style={{ color: 'var(--text-secondary)' }}>{f.detail}</td>
                <td className={td}>
                  <div className="flex items-center gap-1.5">
                    <input
                      value={notes[f.id] || ''}
                      onChange={(e) => setNotes({ ...notes, [f.id]: e.target.value })}
                      placeholder="What you found"
                      className="w-40 border px-2 py-1 text-xs"
                      style={{ borderColor: 'var(--border)' }}
                    />
                    <Btn onClick={() => resolveFlag(f)}>
                      <CheckCircle2 className="h-3.5 w-3.5" /> Resolve
                    </Btn>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>

      <Panel title="Imported statements">
        {imports.error ? (
          <ErrorBox message={imports.error} onRetry={imports.reload} />
        ) : !imports.data ? (
          <Spinner />
        ) : imports.data.results.length === 0 ? (
          <Empty message="No statements imported yet." />
        ) : (
          <Table head={['Imported', 'Type', 'Period', 'Rows', 'Matched', 'Different', 'Unknown', 'Labelled', 'Closing balance', 'Owed to ISPs']}>
            {imports.data.results.map((s: StatementImport) => (
              <tr key={s.id}>
                <td className={`${td} whitespace-nowrap tnum`}>{dt(s.created_at)}</td>
                <td className={`${td} text-xs uppercase`}>{s.source}</td>
                <td className={`${td} text-[11px] whitespace-nowrap`}>
                  {s.period_start ? dt(s.period_start) : '—'} → {s.period_end ? dt(s.period_end) : '—'}
                </td>
                <td className={`${td} tnum`}>{s.row_count} <span style={{ color: 'var(--text-muted)' }}>({s.new_rows} new)</span></td>
                <td className={`${td} tnum`}>{s.summary.matched}</td>
                <td className={`${td} tnum`}>{s.summary.mismatch}</td>
                <td className={`${td} tnum`}>{s.summary.unknown}</td>
                <td className={`${td} tnum`}>{s.summary.ignored}</td>
                <td className={`${td} tnum`}>{s.closing_balance != null ? ksh(s.closing_balance) : '—'}</td>
                <td className={`${td} tnum`}>{ksh(s.summary.owed_to_isps)}</td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>
    </div>
  );
}
