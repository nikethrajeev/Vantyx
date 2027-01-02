import { request } from '@/lib/api';

export type Platform = 'youtube' | 'instagram';
export type ContentMode = 'manual' | 'clips' | 'stories';
export type StoryType = 'news' | 'drama' | 'horror' | 'facts' | 'topic' | 'animated' | 'crazy';
export type Visibility = 'public' | 'unlisted' | 'private';

export interface ChannelSettings {
  name: string;
  hashtags: string | null;
  slots: string[];
  auto_approve: boolean;
  visibility: Visibility;
  content_mode: ContentMode;
  topic: string | null;
  story_types: StoryType[] | null;
  voice: string | null;
  copy_from?: number | null;
}

export interface AutopilotStatus {
  setup: { name: string; ready: boolean; help: string }[];
  voices: Record<string, string>;
  can_start: boolean;
  last_run_at: string | null;
  last_run_status: 'running' | 'ok' | 'problems' | null;
  videos_made: number;
  problems: string[];
}

export interface Channel extends ChannelSettings {
  id: number;
  platform: Platform;
  is_active: boolean;
  is_connected: boolean;
  handle: string | null;
  is_mock: boolean;
}

export interface QueueItem {
  id: number;
  channel_id: number;
  channel_name: string;
  platform: Platform;
  render_job_id: number;
  title: string;
  description: string | null;
  scheduled_time: string;
  status: 'awaiting_approval' | 'scheduled' | 'publishing' | 'uploaded' | 'published' | 'failed';
  publish_url: string | null;
  error_message: string | null;
  is_mock: boolean;
}

const BASE = '/api/v1/channels';
const send = <T>(path: string, method: string, body?: unknown) =>
  request<T>(`${BASE}${path}`, { method, body: body === undefined ? undefined : JSON.stringify(body) });

export const listChannels = () => request<Channel[]>(BASE);
export const createChannel = (data: ChannelSettings & { platform: Platform }) => send<Channel>('', 'POST', data);
export const updateChannel = (id: number, data: Partial<ChannelSettings & { is_active: boolean }>) =>
  send<Channel>(`/${id}`, 'PATCH', data);
export const deleteChannel = (id: number) => send<void>(`/${id}`, 'DELETE');
export const connectChannel = (id: number) => send<{ auth_url: string }>(`/${id}/connect`, 'POST');
export const disconnectChannel = (id: number) => send<Channel>(`/${id}/disconnect`, 'POST');

export const getAutopilot = () => request<AutopilotStatus>(`${BASE}/autopilot`);
export const startAutopilot = () => send<{ message: string }>('/autopilot/start', 'POST');

export interface PopularShort {
  title: string;
  views: number;
  url: string;
  channel: string;
}

export interface ChannelNumbers {
  subscribers: number;
  views: number;
  videos: { title: string; url: string; published_at: string; views: number; likes: number; comments: number }[];
}

export const getNumbers = (id: number) => request<ChannelNumbers>(`${BASE}/${id}/numbers`);
export const listPopular = (id: number) => request<PopularShort[]>(`${BASE}/${id}/popular`);

export const listQueue = () => request<QueueItem[]>(`${BASE}/queue`);
export const queueVideo = (renderJobId: number, channelIds: number[]) =>
  send<QueueItem[]>('/queue', 'POST', { render_job_id: renderJobId, channel_ids: channelIds });
export const approveItem = (id: number) => send<QueueItem>(`/queue/${id}/approve`, 'POST');
export const rejectItem = (id: number) => send<QueueItem>(`/queue/${id}/reject`, 'POST');
export const renameItem = (id: number, title: string) => send<QueueItem>(`/queue/${id}`, 'PATCH', { title });
export const describeItem = (id: number, description: string) =>
  send<QueueItem>(`/queue/${id}`, 'PATCH', { description });
export const moveItem = (id: number, scheduledTime: string) =>
  send<QueueItem>(`/queue/${id}`, 'PATCH', { scheduled_time: scheduledTime });

export interface Recording {
  id: number;
  channel_id: number;
  name: string;
  status: 'uploading' | 'waiting' | 'working' | 'done' | 'failed' | 'library';
  credit?: string;
  clips: number;
  problem: string | null;
  part_bytes: number;
}

export const listRecordings = () => request<Recording[]>(`${BASE}/recordings`);

export const deleteRecording = (id: number) => send<void>(`/recordings/${id}`, 'DELETE');

/** Send a video in small parts, repeating a part when the connection drops. */
export async function uploadRecording(
  channelId: number, file: File, note: string, onProgress: (percent: number) => void,
  extra: { label?: string; compare_to?: number; hold?: boolean; library?: boolean; credit?: string } = {}
): Promise<Recording> {
  const recording = await send<Recording>(`/${channelId}/recordings`, 'POST', {
    filename: file.name.slice(-255), size: file.size, note, label: extra.label ?? '', compare_to: extra.compare_to ?? null,
    library: extra.library ?? false, credit: extra.credit ?? '',
  });
  const parts = Math.ceil(file.size / recording.part_bytes);
  for (let n = 0; n < parts; n++) {
    for (let attempt = 1; ; attempt++) {
      try {
        await request<void>(`${BASE}/recordings/${recording.id}/parts/${n}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: file.slice(n * recording.part_bytes, (n + 1) * recording.part_bytes),
        });
        break;
      } catch (err) {
        if (attempt === 4) throw err;
        await new Promise((resolve) => setTimeout(resolve, 2000 * attempt));
      }
    }
    onProgress(Math.round(((n + 1) / parts) * 100));
  }
  return extra.hold ? recording : send<Recording>(`/recordings/${recording.id}/finish`, 'POST');
}

/** Upload two videos that will play above each other. */
export async function uploadComparison(
  channelId: number, files: [File, File], labels: [string, string], note: string, onProgress: (percent: number) => void
): Promise<Recording> {
  const top = await uploadRecording(channelId, files[0], note, (p) => onProgress(Math.round(p / 2)), {
    label: labels[0], hold: true,
  });
  return uploadRecording(channelId, files[1], note, (p) => onProgress(50 + Math.round(p / 2)), {
    label: labels[1], compare_to: top.id,
  });
}
