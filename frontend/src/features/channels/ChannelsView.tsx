import React, { useCallback, useEffect, useState } from 'react';
import { getRenderStreamUrl, getRenderThumbnailUrl } from '@/lib/api';
import { AutopilotPanel } from './AutopilotPanel';
import { PopularShorts } from './PopularShorts';
import { Recordings } from './Recordings';
import {
  AutopilotStatus,
  Channel,
  ChannelSettings,
  ContentMode,
  Platform,
  QueueItem,
  StoryType,
  Visibility,
  approveItem,
  connectChannel,
  createChannel,
  deleteChannel,
  describeItem,
  disconnectChannel,
  getAutopilot,
  listChannels,
  listQueue,
  moveItem,
  rejectItem,
  renameItem,
  updateChannel,
} from '@/lib/channels';

const PLATFORM: Record<Platform, string> = { youtube: 'YouTube', instagram: 'Instagram' };
const STATUS: Record<QueueItem['status'], string> = {
  awaiting_approval: 'Needs your OK',
  scheduled: 'Scheduled',
  publishing: 'Posting now',
  uploaded: 'On YouTube already. It goes public at this time',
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
  slots: ['10:00', '19:00'],
  auto_approve: true,
  visibility: 'public',
  content_mode: 'stories',
  topic: '',
  story_types: ['topic'],
  voice: 'am_michael',
};

const CONTENT: Record<ContentMode, string> = {
  manual: 'Only videos I add',
  clips: 'Automatic clips from free-to-reuse videos',
  stories: 'Automatic original videos',
};
const STORIES: Record<StoryType, string> = {
  animated: 'Animated stories with a twist',
  crazy: 'Crazy true stories with paper people',
  news: 'Viral news and trends',
  drama: 'Drama',
  horror: 'Horror and mystery',
  facts: 'Amazing facts',
  topic: 'True stories about the topic',
};

