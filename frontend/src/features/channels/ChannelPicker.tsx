import React, { useEffect, useState } from 'react';
import { Channel, listChannels } from '@/lib/channels';

interface ChannelPickerProps {
  selected: number[];
  onChange: (ids: number[]) => void;
}

/** Checkboxes for choosing where finished videos go. Shows nothing until a channel exists. */
export const ChannelPicker: React.FC<ChannelPickerProps> = ({ selected, onChange }) => {
  const [channels, setChannels] = useState<Channel[]>([]);

  useEffect(() => {
    let active = true;
    Promise.resolve()
      .then(listChannels)
      .then((all) => active && setChannels(all.filter((c) => c.is_active)))
      .catch(() => undefined); // the rest of the page still works without channels
    return () => {
      active = false;
    };
  }, []);

  if (channels.length === 0) return null;

  return (
    <fieldset className="space-y-2">
      <legend className="text-xs font-medium text-neutral-300">Send the finished videos to</legend>
      <div className="flex flex-wrap gap-2">
        {channels.map((c) => (
          <label
            key={c.id}
            className={`flex cursor-pointer items-center gap-2 rounded border px-3 py-1.5 text-xs ${
              selected.includes(c.id) ? 'border-vantyx-accent text-white' : 'border-neutral-700 text-neutral-400'
            }`}
          >
            <input
              type="checkbox"
              checked={selected.includes(c.id)}
              onChange={() =>
                onChange(selected.includes(c.id) ? selected.filter((id) => id !== c.id) : [...selected, c.id])
              }
            />
            {c.name} · {c.platform === 'youtube' ? 'YouTube' : 'Instagram'}
          </label>
        ))}
      </div>
      {selected.length === 0 && (
        <p className="text-xs text-vantyx-accent">No channel chosen: videos will be made but not queued for posting.</p>
      )}
    </fieldset>
  );
};
