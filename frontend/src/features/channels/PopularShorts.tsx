import React, { useEffect, useState } from 'react';
import { PopularShort, listPopular } from '@/lib/channels';

/** The most watched recent Shorts about a channel's topic. */
export const PopularShorts: React.FC<{ channelId: number }> = ({ channelId }) => {
  const [videos, setVideos] = useState<PopularShort[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    listPopular(channelId)
      .then((found) => active && setVideos(found))
      .catch((err) => active && setError(err.message));
    return () => {
      active = false;
    };
  }, [channelId]);

  if (error) return <p role="alert" className="text-xs text-rose-400">{error}</p>;
  if (!videos) return <p className="text-xs text-vantyx-textSecondary">Looking on YouTube…</p>;
  if (videos.length === 0) return <p className="text-xs text-vantyx-textSecondary">Nothing found. Try other hashtags or another topic with Edit.</p>;

  return (
    <div className="space-y-2 border-t border-vantyx-border pt-2 text-xs">
      <p className="text-vantyx-textSecondary">Most watched Shorts of the last 14 days. Use them for ideas, not to copy.</p>
      <ol className="space-y-1">
        {videos.map((v) => (
          <li key={v.url} className="flex justify-between gap-3">
            <a href={v.url} target="_blank" rel="noreferrer" className="min-w-0 truncate hover:underline" title={v.title}>
              {v.title}
            </a>
            <span className="shrink-0 text-vantyx-accent">{v.views.toLocaleString('en-IN')} views</span>
          </li>
        ))}
      </ol>
    </div>
  );
};
