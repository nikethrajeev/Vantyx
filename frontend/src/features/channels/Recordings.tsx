import React, { useCallback, useEffect, useState } from 'react';
import { Recording, listRecordings, uploadRecording } from '@/lib/channels';

const STATUS: Record<Recording['status'], string> = {
  uploading: 'Upload not finished',
  waiting: 'Waiting to start',
  working: 'Making clips',
  done: 'Done',
  failed: 'No clips',
};

/** Upload your own video; VANTYX cuts it into clips that wait for your OK. */
export const Recordings: React.FC<{ channelId: number; onDone: () => void }> = ({ channelId, onDone }) => {
  const [items, setItems] = useState<Recording[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const [note, setNote] = useState('');
  const [progress, setProgress] = useState<number | null>(null);
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);

  const load = useCallback(
    () => listRecordings().then((all) => setItems(all.filter((r) => r.channel_id === channelId).slice(0, 5))),
    [channelId]
  );
  useEffect(() => {
    load().catch((err) => setMessage({ error: true, text: err.message }));
  }, [load]);

  const upload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!file) return;
    setMessage(null);
    setProgress(0);
    try {
      await uploadRecording(channelId, file, note, setProgress);
      setMessage({ error: false, text: 'Uploaded. Your clips appear under “Needs you” in about 15 to 40 minutes.' });
      setFile(null);
      setNote('');
      onDone();
    } catch (err: any) {
      setMessage({ error: true, text: err.message });
    } finally {
      setProgress(null);
      load().catch(() => undefined);
    }
  };

  return (
    <div className="space-y-3 border-t border-vantyx-border pt-3 text-xs">
      <form onSubmit={upload} className="space-y-2">
        <p className="text-vantyx-textSecondary">
          Upload a video you recorded or made yourself, with sound. Best under 15 minutes; at most 1 GB.
        </p>
        <input
          key={file ? 'chosen' : 'empty'}
          type="file"
          accept="video/*"
          aria-label="Your video"
          disabled={progress !== null}
          onChange={(e) => e.target.files?.[0] && setFile(e.target.files[0])}
          className={file ? 'hidden' : 'block w-full'}
        />
        {file && <p className="break-words">{file.name} ({Math.ceil(file.size / 1048576)} MB)</p>}
        <input
          aria-label="What is it about?"
          placeholder="What is it about? Example: GTA 5 vs GTA 6 police"
          maxLength={300}
          value={note}
          disabled={progress !== null}
          onChange={(e) => setNote(e.target.value)}
          className="w-full rounded border border-vantyx-border bg-vantyx-surface px-3 py-2"
        />
        {progress === null ? (
          <button
            type="submit"
            disabled={!file}
            className="rounded bg-vantyx-accent px-3 py-1.5 font-medium text-black disabled:opacity-50"
          >
            Upload and make clips
          </button>
        ) : (
          <p role="status">
            Uploading {progress}%. Keep this page open.
            <progress value={progress} max={100} className="mt-1 block w-full" />
          </p>
        )}
      </form>
      {message && (
        <p role={message.error ? 'alert' : 'status'} className={message.error ? 'text-rose-400' : 'text-emerald-400'}>
          {message.text}
        </p>
      )}
      <ul className="space-y-1">
        {items.map((r) => (
          <li key={r.id} className="break-words">
            {r.name}: <span className="text-vantyx-accent">{STATUS[r.status]}{r.status === 'done' && `, ${r.clips} clips`}</span>
            {r.problem && <span className="text-vantyx-textSecondary"> ({r.problem})</span>}
          </li>
        ))}
      </ul>
    </div>
  );
};
