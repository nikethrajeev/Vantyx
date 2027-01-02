import React, { useCallback, useEffect, useState } from 'react';
import { Channel, ChannelNumbers, getNumbers, listChannels } from '@/lib/channels';

const CARD = 'rounded border border-vantyx-border bg-vantyx-surface p-4';
const count = (n: number) => n.toLocaleString('en-IN');

/** What YouTube itself counts. Nothing on this page is estimated. */
export const AnalyticsView: React.FC = () => {
  const [channels, setChannels] = useState<Channel[] | null>(null);
  const [chosen, setChosen] = useState<number | null>(null);
  const [numbers, setNumbers] = useState<ChannelNumbers | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    listChannels()
      .then((all) => {
        const youtube = all.filter((c) => c.platform === 'youtube' && c.is_connected);
        setChannels(youtube);
        setChosen((youtube.find((c) => c.is_active) ?? youtube[0])?.id ?? null);
      })
      .catch((err) => setError(err.message));
  }, []);

  const load = useCallback(async (id: number) => {
    setLoading(true);
    setError(null);
    try {
      setNumbers(await getNumbers(id));
    } catch (err: any) {
      setNumbers(null);
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (chosen !== null) load(chosen);
  }, [chosen, load]);

  const best = numbers?.videos.length ? numbers.videos.reduce((a, b) => (b.views > a.views ? b : a)) : null;

  return (
    <div className="mx-auto max-w-5xl space-y-6 text-vantyx-textPrimary">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <select
          aria-label="Channel"
          value={chosen ?? ''}
          onChange={(e) => setChosen(Number(e.target.value))}
          className="rounded border border-vantyx-border bg-vantyx-surface px-3 py-2 text-sm"
        >
          {(channels ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        <button
          disabled={loading || chosen === null}
          onClick={() => chosen !== null && load(chosen)}
          className="rounded border border-vantyx-border px-3 py-1.5 text-xs hover:border-vantyx-accent disabled:opacity-50"
        >
          {loading ? 'Asking YouTube…' : 'Refresh'}
        </button>
      </div>

      {error && <p role="alert" className={`${CARD} text-sm text-rose-400`}>{error}</p>}
      {channels?.length === 0 && <p className={`${CARD} text-sm`}>Connect a YouTube channel on the Channels page first.</p>}

      {numbers && (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            {[['Subscribers', numbers.subscribers], ['Views in total', numbers.views], ['Public videos', numbers.videos.length]].map(
              ([label, value]) => (
                <div key={label} className={CARD}>
                  <p className="text-xs text-vantyx-textSecondary">{label}</p>
                  <p className="mt-1 text-2xl font-semibold">{count(Number(value))}</p>
                </div>
              )
            )}
          </div>

          {best && best.views > 0 && (
            <p className={`${CARD} text-sm`}>
              Most watched: <span className="font-medium">{best.title}</span> with {count(best.views)} views
            </p>
          )}

          <div className={`${CARD} overflow-x-auto`}>
            {numbers.videos.length === 0 ? (
              <p className="text-sm">No public videos yet.</p>
            ) : (
              <table className="w-full text-left text-sm">
                <thead className="text-xs text-vantyx-textSecondary">
                  <tr>
                    <th className="pb-2 font-normal">Video</th>
                    <th className="pb-2 font-normal">Posted</th>
                    <th className="pb-2 text-right font-normal">Views</th>
                    <th className="pb-2 text-right font-normal">Likes</th>
                    <th className="pb-2 text-right font-normal">Comments</th>
                  </tr>
                </thead>
                <tbody>
                  {numbers.videos.map((v) => (
                    <tr key={v.url} className="border-t border-vantyx-border">
                      <td className="py-2 pr-3">
                        <a href={v.url} target="_blank" rel="noreferrer" className="hover:underline">{v.title}</a>
                      </td>
                      <td className="whitespace-nowrap py-2 pr-3 text-xs text-vantyx-textSecondary">
                        {new Date(v.published_at).toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short' })}
                      </td>
                      <td className="py-2 text-right">{count(v.views)}</td>
                      <td className="py-2 text-right">{count(v.likes)}</td>
                      <td className="py-2 text-right">{count(v.comments)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
          <p className="text-xs text-vantyx-textSecondary">
            These numbers come straight from YouTube. YouTube can take a few hours to count new views.
          </p>
        </>
      )}
    </div>
  );
};
