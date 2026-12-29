import React, { useState } from 'react';
import { queueVideo } from '@/lib/channels';
import { ChannelPicker } from './ChannelPicker';

/** Queue an already finished video on one or more channels. */
export const SendToChannels: React.FC<{ jobId: number }> = ({ jobId }) => {
  const [open, setOpen] = useState(false);
  const [ids, setIds] = useState<number[]>([]);
  const [message, setMessage] = useState<string | null>(null);

  const send = async () => {
    try {
      const items = await queueVideo(jobId, ids);
      setMessage(items.length ? `Added to ${items.map((i) => i.channel_name).join(', ')}.` : 'Nothing was added.');
      setOpen(false);
      setIds([]);
    } catch (err: any) {
      setMessage(err.message);
    }
  };

  return (
    <div className="space-y-2 text-xs">
      <button type="button" onClick={() => setOpen(!open)} className="text-vantyx-accent hover:underline">
        {open ? 'Close' : 'Send to channels'}
      </button>
      {open && (
        <>
          <ChannelPicker selected={ids} onChange={setIds} />
          <button
            type="button"
            onClick={send}
            disabled={ids.length === 0}
            className="rounded bg-vantyx-accent px-3 py-1.5 font-medium text-vantyx-bg disabled:opacity-50"
          >
            Add to queue
          </button>
        </>
      )}
      {message && <p role="status" className="text-neutral-300">{message}</p>}
    </div>
  );
};
