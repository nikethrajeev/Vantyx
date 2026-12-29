import React, { useCallback, useEffect, useState } from 'react';
import { getRenderStreamUrl, getRenderThumbnailUrl } from '@/lib/api';
import {
  Channel,
  ChannelSettings,
  Platform,
  QueueItem,
  Visibility,
  approveItem,
  connectChannel,
  createChannel,
  deleteChannel,
  disconnectChannel,
  listChannels,
  listQueue,
  rejectItem,
  renameItem,
  updateChannel,
} from '@/lib/channels';

const PLATFORM: Record<Platform, string> = { youtube: 'YouTube', instagram: 'Instagram' };
const STATUS: Record<QueueItem['status'], string> = {
  awaiting_approval: 'Needs your OK',
  scheduled: 'Scheduled',
  publishing: 'Posting now',
  published: 'Posted',
  failed: 'Failed',
};
const CARD = 'rounded border border-vantyx-border bg-vantyx-surface p-4';
const INPUT = 'mt-1 w-full rounded border border-vantyx-border bg-vantyx-bg px-3 py-2 text-sm text-vantyx-textPrimary';
const BUTTON =
  'rounded border border-vantyx-border px-3 py-1.5 text-xs hover:border-vantyx-accent disabled:opacity-50';
const PRIMARY = 'rounded bg-vantyx-accent px-3 py-1.5 text-xs font-medium text-vantyx-bg disabled:opacity-50';

const EMPTY: ChannelSettings = {
  name: '',
  hashtags: '',
  slots: ['09:00', '13:00', '17:00', '21:00'],
  auto_approve: false,
  visibility: 'public',
};

function formatTime(iso: string): string {
  // SQLite returns UTC without a zone, which browsers would read as local time
  const utc = /(Z|[+-]\d\d:\d\d)$/.test(iso) ? iso : `${iso}Z`;
  return new Date(utc).toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata',
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    hour: 'numeric',
    minute: '2-digit',
  });
}

const ChannelForm: React.FC<{
  channel?: Channel;
  onSave: (settings: ChannelSettings, platform: Platform) => Promise<void>;
  onCancel: () => void;
}> = ({ channel, onSave, onCancel }) => {
  const [platform, setPlatform] = useState<Platform>(channel?.platform ?? 'youtube');
  const [form, setForm] = useState<ChannelSettings>(channel ?? EMPTY);
  const [slots, setSlots] = useState(form.slots.join(', '));
  const set = (patch: Partial<ChannelSettings>) => setForm({ ...form, ...patch });

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const { name, hashtags, auto_approve, visibility } = form;
    onSave(
      {
        name: name.trim(),
        hashtags,
        auto_approve,
        visibility,
        slots: slots.split(/[\s,]+/).filter(Boolean).map((s) => s.padStart(5, '0')),
      },
      platform
    );
  };

  return (
    <form onSubmit={submit} className={`${CARD} grid gap-4 text-sm md:grid-cols-2`}>
      {!channel && (
        <label>
          Platform
          <select value={platform} onChange={(e) => setPlatform(e.target.value as Platform)} className={INPUT}>
            <option value="youtube">YouTube</option>
            <option value="instagram">Instagram</option>
          </select>
        </label>
      )}
      <label>
        Name
        <input required maxLength={128} value={form.name} onChange={(e) => set({ name: e.target.value })} className={INPUT} />
      </label>
      <label>
        Hashtags
        <input
          maxLength={512}
          placeholder="#GTA6 #gaming"
          value={form.hashtags ?? ''}
          onChange={(e) => set({ hashtags: e.target.value })}
          className={INPUT}
        />
      </label>
      <label>
        Posting times (24-hour, India time)
        <input required value={slots} onChange={(e) => setSlots(e.target.value)} className={INPUT} />
      </label>
      {platform === 'youtube' && (
        <label>
          Who can watch
          <select
            value={form.visibility}
            onChange={(e) => set({ visibility: e.target.value as Visibility })}
            className={INPUT}
          >
            <option value="public">Everyone (public)</option>
            <option value="unlisted">Anyone with the link (unlisted)</option>
            <option value="private">Only me (private)</option>
          </select>
        </label>
      )}
      <label className="flex items-center gap-2 self-end pb-2">
        <input type="checkbox" checked={form.auto_approve} onChange={(e) => set({ auto_approve: e.target.checked })} />
        Post without asking me first
      </label>
      <div className="flex gap-2 md:col-span-2">
        <button type="submit" className={PRIMARY}>{channel ? 'Save' : 'Add channel'}</button>
        <button type="button" onClick={onCancel} className={BUTTON}>Cancel</button>
      </div>
    </form>
  );
};

