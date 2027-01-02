import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AnalyticsView } from '../src/features/analytics/AnalyticsView';
import * as channels from '../src/lib/channels';

vi.mock('../src/lib/channels');

const channel = (id: number, name: string, extra = {}) =>
  ({ id, name, platform: 'youtube', is_active: true, is_connected: true, ...extra }) as channels.Channel;

describe('AnalyticsView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(channels.listChannels).mockResolvedValue([
      channel(1, 'Paused one', { is_active: false }), channel(2, 'StoryQuake'), channel(3, 'Not connected', { is_connected: false }),
    ]);
    vi.mocked(channels.getNumbers).mockResolvedValue({
      subscribers: 12,
      views: 1342,
      videos: [{ title: 'Lemon story', url: 'https://youtube.com/shorts/a', published_at: '2027-01-02T08:30:00Z', views: 340, likes: 5, comments: 1 }],
    });
  });

  it('shows the numbers of the active channel', async () => {
    render(<AnalyticsView />);
    await waitFor(() => expect(screen.getByText('1,342')).toBeInTheDocument());
    expect(channels.getNumbers).toHaveBeenCalledWith(2);
    expect(screen.getAllByText('Lemon story').length).toBeGreaterThan(0);
    expect(screen.queryByText('Not connected')).toBeNull();
  });

  it('asks YouTube again and explains a problem', async () => {
    render(<AnalyticsView />);
    await waitFor(() => expect(screen.getByText('Refresh')).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText('1,342')).toBeInTheDocument());
    vi.mocked(channels.getNumbers).mockRejectedValue(new Error('YouTube did not answer.'));
    fireEvent.click(screen.getByText('Refresh'));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('YouTube did not answer.'));
    expect(screen.queryByText('1,342')).toBeNull();
  });
});
