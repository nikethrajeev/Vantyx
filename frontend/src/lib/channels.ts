import { request } from '@/lib/api';

export type Platform = 'youtube' | 'instagram';
export type Visibility = 'public' | 'unlisted' | 'private';

export interface ChannelSettings {
  name: string;
  hashtags: string | null;
  slots: string[];
  auto_approve: boolean;
  visibility: Visibility;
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
  status: 'awaiting_approval' | 'scheduled' | 'publishing' | 'published' | 'failed';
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

export const listQueue = () => request<QueueItem[]>(`${BASE}/queue`);
export const queueVideo = (renderJobId: number, channelIds: number[]) =>
  send<QueueItem[]>('/queue', 'POST', { render_job_id: renderJobId, channel_ids: channelIds });
export const approveItem = (id: number) => send<QueueItem>(`/queue/${id}/approve`, 'POST');
export const rejectItem = (id: number) => send<QueueItem>(`/queue/${id}/reject`, 'POST');
export const renameItem = (id: number, title: string) => send<QueueItem>(`/queue/${id}`, 'PATCH', { title });
