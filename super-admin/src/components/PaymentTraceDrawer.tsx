import { useEffect } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  MinusCircle,
  X,
  XCircle,
  type LucideIcon,
} from 'lucide-react';
import {
  api,
  dt,
  ksh,
  type PaymentTrace,
  type TraceKind,
  type TraceStep,
  type TraceStepState,
} from '../api/client';
import { Badge, Btn, ErrorBox, Spinner, useLoad, type Tone } from './ui';

/**
 * "I paid and nothing happened" — answered without the codebase.
 *
 * Walks one payment through every record it should have touched (M-Pesa's answer, the
 * wallet, provider verification, the router session or the line, invoices, the receipt
 * SMS) and says which step the money stopped at. Opened from a search hit.
 */

const KIND_LABEL: Record<TraceKind, string> = {
  hotspot: 'Hotspot payment',
  c2b: 'Broadband payment',
  topup: 'ISP top-up',
};

const STEP_STYLE: Record<TraceStepState, { icon: LucideIcon; color: string; word: string }> = {
  ok: { icon: CheckCircle2, color: '#228B22', word: 'Done' },
  warn: { icon: AlertTriangle, color: '#B26B00', word: 'Needs a look' },
  fail: { icon: XCircle, color: '#B22222', word: 'Stopped here' },
  wait: { icon: Clock, color: '#2563EB', word: 'In progress' },
  skip: { icon: MinusCircle, color: 'rgba(20,20,20,0.35)', word: 'Not applicable' },
};

const VERDICT: Record<PaymentTrace['verdict']['state'], { tone: Tone; title: string; bg: string }> =
  {
    ok: { tone: 'green', title: 'Went through', bg: 'rgba(34,139,34,0.06)' },
    attention: { tone: 'amber', title: 'Needs a look', bg: 'rgba(178,107,0,0.07)' },
    stuck: { tone: 'red', title: 'Stuck', bg: 'rgba(178,34,34,0.07)' },
    in_progress: { tone: 'blue', title: 'In progress', bg: 'rgba(37,99,235,0.06)' },
  };

