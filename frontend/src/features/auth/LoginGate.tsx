import React, { useCallback, useEffect, useState } from 'react';
import { BrandMark } from '@/components/ui/BrandMark';
import { request } from '@/lib/api';
import { SIGNED_OUT_EVENT, saveSession } from '@/lib/auth';

interface AuthStatus {
  auth_required: boolean;
  authenticated: boolean;
  problem: string | null;
}

export const LoginGate: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const check = useCallback(async () => {
    setError(null);
    try {
      setStatus(await request<AuthStatus>('/api/v1/auth/status'));
    } catch {
      setError('Cannot reach the VANTYX server. A free server can take a minute to wake up.');
    }
  }, []);

  useEffect(() => {
    check();
    const signedOut = () => setStatus({ auth_required: true, authenticated: false, problem: null });
    window.addEventListener(SIGNED_OUT_EVENT, signedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, signedOut);
  }, [check]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await request<{ token: string; media_token: string }>('/api/v1/auth/login', {
        method: 'POST',
        body: JSON.stringify({ password }),
      });
      saveSession(res.token, res.media_token);
      setPassword('');
      await check();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (status?.authenticated) return <>{children}</>;

  return (
    <div className="flex min-h-screen items-center justify-center bg-vantyx-bg p-6 text-vantyx-textPrimary">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded border border-vantyx-border bg-vantyx-surface p-6">
        <BrandMark collapsed={false} />
        {status?.problem ? (
          <p className="text-sm text-vantyx-accent">{status.problem}</p>
        ) : status ? (
          <>
            <label className="block text-sm">
              Password
              <input
                type="password"
                autoComplete="current-password"
                autoFocus
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="mt-1 w-full rounded border border-vantyx-border bg-vantyx-bg px-3 py-2"
              />
            </label>
            <button
              type="submit"
              disabled={busy || !password}
              className="w-full rounded bg-vantyx-accent px-3 py-2 text-sm font-medium text-vantyx-bg disabled:opacity-50"
            >
              {busy ? 'Signing in…' : 'Sign in'}
            </button>
          </>
        ) : (
          !error && <p className="text-sm text-vantyx-textSecondary">Connecting…</p>
        )}
        {error && <p role="alert" className="text-sm text-rose-400">{error}</p>}
        {error && !status && (
          <button type="button" onClick={check} className="text-sm text-vantyx-accent underline">
            Try again
          </button>
        )}
      </form>
    </div>
  );
};
