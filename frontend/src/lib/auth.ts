const SESSION_KEY = 'vantyx.session';
const MEDIA_KEY = 'vantyx.media';

export const SIGNED_OUT_EVENT = 'vantyx:signed-out';

export function authHeaders(): Record<string, string> {
  const token = localStorage.getItem(SESSION_KEY);
  return token ? { Authorization: `Bearer ${token}` } : {};
}

// <img> and <video> cannot send headers, so media links carry a separate view-only token
export function withMediaToken(url: string): string {
  const token = localStorage.getItem(MEDIA_KEY);
  return token ? `${url}?token=${encodeURIComponent(token)}` : url;
}

export function saveSession(token: string, mediaToken: string): void {
  localStorage.setItem(SESSION_KEY, token);
  localStorage.setItem(MEDIA_KEY, mediaToken);
}

export function signOut(): void {
  localStorage.removeItem(SESSION_KEY);
  localStorage.removeItem(MEDIA_KEY);
  window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
}