export default function PaymentTraceDrawer({
  kind,
  id,
  onClose,
}: {
  kind: TraceKind;
  id: number;
  onClose: () => void;
}) {
  const { data, error, reload } = useLoad(() => api.trace(kind, id), [kind, id]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      style={{ background: 'rgba(0,0,0,0.45)' }}
      onClick={onClose}
    >
      <aside
        role="dialog"
        aria-label="Payment journey"
        className="h-full w-full max-w-xl bg-white border-l border-[#141414] overflow-y-auto"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="sticky top-0 bg-white border-b border-[#141414] px-5 py-3 flex items-center justify-between gap-3 z-10">
          <div className="min-w-0">
            <p className="text-[10px] font-mono uppercase tracking-wide text-[#141414]/60">
              {KIND_LABEL[kind]} · journey
            </p>
            <h2 className="text-sm font-black font-mono truncate">
              {data ? `${ksh(data.summary.amount)} · ${data.summary.reference || `#${id}`}` : `#${id}`}
            </h2>
          </div>
          <Btn onClick={onClose} title="Close (Esc)">
            <X className="h-3.5 w-3.5" />
          </Btn>
        </header>

        <div className="p-5 space-y-5">
          {!data && !error && <Spinner />}
          {error && <ErrorBox message={error} onRetry={reload} />}
          {data && <TraceBody t={data} />}
        </div>
      </aside>
    </div>
  );
}

function TraceBody({ t }: { t: PaymentTrace }) {
  const v = VERDICT[t.verdict.state];
  return (
    <>
      <section className="border border-[#141414] p-4" style={{ background: v.bg }}>
        <div className="flex items-center gap-2 mb-1.5">
          <Badge tone={v.tone}>{v.title}</Badge>
          <Badge tone="blue">{t.tenant ? t.tenant.slug : 'no ISP (unmatched)'}</Badge>
        </div>
        <p className="text-xs font-mono leading-relaxed">{t.verdict.headline}</p>
      </section>

      <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-[11px] font-mono">
        <Fact k="Phone / payer" v={t.summary.phone || '—'} />
        <Fact k="Status" v={t.summary.status} />
        {t.summary.plan && <Fact k="Package" v={t.summary.plan} />}
        {t.summary.account && <Fact k="Account typed" v={t.summary.account} />}
        {t.summary.channel && <Fact k="Channel" v={t.summary.channel} />}
        <Fact k="Started" v={dt(t.summary.at)} />
        {t.tenant && <Fact k="ISP" v={t.tenant.name} />}
      </dl>

      <section>
        <h3 className="text-xs font-bold font-mono uppercase tracking-wide mb-3">Step by step</h3>
        <ol className="relative">
          {t.steps.map((s, i) => (
            <StepRow key={s.key} s={s} last={i === t.steps.length - 1} />
          ))}
        </ol>
      </section>

      {t.events.length > 0 && (
        <section>
          <h3 className="text-xs font-bold font-mono uppercase tracking-wide mb-2">
            Recorded events
          </h3>
          <ul className="space-y-1.5">
            {t.events.map((e, i) => (
              <li key={i} className="text-[11px] font-mono flex gap-3">
                <span className="text-[#141414]/50 whitespace-nowrap tnum">{dt(e.at)}</span>
                <span className="min-w-0">
                  <span className="font-bold">{e.action.replaceAll('_', ' ')}</span>
                  <span className="text-[#141414]/60"> · {e.actor}</span>
                  {Object.keys(e.detail).length > 0 && (
                    <span className="block text-[#141414]/60 break-words">
                      {Object.entries(e.detail)
                        .filter(([, val]) => val !== '' && val !== null)
                        .map(([k, val]) => `${k}: ${String(val)}`)
                        .join(' · ')}
                    </span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {t.raw != null && (
        <details className="border border-[#141414]/30">
          <summary className="cursor-pointer px-3 py-2 text-[11px] font-mono font-bold uppercase">
            What the provider sent (raw)
          </summary>
          <pre className="px-3 pb-3 text-[10px] font-mono overflow-x-auto whitespace-pre-wrap break-all">
            {JSON.stringify(t.raw, null, 2)}
          </pre>
        </details>
      )}
    </>
  );
}

function StepRow({ s, last }: { s: TraceStep; last: boolean }) {
  const style = STEP_STYLE[s.state];
  const Icon = style.icon;
  const facts = Object.entries(s.facts).filter(
    ([, v]) => v !== '' && v !== null && v !== undefined && !(Array.isArray(v) && !v.length),
  );
  return (
    <li className="relative pl-8 pb-4">
      {!last && (
        <span className="absolute left-[9px] top-5 bottom-0 w-px" style={{ background: '#141414', opacity: 0.2 }} />
      )}
      <Icon className="absolute left-0 top-0.5 h-[19px] w-[19px]" style={{ color: style.color }} />
      <div className="flex items-baseline justify-between gap-3">
        <p
          className="text-xs font-bold font-mono"
          style={s.state === 'skip' ? { color: 'rgba(20,20,20,0.45)' } : undefined}
        >
          {s.label}
          <span className="ml-2 text-[10px] font-normal uppercase" style={{ color: style.color }}>
            {style.word}
          </span>
        </p>
        {s.at && (
          <span className="text-[10px] font-mono text-[#141414]/50 whitespace-nowrap tnum">
            {dt(s.at)}
          </span>
        )}
      </div>
      <p
        className="text-[11px] font-mono leading-relaxed mt-0.5"
        style={{ color: s.state === 'skip' ? 'rgba(20,20,20,0.45)' : undefined }}
      >
        {s.detail}
      </p>
      {facts.length > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer text-[10px] font-mono text-[#141414]/50">
            details
          </summary>
          <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[10px] font-mono">
            {facts.map(([k, v]) => (
              <FactRow key={k} k={k} v={v} />
            ))}
          </dl>
        </details>
      )}
    </li>
  );
}

function FactRow({ k, v }: { k: string; v: unknown }) {
  const text =
    typeof v === 'object' ? JSON.stringify(v) : typeof v === 'boolean' ? (v ? 'yes' : 'no') : String(v);
  return (
    <>
      <dt className="text-[#141414]/50">{k.replaceAll('_', ' ')}</dt>
      <dd className="break-all">{text}</dd>
    </>
  );
}

function Fact({ k, v }: { k: string; v: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-[#141414]/50">{k}</dt>
      <dd className="truncate">{v}</dd>
    </div>
  );
}
