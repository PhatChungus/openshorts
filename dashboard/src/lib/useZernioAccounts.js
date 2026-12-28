import { useCallback, useEffect, useState } from 'react';
import { apiFetch } from './api';

// The YouTube channels of the user's Zernio account (null until read), shared
// by Settings, the clip generator and the results page.
export default function useZernioAccounts(zernioKey, ready) {
  const [accounts, setAccounts] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((n) => n + 1), []);

  useEffect(() => {
    setAccounts(null);
    setError('');
    if (!ready) { setLoading(false); return undefined; }
    let current = true;      // an answer for a key since replaced is dropped
    setLoading(true);
    (async () => {
      try {
        const res = await apiFetch('/api/zernio/accounts', {
          headers: zernioKey ? { 'X-Zernio-Key': zernioKey } : {},
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || 'Could not read your Zernio accounts.');
        if (current) setAccounts(data.accounts || []);
      } catch (e) {
        if (current) setError(e.message);
      } finally {
        if (current) setLoading(false);
      }
    })();
    return () => { current = false; };
  }, [zernioKey, ready, round]);

  return { accounts, error, loading, reload };
}