const QueueCard: React.FC<{ item: QueueItem; act: (work: () => Promise<unknown>) => Promise<void>; busy: boolean }> = ({
  item,
  act,
  busy,
}) => {
  const [title, setTitle] = useState(item.title);
  const [playing, setPlaying] = useState(false);
  const editable = ['awaiting_approval', 'scheduled', 'failed'].includes(item.status);

  const save = async () => {
    if (title.trim() && title !== item.title) await renameItem(item.id, title.trim());
  };

  return (
    <li className={`${CARD} flex gap-4`}>
      {playing ? (
        <video src={getRenderStreamUrl(item.render_job_id)} controls autoPlay className="h-56 w-32 shrink-0 bg-black" />
      ) : (
        <button
          type="button"
          onClick={() => setPlaying(true)}
          aria-label={`Play ${item.title}`}
          className="flex h-56 w-32 shrink-0 items-center justify-center bg-black bg-cover bg-center text-xs"
          style={{ backgroundImage: `url("${getRenderThumbnailUrl(item.render_job_id)}")` }}
        >
          <span className="rounded bg-black/70 px-2 py-1">▶ Play</span>
        </button>
      )}
      <div className="min-w-0 flex-1 space-y-2 text-sm">
        <p className="text-xs text-vantyx-textSecondary">
          {item.channel_name} · {PLATFORM[item.platform]} · {formatTime(item.scheduled_time)}
        </p>
        {editable ? (
          <input
            aria-label="Title"
            maxLength={100}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            className={INPUT}
          />
        ) : (
          <p className="font-medium">{item.title}</p>
        )}
        <p className="whitespace-pre-line break-words text-xs text-vantyx-textSecondary">{item.description}</p>
        <p className={`text-xs ${item.status === 'failed' ? 'text-rose-400' : 'text-vantyx-accent'}`}>
          {STATUS[item.status]}
          {item.status === 'published' && item.is_mock && ' (practice run, nothing was really posted)'}
          {item.error_message && `: ${item.error_message}`}
        </p>
        <div className="flex flex-wrap gap-2">
          {(item.status === 'awaiting_approval' || item.status === 'failed') && (
            <button
              disabled={busy}
              className={PRIMARY}
              onClick={() =>
                act(async () => {
                  await save();
                  await approveItem(item.id);
                })
              }
            >
              {item.status === 'failed' ? 'Try again' : 'Approve'}
            </button>
          )}
          {editable && title.trim() !== '' && title !== item.title && (
            <button disabled={busy} className={BUTTON} onClick={() => act(save)}>Save title</button>
          )}
          {editable && (
            <button disabled={busy} className={BUTTON} onClick={() => act(() => rejectItem(item.id))}>
              Remove
            </button>
          )}
          {item.publish_url && !item.is_mock && (
            <a href={item.publish_url} target="_blank" rel="noreferrer" className={BUTTON}>Open post</a>
          )}
        </div>
      </div>
    </li>
  );
};

