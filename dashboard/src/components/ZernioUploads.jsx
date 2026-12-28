import React, { useCallback, useEffect, useState } from 'react';
import { ExternalLink, Loader2, Youtube } from 'lucide-react';
import { apiFetch } from '../lib/api';

const LABEL = {
  waiting: 'not uploaded',
  uploading: 'uploading…',
  publishing: 'YouTube is processing…',
  done: 'private on your channel',
  failed: 'failed',
  scheduled: 'scheduled',
};

// Above the finished clips: how their upload to YouTube (private) is going, a
// Studio link for each, and a button for the ones that are not there yet.
export default function ZernioUploads({ jobId, zernioKey, accounts, account }) {
  const [state, setState] = useState(null);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);
  const [picked, setPicked] = useState('');

  const refresh = useCallback(async () => {
    try {
      const res = await apiFetch(`/api/zernio/status/${jobId}`);
      if (res.ok) setState(await res.json());
    } catch (_) { /* the next poll tries again */ }
  }, [jobId]);

  useEffect(() => { setState(null); setError(''); setPicked(''); refresh(); }, [refresh]);
  const active = !!state?.active;
  useEffect(() => {
    if (!active) return undefined;
    const t = setInterval(refresh, 4000);
    return () => clearInterval(t);
  }, [active, refresh]);

  if (!state || !state.clips.length) return null;
  const done = state.clips.filter((c) => c.status === 'done').length;
  const total = state.clips.length;
  const later = state.clips.filter((c) => c.status === 'scheduled').length;
  const shown = state.clips.filter((c) => c.status !== 'waiting');

  // This video's own channel first: the picker may be on another one by now.
  const list = accounts || [];
  const target = [picked, state.account_id, account].find((id) => id && list.some((a) => a.id === id)) || '';
  const sentTo = list.find((a) => a.id === state.account_id)?.name;

  const start = async () => {
    setStarting(true);
    setError('');
    try {
      const res = await apiFetch(`/api/zernio/upload/${jobId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...(zernioKey ? { 'X-Zernio-Key': zernioKey } : {}) },
        body: JSON.stringify({ account_id: target || null }),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || 'The upload could not start.');
      await refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setStarting(false);
    }
  };

  return (
    <div className="px-3 py-2.5 rounded-input bg-paper3 border border-rule text-sm">
      <div className="flex flex-col sm:flex-row sm:items-center gap-2">
        <div className="flex items-center gap-2 flex-1 min-w-0">
          {active ? <Loader2 size={14} className="animate-spin text-brass shrink-0" /> : <Youtube size={14} className="text-brass shrink-0" />}
          <span className="text-ink">
            {active ? 'Uploading to YouTube as private' : 'YouTube (private)'}: {done} of {total}{later > 0 && `, ${later} scheduled`}
            {sentTo && shown.length > 0 && <span className="text-muted"> · {sentTo}</span>}
          </span>
        </div>
        {!active && done + later < total && (
          <div className="flex flex-wrap items-center gap-2">
            {list.length > 1 && (
              <select
                aria-label="YouTube channel"
                value={target}
                onChange={(e) => setPicked(e.target.value)}
                className="input-field !w-auto max-w-full text-xs py-1.5"
              >
                {!target && <option value="">Choose a channel…</option>}
                {list.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select>
            )}
            <button
              onClick={start}
              disabled={starting || (list.length > 1 && !target)}
              className="btn-quiet shrink-0 text-xs py-1.5 px-3 lowercase"
            >
              {shown.length ? 'upload the rest' : 'upload to youtube as private'}
            </button>
          </div>
        )}
      </div>
      {(error || state.error) && <p role="alert" className="mt-2 text-xs text-warn">{error || state.error}</p>}
      {shown.length > 0 && (
        <ul className="mt-2 space-y-1 text-xs">
          {shown.map((c) => (
            <li key={c.index} className="flex flex-wrap gap-x-2 min-w-0">
              <span className="text-ink2 truncate max-w-full">{c.title || `Clip ${c.index + 1}`}</span>
              {c.url ? (
                <a href={c.url} target="_blank" rel="noopener noreferrer" className="text-brass underline inline-flex items-center gap-1">
                  review in Studio <ExternalLink size={10} />
                </a>
              ) : (
                <span className={c.status === 'failed' ? 'text-warn' : 'text-muted'}>{c.status === 'scheduled' && c.scheduled_for
                  ? `daily limit reached: Zernio uploads it ${new Date(c.scheduled_for).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}`
                  : (LABEL[c.status] || c.status)}</span>
              )}
              {c.error && <span className="text-warn">{c.error}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
