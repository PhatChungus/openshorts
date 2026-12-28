import React from 'react';
import { Youtube } from 'lucide-react';
import KeyInput from './KeyInput';

// Settings › YouTube auto-upload (self-host): the user's Zernio key, which
// channel, and whether every new job uploads its clips by itself. Uploads are
// always private: the server has no other setting.
export default function ZernioCard({
  zernio, zernioKey, onKeyChange, serverKey, account, onAccountChange, auto, onAutoChange,
}) {
  const { accounts, error, loading, reload } = zernio;
  const ready = !!zernioKey || serverKey;
  const chosen = (accounts || []).find((a) => a.id === account);

  return (
    <div className="card p-4 sm:p-6 mt-8">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-input bg-paper3 flex items-center justify-center shrink-0">
            <Youtube size={16} className="text-brass" />
          </div>
          <h2 className="text-base font-medium text-ink lowercase">YouTube auto-upload</h2>
        </div>
        <span className="readout">optional</span>
      </div>
      <p className="text-xs text-muted mb-4 leading-relaxed">
        Sends every finished clip to your YouTube channel through <strong>Zernio</strong>, with its
        title, description and tags, always as <strong>private</strong>. Review them in YouTube Studio
        and publish the ones you like there.
      </p>
      <div className="space-y-4">
        <label className="block text-sm text-muted">
          Zernio API Key{!zernioKey && serverKey && <span className="text-ok"> — set on the server</span>}
        </label>
        <KeyInput
          key={zernioKey ? 'set' : 'empty'}
          bare
          title="Zernio API Key"
          placeholder="sk_..."
          savedKey={zernioKey}
          onKeySet={(k) => onKeyChange(k.trim())}
        />
        {ready && (
          <>
            {loading && <p className="text-xs text-muted">Reading your channels…</p>}
            {error && <p role="alert" className="text-xs text-warn">{error}</p>}
            {accounts && accounts.length === 0 && (
              <p className="text-xs text-warn">
                This Zernio account has no YouTube channel connected. Connect one at zernio.com, then
                press refresh.
              </p>
            )}
            {accounts && accounts.length > 0 && (
              <div>
                <label htmlFor="zernio-channel" className="block text-sm text-muted mb-2">Channel (you can change it for each video)</label>
                <select
                  id="zernio-channel"
                  value={account}
                  onChange={(e) => onAccountChange(e.target.value)}
                  className="input-field"
                >
                  {accounts.length > 1 && <option value="">Choose a channel…</option>}
                  {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                </select>
                {accounts.length > 1 && !account && (
                  <p className="text-xs text-warn mt-2">Choose a channel: nothing is uploaded until you do.</p>
                )}
                {chosen?.needs_reconnection && (
                  <p className="text-xs text-warn mt-2">Zernio says this channel has to be reconnected first.</p>
                )}
              </div>
            )}
            <label className="flex items-center gap-2 text-sm text-ink cursor-pointer">
              <input type="checkbox" checked={auto} onChange={(e) => onAutoChange(e.target.checked)} />
              Upload every new video&apos;s clips automatically (private)
            </label>
            <div className="flex gap-2">
              <button onClick={reload} disabled={loading} className="btn-quiet py-1.5 px-3 text-xs">refresh channels</button>
              {zernioKey && (
                <button
                  onClick={() => { onKeyChange(''); onAccountChange(''); }}
                  className="btn-quiet py-1.5 px-3 text-xs"
                >
                  remove key
                </button>
              )}
            </div>
          </>
        )}
        <p className="text-xs text-muted leading-relaxed">
          Your key is stored in this browser and sent to your own server only to upload your clips.
        </p>
      </div>
    </div>
  );
}