export const ChannelsView: React.FC = () => {
  const [channels, setChannels] = useState<Channel[]>([]);
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [filter, setFilter] = useState<number | null>(null);
  const [editing, setEditing] = useState<number | 'new' | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    const [c, q] = await Promise.all([listChannels(), listQueue()]);
    setChannels(c);
    setQueue(q);
  }, []);

  useEffect(() => {
    // Google and Meta send the browser back here with the outcome in the address
    const params = new URLSearchParams(window.location.search);
    const error = params.get('error');
    const connected = params.get('connected');
    if (error) setMessage({ error: true, text: error });
    if (connected) setMessage({ error: false, text: `${connected} is connected.` });
    if (error || connected) window.history.replaceState({}, '', window.location.pathname);

    load()
      .catch((err) => setMessage({ error: true, text: err.message }))
      .finally(() => setLoading(false));
  }, [load]);

  const act = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setMessage(null);
    try {
      await work();
      await load();
    } catch (err: any) {
      setMessage({ error: true, text: err.message });
    } finally {
      setBusy(false);
    }
  };

  const shown = queue.filter((item) => filter === null || item.channel_id === filter);
  const waiting = shown.filter((i) => i.status === 'awaiting_approval' || i.status === 'failed');
  const upcoming = shown.filter((i) => i.status === 'scheduled' || i.status === 'publishing').reverse();
  const posted = shown.filter((i) => i.status === 'published');

  return (
    <div className="mx-auto max-w-5xl space-y-8 text-vantyx-textPrimary">
      {message && (
        <p role="status" className={`${CARD} text-sm ${message.error ? 'text-rose-400' : 'text-emerald-400'}`}>
          {message.text}
        </p>
      )}

      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold">Your channels</h2>
          <button className={PRIMARY} onClick={() => setEditing('new')}>Add channel</button>
        </div>
        {editing === 'new' && (
          <ChannelForm
            onCancel={() => setEditing(null)}
            onSave={(settings, platform) =>
              act(async () => {
                await createChannel({ ...settings, platform });
                setEditing(null);
              })
            }
          />
        )}
        {!loading && channels.length === 0 && editing !== 'new' && (
          <p className="text-sm text-vantyx-textSecondary">
            No channels yet. Add each YouTube or Instagram channel you want VANTYX to post to.
          </p>
        )}
        <ul className="grid gap-3 md:grid-cols-2">
          {channels.map((c) =>
            editing === c.id ? (
              <li key={c.id} className="md:col-span-2">
                <ChannelForm
                  channel={c}
                  onCancel={() => setEditing(null)}
                  onSave={(settings) =>
                    act(async () => {
                      await updateChannel(c.id, settings);
                      setEditing(null);
                    })
                  }
                />
              </li>
            ) : (
              <li key={c.id} className={`${CARD} space-y-2 text-sm`}>
                <div className="flex items-baseline justify-between gap-2">
                  <h3 className="truncate font-medium">{c.name}</h3>
                  <span className="text-xs text-vantyx-textSecondary">{PLATFORM[c.platform]}</span>
                </div>
                <p className={`text-xs ${c.is_connected ? 'text-emerald-400' : 'text-vantyx-accent'}`}>
                  {c.is_connected ? `Connected as ${c.handle}` : 'Not connected'}
                  {!c.is_active && ' · Paused'}
                </p>
                <p className="text-xs text-vantyx-textSecondary">
                  {c.slots.join(', ')} · {c.auto_approve ? 'Posts by itself' : 'Asks you first'}
                </p>
                {c.is_mock && (
                  <p className="text-xs text-vantyx-textSecondary">Practice mode: nothing is really posted.</p>
                )}
                <div className="flex flex-wrap gap-2">
                  {c.is_connected ? (
                    <button
                      disabled={busy}
                      className={BUTTON}
                      onClick={() =>
                        window.confirm(`Disconnect ${c.name}? You will need to sign in again to post.`) &&
                        act(() => disconnectChannel(c.id))
                      }
                    >
                      Disconnect
                    </button>
                  ) : (
                    <button
                      disabled={busy}
                      className={PRIMARY}
                      onClick={() =>
                        act(async () => {
                          window.location.href = (await connectChannel(c.id)).auth_url;
                        })
                      }
                    >
                      Connect
                    </button>
                  )}
                  <button disabled={busy} className={BUTTON} onClick={() => setEditing(c.id)}>Edit</button>
                  <button
                    disabled={busy}
                    className={BUTTON}
                    onClick={() => act(() => updateChannel(c.id, { is_active: !c.is_active }))}
                  >
                    {c.is_active ? 'Pause' : 'Resume'}
                  </button>
                  <button
                    disabled={busy}
                    className={BUTTON}
                    onClick={() =>
                      window.confirm(`Delete ${c.name} and its waiting videos from VANTYX? Posts already online stay.`) &&
                      act(() => deleteChannel(c.id))
                    }
                  >
                    Delete
                  </button>
                </div>
              </li>
            )
          )}
        </ul>
      </section>

      {channels.length > 0 && (
        <section className="space-y-6">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold">Videos</h2>
            <select
              aria-label="Show videos for"
              value={filter ?? ''}
              onChange={(e) => setFilter(e.target.value ? Number(e.target.value) : null)}
              className="rounded border border-vantyx-border bg-vantyx-surface px-3 py-1.5 text-xs"
            >
              <option value="">All channels</option>
              {channels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          {[
            { heading: 'Needs you', items: waiting, empty: 'Nothing is waiting for you.' },
            { heading: 'Coming up', items: upcoming, empty: 'Nothing is scheduled.' },
            { heading: 'Posted', items: posted, empty: 'Nothing has been posted yet.' },
          ].map(({ heading, items, empty }) => (
            <div key={heading} className="space-y-2">
              <h3 className="text-sm text-vantyx-textSecondary">{heading} ({items.length})</h3>
              {items.length === 0 && <p className="text-xs text-vantyx-textSecondary">{empty}</p>}
              <ul className="space-y-3">
                {items.map((item) => <QueueCard key={item.id} item={item} act={act} busy={busy} />)}
              </ul>
            </div>
          ))}
        </section>
      )}
    </div>
  );
};
