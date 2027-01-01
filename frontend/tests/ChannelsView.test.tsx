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

  it('uploads a recording in parts and repeats a failed one', async () => {
    const calls: string[] = [];
    let failed = false;
    const recording = { id: 9, channel_id: 1, name: 'gta', status: 'waiting', clips: 0, problem: null, part_bytes: 4 };
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) calls.push(`${init.method} ${url}${init.body instanceof Blob ? ` ${init.body.size}` : ''}`);
      if (init?.method === 'PUT') {
        if (!failed) {
          failed = true;
          return json({ detail: 'x' }, 502);
        }
        return json({}, 204);
      }
      if (url.endsWith('/recordings')) return init?.method ? json(recording) : json([recording]);
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json([channel]) : url.endsWith('/queue') ? json([]) : json(recording);
    }) as any;
    render(<ChannelsView />);
    fireEvent.click(await screen.findByText('Make clips from my video'));
    fireEvent.change(screen.getByLabelText('Your video'), { target: { files: [new File(['123456'], 'gta.mp4')] } });
    fireEvent.click(await screen.findByText('Upload and make clips'));
    expect(await screen.findByText(/^Uploaded\./, {}, { timeout: 5000 })).toBeInTheDocument();
    const part = 'PUT /api/v1/channels/recordings/9/parts';
    expect(calls).toEqual([
      'POST /api/v1/channels/1/recordings', `${part}/0 4`, `${part}/0 4`, `${part}/1 2`,
      'POST /api/v1/channels/recordings/9/finish',
    ]);
  }, 10000);

  it('uploads two videos for a split screen', async () => {
    const sent: any[] = [];
    let id = 10;
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method === 'PUT') return json({}, 204);
      if (init?.method) sent.push([url, init.body ? JSON.parse(init.body) : null]);
      const recording = { id: init?.method ? id++ : 1, channel_id: 1, name: 'x', status: 'waiting', clips: 0, problem: null, part_bytes: 100 };
      if (url.endsWith('/recordings')) return init?.method ? json(recording) : json([]);
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json([channel]) : url.endsWith('/queue') ? json([]) : json(recording);
    }) as any;
    render(<ChannelsView />);
    fireEvent.click(await screen.findByText('Make clips from my video'));
    fireEvent.click(screen.getByLabelText('Compare two videos on a split screen'));
    fireEvent.change(screen.getByLabelText('Your video'), { target: { files: [new File(['a'], 'five.mp4')] } });
    fireEvent.change(screen.getByLabelText('Second video, shown below'), { target: { files: [new File(['b'], 'six.mp4')] } });
    fireEvent.click(await screen.findByText('Upload and compare'));
    expect(await screen.findByText(/^Uploaded\./)).toBeInTheDocument();
    expect(sent.map(([url]) => url.split('/channels')[1])).toEqual(['/1/recordings', '/1/recordings', '/recordings/11/finish']);
    expect(sent[0][1]).toMatchObject({ filename: 'five.mp4', label: 'GTA 5', compare_to: null });
    expect(sent[1][1]).toMatchObject({ filename: 'six.mp4', label: 'GTA 6', compare_to: 10 });
  });

  it('keeps gameplay with its credit for all new videos', async () => {
    const sent: any[] = [];
    const kept = { id: 5, channel_id: 1, name: 'Mega ramp', status: 'library', clips: 0, problem: null, part_bytes: 100 };
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) sent.push([init.method, url.split('/channels')[1], init.method === 'POST' && init.body ? JSON.parse(init.body) : null]);
      if (init?.method === 'PUT' || init?.method === 'DELETE') return json({}, 204);
      if (url.endsWith('/recordings')) return init?.method ? json(kept) : json([kept]);
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json([channel]) : url.endsWith('/queue') ? json([]) : json(kept);
    }) as any;
    render(<ChannelsView />);
    fireEvent.click(await screen.findByText('Make clips from my video'));
    fireEvent.click(screen.getByLabelText('Keep it as gameplay for all new videos'));
    fireEvent.change(screen.getByLabelText('Your video'), { target: { files: [new File(['a'], 'ramp.mp4')] } });
    fireEvent.change(screen.getByLabelText('Credit for the description'), { target: { value: 'By Dope' } });
    fireEvent.change(screen.getByLabelText('Which game is it?'), { target: { value: 'GTA 5' } });
    fireEvent.click(await screen.findByText('Add to the library'));
    expect(await screen.findByText(/use it as their background/)).toBeInTheDocument();
    expect(sent[0][2]).toMatchObject({ library: true, credit: 'By Dope', label: 'GTA 5' });
    window.confirm = () => true;
    const row = (await screen.findByText('Used in new videos')).closest('li')!;
    fireEvent.click(row.querySelector('button')!);
    await waitFor(() => expect(sent.at(-1).slice(0, 2)).toEqual(['DELETE', '/recordings/5']));
  });

  it('schedules a video for the time you pick, in India time', async () => {
    const calls: string[] = [];
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) calls.push(`${init.method} ${url} ${init.body ?? ''}`.trim());
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json([channel]) : url.endsWith('/queue') ? json([item]) : json(item);
    }) as any;
    render(<ChannelsView />);
    const time = await screen.findByLabelText('Post at (India time)');
    expect(time).toHaveValue('2027-01-01T09:00');
    fireEvent.change(time, { target: { value: '2027-01-02T18:30' } });
    fireEvent.click(screen.getByText('Approve'));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[0]).toBe('PATCH /api/v1/channels/queue/7 {"scheduled_time":"2027-01-02T18:30:00+05:30"}');
    expect(calls[1]).toBe('POST /api/v1/channels/queue/7/approve');
  });

  it('corrects the description of a video that is already on YouTube', async () => {
    const calls: string[] = [];
    const online = { ...item, platform: 'youtube', status: 'published', is_mock: false, description: 'old' };
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) calls.push(`${init.method} ${url} ${init.body ?? ''}`.trim());
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json([channel]) : url.endsWith('/queue') ? json([online]) : json(online);
    }) as any;
    render(<ChannelsView />);
    fireEvent.change(await screen.findByLabelText('Description'), { target: { value: 'new' } });
    fireEvent.click(screen.getByText('Save changes'));
    await waitFor(() => expect(calls).toEqual(['PATCH /api/v1/channels/queue/7 {"description":"new"}']));
    expect(screen.queryByLabelText('Title')).not.toBeInTheDocument();
  });

  it('makes a new channel automatic about its own topic', async () => {
    const calls: any[] = [];
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) calls.push(JSON.parse(init.body));
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json(init?.method ? channel : []) : json([]);
    }) as any;
    render(<ChannelsView />);
    fireEvent.click(await screen.findByText('Add channel'));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Space' } });
    const topic = screen.getByLabelText('Topics, separated by commas');
    expect(topic).toBeRequired();
    fireEvent.change(topic, { target: { value: 'black holes' } });
    fireEvent.submit(topic.closest('form')!);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({ content_mode: 'stories', story_types: ['topic'], topic: 'black holes', auto_approve: true });
  });

  it('lets Instagram repost everything from another channel', async () => {
    const calls: any[] = [];
    global.fetch = vi.fn((url: any, init?: any) => {
      if (init?.method) calls.push(JSON.parse(init.body));
      return url.endsWith('/autopilot') ? json(autopilot) : url.endsWith('/channels') ? json(init?.method ? channel : [channel, { ...channel, id: 2, name: 'Copy', content_mode: 'manual', copy_from: 1 }]) : json([]);
    }) as any;
    render(<ChannelsView />);
    expect(await screen.findByText('Posts every video from Clips IG')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Add channel'));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'New IG' } });
    fireEvent.change(screen.getByLabelText('Platform'), { target: { value: 'instagram' } });
    fireEvent.change(screen.getByLabelText('What to post'), { target: { value: 'manual' } });
    const source = screen.getByLabelText('Also post every video from');
    fireEvent.change(source, { target: { value: '1' } });
    fireEvent.submit(source.closest('form')!);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({ platform: 'instagram', content_mode: 'manual', copy_from: 1, auto_approve: true });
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
