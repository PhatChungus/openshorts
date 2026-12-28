import React from 'react';
import { Youtube } from 'lucide-react';

const OFF = 'off';

// On the clip generator: which YouTube channel this video's clips go to, or
// none. Remembered for the next video. On Colab, also whether the machine is
// shut down afterwards.
export default function ZernioPicker({ zernio, account, onAccountChange, auto, onAutoChange, colab, colabOff, onColabOffChange }) {
  const { accounts, error, loading, reload } = zernio;
  const list = accounts || [];

  return (
    <div className="mt-5 pt-4 border-t border-rule text-left">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label htmlFor="zernio-destination" className="flex items-center gap-2 text-xs text-ink2">
          <Youtube size={14} className="text-brass shrink-0" /> upload clips to (private)
        </label>
        {list.length > 0 ? (
          <select
            id="zernio-destination"
            value={auto ? account : OFF}
            onChange={(e) => {
              onAutoChange(e.target.value !== OFF);
              if (e.target.value !== OFF) onAccountChange(e.target.value);
            }}
            className="input-field !w-auto max-w-full text-xs py-1.5"
          >
            {auto && !account && <option value="">Choose a channel…</option>}
            {list.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            <option value={OFF}>Don&apos;t upload</option>
          </select>
        ) : (
          <span className="flex items-center gap-2 text-xs text-muted">
            {loading ? 'reading your channels…' : (error || 'no YouTube channel connected in Zernio')}
            {!loading && <button type="button" onClick={reload} className="btn-quiet py-1 px-2 text-xs">retry</button>}
          </span>
        )}
      </div>
      {list.length > 0 && auto && !account && (
        <p className="mt-2 text-xs text-warn">Choose a channel, or nothing is uploaded.</p>
      )}
      {colab && list.length > 0 && auto && (
        <>
          <label className="mt-3 flex items-center gap-2 text-xs text-ink2 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={colabOff}
              onChange={(e) => onColabOffChange(e.target.checked)}
              className="w-4 h-4 shrink-0 accent-[var(--color-accent)] cursor-pointer"
            />
            shut down Colab when done
          </label>
          {colabOff && (
            <p className="mt-1.5 text-[11px] leading-relaxed text-muted">
              Deletes this Colab runtime once every clip is on YouTube or scheduled for the next day.
              It stays on if a clip could not be uploaded. Leave the notebook tab open.
            </p>
          )}
        </>
      )}
    </div>
  );
}
