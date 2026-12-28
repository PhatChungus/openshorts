import React, { useCallback, useEffect, useState } from 'react';
import { Power } from 'lucide-react';
import { apiFetch } from '../lib/api';

const clock = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;

// On Colab: the countdown before the machine is deleted, with a way out, or why
// it is being kept on.
export default function ColabShutdown() {
  const [info, setInfo] = useState(null);
  const [left, setLeft] = useState(null);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    try {
      const res = await apiFetch('/api/colab');
      if (!res.ok) return;
      const data = await res.json();
      setInfo(data);
      setLeft(data.seconds_left);
    } catch (_) { /* the machine may be gone already: keep the last word */ }
  }, []);

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 5000);
    return () => clearInterval(t);
  }, [refresh]);
  const counting = left !== null;
  useEffect(() => {
    if (!counting) return undefined;
    const t = setInterval(() => setLeft((s) => (s > 0 ? s - 1 : s)), 1000);
    return () => clearInterval(t);
  }, [counting]);

  const keep = async () => {
    setError('');
    try {
      const res = await apiFetch('/api/colab/keep', { method: 'POST' });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail);
      await refresh();
    } catch (e) {
      setError(e.message || 'Could not stop it.');
    }
  };

  const state = info?.state;
  let text = '';
  if (state === 'off') text = 'Colab is shutting down. You can close this tab.';
  else if (counting) {
    text = state === 'ready_failed'
      ? `This video made no clips. Colab shuts down in ${clock(left)}.`
      : `All clips are on YouTube or scheduled. Colab shuts down in ${clock(left)}.`;
  } else if (state === 'blocked') {
    text = `Colab stays on: ${info.clips_left} clip${info.clips_left === 1 ? ' is' : 's are'} not on YouTube and would be lost. Upload or download ${info.clips_left === 1 ? 'it' : 'them'} first.`;
  } else if (state && !info.available) {
    text = 'Colab will not shut down by itself: cell 3 of the notebook is not running. Run it again.';
  }
  if (!text) return null;

  return (
    <div role="status" className="fixed bottom-4 left-1/2 -translate-x-1/2 z-50 w-[calc(100%-2rem)] max-w-xl card p-3.5 flex flex-wrap items-center gap-3 text-sm shadow-lg">
      <Power size={16} className="text-brass shrink-0" />
      <span className="text-ink flex-1 min-w-[12rem]">{text}</span>
      {state && state !== 'off' && (
        <button onClick={keep} className="btn-quiet text-xs py-1.5 px-3 lowercase">
          {counting ? 'keep it running' : 'ok, keep it on'}
        </button>
      )}
      {error && <span role="alert" className="w-full text-xs text-warn">{error}</span>}
    </div>
  );
}
