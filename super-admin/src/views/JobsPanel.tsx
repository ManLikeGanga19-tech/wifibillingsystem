import { useState } from 'react';
import { Clock, Play } from 'lucide-react';
import { ApiError, api, dt, num, type Job, type JobState } from '../api/client';
import { Badge, Btn, Empty, ErrorBox, Panel, RefreshBtn, Spinner, Table, td, toast, useLoad } from '../components/ui';

/**
 * Background jobs: is every scheduled job actually running, and did it work last time?
 *
 * Sweeps, suspensions, invoicing, reconciliation and automatic payouts all run on the
 * scheduler. When it dies, or a job crashes every run, nothing errors in front of anyone:
 * the work just stops. This is where that becomes visible, with the error, without a shell.
 */

const TONE: Record<JobState, 'green' | 'red' | 'amber' | 'gray'> = {
  ok: 'green',
  failing: 'red',
  overdue: 'amber',
  never: 'gray',
};
const ORDER: Record<JobState, number> = { failing: 0, overdue: 1, never: 2, ok: 3 };

function ago(iso: string | null) {
  if (!iso) return 'never';
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 0) return dt(iso);
  if (s < 90) return `${s}s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} h ago`;
  return dt(iso);
}

export default function JobsPanel() {
  const [task, setTask] = useState('');
  const { data, error, reload } = useLoad(() => api.jobs(task), [task]);
  const [openTrace, setOpenTrace] = useState<number | null>(null);

  const run = async (j: Job) => {
    try {
      await api.runJob(j.task);
      toast('green', `${j.name} queued. Refresh in a moment to see it run.`);
    } catch (e) {
      toast('red', e instanceof ApiError && e.status === 403 ? 'Only the platform owner can run jobs.' : e instanceof Error ? e.message : 'Could not queue it.');
    }
  };

  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (!data) return <Spinner />;

  const jobs = [...data.jobs].sort((a, b) => ORDER[a.state] - ORDER[b.state] || a.name.localeCompare(b.name));

  return (
    <div className="space-y-5">
      <Panel
        title="Background jobs"
        subtitle={
          data.scheduler.alive
            ? `Scheduler running (last job started ${ago(data.scheduler.last_activity_at)}). ${data.counts.ok} healthy, ${data.counts.failing} failing, ${data.counts.overdue} overdue, ${data.counts.never} not run yet.`
            : 'SCHEDULER NOT RUNNING. No scheduled job has started in the last few minutes: sweeps, suspensions, invoicing, reconciliation and payouts have stopped. Restart the beat service.'
        }
        right={<RefreshBtn onClick={reload} />}
      >
        {!data.scheduler.alive && (
          <div className="mb-3 p-3 text-xs font-mono font-bold uppercase text-[#B22222] bg-[rgba(178,34,34,0.06)] border border-[#B22222]/40">
            Scheduler down since {data.scheduler.last_activity_at ? dt(data.scheduler.last_activity_at) : 'it was installed'}
          </div>
        )}
        <Table head={['Job', 'Schedule', 'State', 'Last run', 'Next due', '']}>
          {jobs.map((j) => (
            <tr key={j.task} className="hover:bg-[#f0efec] transition align-top">
              <td className={`${td} max-w-[16rem]`}>
                <span className="block font-medium truncate" title={j.task}>{j.name}</span>
                {j.state === 'failing' && j.last_error && (
                  <span className="block text-[10px] mt-0.5 text-[#B22222] leading-snug break-words">
                    {j.last_error}
                  </span>
                )}
              </td>
              <td className={`${td} whitespace-nowrap text-[11px]`} style={{ color: 'var(--text-secondary)' }}>
                {j.schedule}
              </td>
              <td className={td}>
                <Badge tone={TONE[j.state]}>{j.state === 'never' ? 'not run' : j.state}</Badge>
                {j.failures > 0 && (
                  <button
                    className="block text-[10px] mt-0.5 underline cursor-pointer"
                    style={{ color: 'var(--text-muted)' }}
                    onClick={() => setTask(task === j.task ? '' : j.task)}
                  >
                    {num(j.failures)} failure{j.failures === 1 ? '' : 's'}
                  </button>
                )}
              </td>
              <td className={`${td} whitespace-nowrap tnum text-[11px]`}>
                {ago(j.last_started_at)}
                {j.last_duration_ms != null && (
                  <span className="block text-[10px]" style={{ color: 'var(--text-muted)' }}>
                    took {j.last_duration_ms < 1000 ? `${j.last_duration_ms} ms` : `${(j.last_duration_ms / 1000).toFixed(1)} s`}
                  </span>
                )}
              </td>
              <td className={`${td} whitespace-nowrap tnum text-[11px]`} style={{ color: 'var(--text-secondary)' }}>
                {j.next_due_at ? dt(j.next_due_at) : '-'}
              </td>
              <td className={td}>
                <Btn onClick={() => run(j)} title="Queue this job now (owner only)">
                  <Play className="h-3.5 w-3.5" /> Run now
                </Btn>
              </td>
            </tr>
          ))}
        </Table>
      </Panel>

      <Panel
        title={task ? `Failures: ${task}` : 'Recent task failures'}
        subtitle={`Every background task that crashed, scheduled or not (provisioning, SMS, sweeps). ${num(data.failures_24h)} in the last 24 hours. Kept 30 days.`}
        right={
          task ? (
            <Btn onClick={() => setTask('')}>Show all</Btn>
          ) : (
            <Clock className="h-4 w-4" style={{ color: 'var(--text-muted)' }} />
          )
        }
      >
        {data.failures.length === 0 ? (
          <Empty message="No task has crashed." />
        ) : (
          <div className="divide-y divide-[#141414]/10">
            {data.failures.map((f) => (
              <div key={f.id} className="py-2.5">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <span className="text-[11px] tnum whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
                    {dt(f.failed_at)}
                  </span>
                  <span className="text-xs font-mono font-bold break-all">{f.task}</span>
                </div>
                <p className="text-xs text-[#B22222] mt-1 break-words">{f.error}</p>
                {f.args && f.args !== '((), {})' && (
                  <p className="text-[10px] font-mono mt-0.5 break-all" style={{ color: 'var(--text-muted)' }}>
                    {f.args}
                  </p>
                )}
                {f.traceback && (
                  <button
                    className="text-[10px] font-mono underline mt-1 cursor-pointer"
                    style={{ color: 'var(--text-secondary)' }}
                    onClick={() => setOpenTrace(openTrace === f.id ? null : f.id)}
                  >
                    {openTrace === f.id ? 'Hide' : 'Show'} traceback
                  </button>
                )}
                {openTrace === f.id && (
                  <pre className="mt-2 p-2 text-[10px] leading-snug bg-[#f8f8f6] border border-[#141414]/15 overflow-x-auto max-h-80">
                    {f.traceback}
                  </pre>
                )}
              </div>
            ))}
          </div>
        )}
      </Panel>
    </div>
  );
}
