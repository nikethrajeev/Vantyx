import React from 'react';
import { AutopilotStatus, startAutopilot } from '@/lib/channels';

interface AutopilotPanelProps {
  status: AutopilotStatus;
  busy: boolean;
  onStart: (work: () => Promise<unknown>, done: string) => void;
  formatTime: (iso: string) => string;
}

/** What the automatic video maker did last, and what it still needs from the owner. */
export const AutopilotPanel: React.FC<AutopilotPanelProps> = ({ status, busy, onStart, formatTime }) => {
  const missing = status.setup.filter((item) => !item.ready);
  return (
    <section className="space-y-3 rounded border border-vantyx-border bg-vantyx-surface p-4 text-sm">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-base font-semibold">Autopilot</h2>
        <button
          disabled={busy || !status.can_start}
          title={status.can_start ? undefined : 'Add GITHUB_WORKFLOW_PAT, or press Run workflow on GitHub'}
          onClick={() => onStart(startAutopilot, 'Started. New videos appear here in about 10 to 30 minutes.')}
          className="rounded border border-vantyx-border px-3 py-1.5 text-xs hover:border-vantyx-accent disabled:opacity-50"
        >
          Make videos now
        </button>
      </div>
      <p className="text-xs text-vantyx-textSecondary">
        {status.last_run_at
          ? status.last_run_status === 'running'
            ? `Working since ${formatTime(status.last_run_at)}.`
            : `Last run ${formatTime(status.last_run_at)}: made ${status.videos_made} video${status.videos_made === 1 ? '' : 's'}.`
          : 'It has not run yet. It runs several times a day by itself.'}
      </p>
      {status.problems.length > 0 && (
        <ul className="space-y-1 text-xs text-rose-400">
          {status.problems.map((problem) => <li key={problem}>{problem}</li>)}
        </ul>
      )}
      {missing.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer text-vantyx-accent">{missing.length} setup steps left on this server</summary>
          <ul className="mt-2 space-y-1 text-vantyx-textSecondary">
            {missing.map((item) => <li key={item.name}><b>{item.name}</b> ({item.help})</li>)}
          </ul>
        </details>
      )}
    </section>
  );
};
