import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChannelsView } from '@/features/channels/ChannelsView';
import { LoginGate } from '@/features/auth/LoginGate';
import { getRenderStreamUrl } from '@/lib/api';

const channel = {
  id: 1, platform: 'instagram', name: 'Clips IG', hashtags: '', slots: ['09:00'], auto_approve: false,
  visibility: 'public', is_active: true, is_connected: false, handle: null, is_mock: true, content_mode: 'stories', topic: null, story_types: ['horror'],
  voice: 'am_michael',
};
const autopilot = {
  setup: [{ name: 'Google AI key', ready: false, help: 'x' }], voices: { am_michael: 'Michael' }, can_start: false,
  last_run_at: '2027-01-01T03:30:00', last_run_status: 'problems', videos_made: 2, problems: ['Clips IG: no footage'],
};
const item = {
  id: 7, channel_id: 1, channel_name: 'Clips IG', platform: 'instagram', render_job_id: 3, title: 'Vault Escape',
  description: '', scheduled_time: '2027-01-01T03:30:00', status: 'awaiting_approval', publish_url: null,
  error_message: null, is_mock: true,
};
const json = (body: unknown, status = 200) =>
  Promise.resolve({ ok: status < 400, status, json: () => Promise.resolve(body) } as Response);

beforeEach(() => localStorage.clear());

describe('ChannelsView', () => {
  it('saves an edited title before approving', async () => {
    const calls: string[] = [];
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) calls.push(`${init.method} ${url} ${init.body ?? ''}`.trim());
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json([channel]) : url.endsWith('/queue') ? json([item]) : json(item);
    }) as any;
    render(<ChannelsView />);
    const title = await screen.findByLabelText('Title');
    expect(screen.getByText(/Instagram · Fri, 1 Jan.*9:00/i)).toBeInTheDocument();
    expect(screen.getByText(/made 2 videos/)).toBeInTheDocument();
    expect(screen.getByText('Clips IG: no footage')).toBeInTheDocument();
    fireEvent.change(title, { target: { value: 'Better title' } });
    fireEvent.click(screen.getByText('Approve'));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[0]).toBe('PATCH /api/v1/channels/queue/7 {"title":"Better title"}');
    expect(calls[1]).toBe('POST /api/v1/channels/queue/7/approve');
  });

  it('never deletes a channel on the first press', async () => {
    const calls: string[] = [];
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) calls.push(`${init.method} ${url}`);
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json([channel]) : json([]);
    }) as any;
    render(<ChannelsView />);
    fireEvent.click(await screen.findByText('Delete'));
    expect(calls).toHaveLength(0);
    fireEvent.click(screen.getByText('Keep it'));
    expect(screen.queryByText('Delete Clips IG')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Delete'));
    fireEvent.click(screen.getByText('Delete Clips IG'));
    await waitFor(() => expect(calls).toEqual(['DELETE /api/v1/channels/1']));
  });
});

describe('LoginGate', () => {
  it('asks for the password, then opens the app and signs requests', async () => {
    let signedIn = false;
    global.fetch = vi.fn((url: any) => {
      if (url.endsWith('/auth/login')) {
        signedIn = true;
        return json({ token: 'session.1.x', media_token: 'media.1.y' });
      }
      return json({ auth_required: true, authenticated: signedIn, problem: null });
    }) as any;
    render(<LoginGate><p>private app</p></LoginGate>);
    const password = await screen.findByLabelText('Password');
    expect(screen.queryByText('private app')).not.toBeInTheDocument();
    fireEvent.change(password, { target: { value: 'pw' } });
    fireEvent.click(screen.getByText('Sign in'));
    expect(await screen.findByText('private app')).toBeInTheDocument();
    const last = (global.fetch as any).mock.calls.at(-1)[1];
    expect(last.headers.Authorization).toBe('Bearer session.1.x');
    expect(getRenderStreamUrl(3)).toContain('/jobs/3/stream?token=media.1.y');
  });
});
