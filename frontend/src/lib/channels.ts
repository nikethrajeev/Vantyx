import { request } from '@/lib/api';

export type Platform = 'youtube' | 'instagram';
export type ContentMode = 'manual' | 'clips' | 'stories';
export type StoryType = 'news' | 'drama' | 'horror' | 'facts';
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

export const listPopular = (id: number) => request<PopularShort[]>(`${BASE}/${id}/popular`);

export const listQueue = () => request<QueueItem[]>(`${BASE}/queue`);
export const queueVideo = (renderJobId: number, channelIds: number[]) =>
  send<QueueItem[]>('/queue', 'POST', { render_job_id: renderJobId, channel_ids: channelIds });
export const approveItem = (id: number) => send<QueueItem>(`/queue/${id}/approve`, 'POST');
export const rejectItem = (id: number) => send<QueueItem>(`/queue/${id}/reject`, 'POST');
export const renameItem = (id: number, title: string) => send<QueueItem>(`/queue/${id}`, 'PATCH', { title });