/** The date and time in India, the way a date-and-time field needs it. */
function indiaTime(iso: string): string {
  const utc = /(Z|[+-]\d\d:\d\d)$/.test(iso) ? iso : `${iso}Z`;
  return new Date(new Date(utc).getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 16);
}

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
  others: Channel[];
  voices: Record<string, string>;
  onSave: (settings: ChannelSettings, platform: Platform) => Promise<void>;
  onCancel: () => void;
}> = ({ channel, others, voices, onSave, onCancel }) => {
  const [platform, setPlatform] = useState<Platform>(channel?.platform ?? 'youtube');
  const [form, setForm] = useState<ChannelSettings>(channel ?? EMPTY);
  const [slots, setSlots] = useState(form.slots.join(', '));
  const set = (patch: Partial<ChannelSettings>) => setForm({ ...form, ...patch });
  const needsTopic =
    form.content_mode === 'clips' || (form.content_mode === 'stories' && (form.story_types ?? []).includes('topic'));

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const { name, hashtags, auto_approve, visibility, content_mode, topic, story_types, voice, copy_from } = form;
    onSave(
      {
        name: name.trim(),
        hashtags,
        auto_approve,
        visibility,
        content_mode,
        topic: topic?.trim() || null,
        story_types: story_types ?? [],
        voice,
        copy_from: content_mode === 'manual' ? (copy_from ?? null) : null,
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
      <label>
        What to post
        <select
          value={form.content_mode}
          onChange={(e) => {
            const content_mode = e.target.value as ContentMode;
            set({ content_mode, auto_approve: content_mode !== 'manual' });
          }}
          className={INPUT}
        >
          {Object.entries(CONTENT).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      {form.content_mode === 'manual' && others.length > 0 && (
        <label>
          Also post every video from
          <select
            value={form.copy_from ?? ''}
            onChange={(e) => set({ copy_from: e.target.value ? Number(e.target.value) : null, auto_approve: !!e.target.value })}
            className={INPUT}
          >
            <option value="">No other channel</option>
            {others.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
      )}
      {form.content_mode !== 'manual' && (
        <label>
          {needsTopic ? 'Topics, separated by commas' : 'Topic (optional)'}
          <input
            required={needsTopic}
            maxLength={300}
            placeholder={needsTopic ? 'space, Grand Theft Auto, volcanoes' : 'leave empty for anything'}
            value={form.topic ?? ''}
            onChange={(e) => set({ topic: e.target.value })}
            className={INPUT}
          />
        </label>
      )}
      {form.content_mode === 'stories' && (
        <>
          <fieldset>
            <legend>Story types</legend>
            <div className="mt-1 flex flex-wrap gap-3">
              {(Object.keys(STORIES) as StoryType[]).map((type) => {
                const chosen = form.story_types ?? [];
                return (
                  <label key={type} className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={chosen.includes(type)}
                      onChange={() =>
                        set({ story_types: chosen.includes(type) ? chosen.filter((t) => t !== type) : [...chosen, type] })
                      }
                    />
                    {STORIES[type]}
                  </label>
                );
              })}
            </div>
          </fieldset>
          <label>
            Voice
            <select value={form.voice ?? ''} onChange={(e) => set({ voice: e.target.value })} className={INPUT}>
              {Object.entries(voices).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
          </label>
        </>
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
  const [when, setWhen] = useState(indiaTime(item.scheduled_time));
  const [text, setText] = useState(item.description ?? '');
  const described = text !== (item.description ?? '');
  const moved = when !== '' && when !== indiaTime(item.scheduled_time);
  const [playing, setPlaying] = useState(false);
  const editable = ['awaiting_approval', 'scheduled', 'failed'].includes(item.status);
  const online = ['uploaded', 'published'].includes(item.status) && item.platform === 'youtube' && !item.is_mock;

  const save = async () => {
    if (title.trim() && title !== item.title) await renameItem(item.id, title.trim());
    if (described) await describeItem(item.id, text);
    if (moved) await moveItem(item.id, `${when}:00+05:30`);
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
        {editable && item.status !== 'failed' && (
          <label className="block text-xs text-vantyx-textSecondary">
            Post at (India time)
            <input
              type="datetime-local"
              value={when}
              onChange={(e) => setWhen(e.target.value)}
              className="ml-2 rounded border border-vantyx-border bg-vantyx-surface px-2 py-1"
            />
          </label>
        )}
        {editable || online ? (
          <textarea
            aria-label="Description"
            rows={4}
            maxLength={2000}
            value={text}
            onChange={(e) => setText(e.target.value)}
            className={`${INPUT} text-xs`}
          />
        ) : (
          <p className="whitespace-pre-line break-words text-xs text-vantyx-textSecondary">{item.description}</p>
        )}
        <p className={`text-xs ${item.status === 'failed' ? 'text-rose-400' : 'text-vantyx-accent'}`}>
          {STATUS[item.status]}
          {(item.status === 'published' || item.status === 'uploaded') && item.is_mock && ' (practice run, nothing was really posted)'}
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
          {((editable && ((title.trim() !== '' && title !== item.title) || moved)) || described) && (
            <button disabled={busy} className={BUTTON} onClick={() => act(save)}>Save changes</button>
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
  const [autopilot, setAutopilot] = useState<AutopilotStatus | null>(null);
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [filter, setFilter] = useState<number | null>(null);
  const [popular, setPopular] = useState<number | null>(null);
  const [recording, setRecording] = useState<number | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [editing, setEditing] = useState<number | 'new' | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    const [c, q, a] = await Promise.all([listChannels(), listQueue(), getAutopilot()]);
    setChannels(c);
    setQueue(q);
    setAutopilot(a);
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

  const act = async (work: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    setMessage(null);
    try {
      await work();
      await load();
      if (done) setMessage({ error: false, text: done });
    } catch (err: any) {
      setMessage({ error: true, text: err.message });
    } finally {
      setBusy(false);
    }
  };

  const shown = queue.filter((item) => filter === null || item.channel_id === filter);
  const waiting = shown.filter((i) => i.status === 'awaiting_approval' || i.status === 'failed');
  const upcoming = shown.filter((i) => ['scheduled', 'publishing', 'uploaded'].includes(i.status)).reverse();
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
            others={channels}
            voices={autopilot?.voices ?? {}}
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
                  others={channels.filter((o) => o.id !== c.id)}
                  voices={autopilot?.voices ?? {}}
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
                <p className="text-xs text-vantyx-textSecondary">
                  {c.content_mode === 'manual' && c.copy_from
                    ? `Posts every video from ${channels.find((o) => o.id === c.copy_from)?.name ?? 'another channel'}`
                    : CONTENT[c.content_mode]}
                </p>
                {c.is_mock && (
                  <p className="text-xs text-vantyx-textSecondary">Practice mode: nothing is really posted.</p>
                )}
                <div className="flex flex-wrap gap-2">
                  {c.is_connected && (
                    <button
                      disabled={busy}
                      className={BUTTON}
                      onClick={() =>
                        act(async () => {
                          window.location.href = (await connectChannel(c.id)).auth_url;
                        })
                      }
                    >
                      Reconnect
                    </button>
                  )}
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
                  <button className={BUTTON} onClick={() => setRecording(recording === c.id ? null : c.id)}>
                    {recording === c.id ? 'Hide clip maker' : 'Make clips from my video'}
                  </button>
                  <button className={BUTTON} onClick={() => setPopular(popular === c.id ? null : c.id)}>
                    {popular === c.id ? 'Hide popular' : 'What’s popular'}
                  </button>
                  <button disabled={busy} className={BUTTON} onClick={() => setDeleting(c.id)}>Delete</button>
                </div>
                {recording === c.id && <Recordings channelId={c.id} onDone={() => load().catch(() => undefined)} />}
                {popular === c.id && <PopularShorts channelId={c.id} />}
                {deleting === c.id && (
                  <div role="alert" className="space-y-2 rounded border border-rose-500/50 p-3 text-xs">
                    <p>Delete {c.name}, its login and its waiting videos from VANTYX? Posts already online stay.</p>
                    <div className="flex gap-2">
                      <button className={PRIMARY} onClick={() => setDeleting(null)}>Keep it</button>
                      <button
                        disabled={busy}
                        className="rounded border border-rose-500/50 px-3 py-1.5 text-xs text-rose-400"
                        onClick={() => act(() => deleteChannel(c.id)).then(() => setDeleting(null))}
                      >
                        Delete {c.name}
                      </button>
                    </div>
                  </div>
                )}
              </li>
            )
          )}
        </ul>
      </section>

      {autopilot && channels.some((c) => c.content_mode !== 'manual') && (
        <AutopilotPanel status={autopilot} busy={busy} onStart={act} formatTime={formatTime} />
      )}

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
