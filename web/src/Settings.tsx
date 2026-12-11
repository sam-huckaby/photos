import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { RefreshCw, Plus, Copy, Check } from 'lucide-react'
import { api, bytes, type Album } from './api'
import { setMapTilesEnabled, useMapTilesEnabled } from './preferences'
import './settings.css'
import { BackgroundIngests } from './LibrarySettings'
import { VisualSettings } from './VisualSettings'
const tabs = [{ id: 'general', label: 'General' }, { id: 'processing', label: 'Processing and Imports' }] as const
type Status = { originals_available: boolean; originals_free_bytes: number; data_free_bytes: number; reserve_bytes: number; cache_limit_bytes: number; cache_used_bytes: number;
  jobs: { id: string; name: string; status: string; error: string | null }[]; imports: { id: string; state: string; files: number; adopted: number }[] }
type Token = { id: string; name: string; scopes: string[]; expires_at: number }
export function SettingsPanel({ library, admin, onError }: { library: string; admin: boolean; onError: (s: string) => void }) {
  const [tab, setTab] = useState<'general' | 'processing'>('general')
  const mapTilesEnabled = useMapTilesEnabled()
  const prefix = useId(), tabButtons = useRef<(HTMLButtonElement | null)[]>([])
  const [status, setStatus] = useState<Status | null>(null), [tokens, setTokens] = useState<Token[]>([]), [albums, setAlbums] = useState<Album[]>([])
  const [secret, setSecret] = useState(''), [copied, setCopied] = useState(false), [users, setUsers] = useState<{ id: string; name: string; email: string }[]>([])
  const refresh = useCallback(() => {
    api<Status>('/status').then(setStatus).catch(e => onError(e.message))
    api<Token[]>('/tokens').then(setTokens).catch(e => onError(e.message))
    if (library) api<Album[]>(`/albums?library_id=${library}`).then(setAlbums).catch(e => onError(e.message))
    if (admin) api<typeof users>('/users').then(setUsers).catch(e => onError(e.message))
  }, [library, admin])
  useEffect(() => { refresh(); const timer = setInterval(refresh, 15000); return () => clearInterval(timer) }, [refresh])
  return <div className="settings"><div className="settings-tabs" role="tablist" aria-label="Settings sections">
    {tabs.map((item, index) => <button key={item.id} ref={button => { tabButtons.current[index] = button }}
      role="tab" id={`${prefix}-${item.id}-tab`} aria-controls={`${prefix}-${item.id}-panel`}
      aria-selected={tab === item.id} tabIndex={tab === item.id ? 0 : -1} onClick={() => setTab(item.id)}
      onKeyDown={e => {
        let next = index
        if (e.key === 'ArrowRight') next = (index + 1) % tabs.length
        else if (e.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length
        else if (e.key === 'Home') next = 0
        else if (e.key === 'End') next = tabs.length - 1
        else return
        e.preventDefault(); setTab(tabs[next].id); tabButtons.current[next]?.focus()
      }}>{item.label}</button>)}
  </div>
  <div className="settings-grid settings-panel" role="tabpanel" id={`${prefix}-general-panel`} aria-labelledby={`${prefix}-general-tab`} hidden={tab !== 'general'} tabIndex={0}>
    <section className="panel"><h2>Storage</h2>{status ? <><dl>
    <dt>Originals</dt><dd>{status.originals_available ? 'Available' : 'Unavailable — uploads paused'}</dd>
    <dt>Originals drive free</dt><dd>{bytes(status.originals_free_bytes)}</dd><dt>Application drive free</dt><dd>{bytes(status.data_free_bytes)}</dd>
    <dt>Free-space reserve</dt><dd>{bytes(status.reserve_bytes)}</dd><dt>Preview and export cache</dt><dd>{bytes(status.cache_used_bytes)} / {bytes(status.cache_limit_bytes)}</dd>
    <dt>Database</dt><dd>PostgreSQL</dd><dt>Geographic queries</dt><dd>Rust and PostgreSQL; no PostGIS</dd></dl>
    <p className="note">An independent backup has not been verified. Server storage alone is not a backup policy.</p></> : <p>Loading storage status…</p>}</section>
    <section className="panel"><h2>API tokens and devices</h2><form onSubmit={async e => {
      e.preventDefault(); const form = new FormData(e.currentTarget)
      try { const result = await api<{ token: string }>('/tokens', { method: 'POST', body: JSON.stringify({ name: form.get('name'), library_id: library, album_id: form.get('album') || null, originals: form.get('originals') === 'on' }) }); setSecret(result.token); setCopied(false); refresh() }
      catch (e) { onError((e as Error).message) }
    }}><label>Token name<input name="name" placeholder="Portal Clock" required /></label><label>Album access<select name="album"><option value="">Current library</option>{albums.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
      <label className="checkbox"><input type="checkbox" name="originals" />Allow original downloads</label><button className="secondary" disabled={!library}><Plus size={16} />Create read-only token</button></form>
      {secret && <div className="token-result"><strong>Copy this token now. It will not be shown again.</strong><code>{secret}</code><button className="text-button" onClick={async () => { await navigator.clipboard.writeText(secret); setCopied(true) }}>{copied ? <Check size={15} /> : <Copy size={15} />}{copied ? 'Copied' : 'Copy'}</button></div>}
      {tokens.map(t => <div className="resource" key={t.id}><span><strong>{t.name}</strong><small>{t.scopes.join(', ')} · {new Date(t.expires_at * 1000).toLocaleDateString()}</small></span><button className="text-button danger" onClick={async () => {
        if (!confirm(`Revoke ${t.name}?`)) return
        try { await api(`/tokens/${t.id}`, { method: 'DELETE' }); refresh() } catch (e) { onError((e as Error).message) }
      }}>Revoke</button></div>)}</section>
    <section className="panel wide"><h2>Map</h2>
      <label className="checkbox"><input type="checkbox" checked={mapTilesEnabled} onChange={e => {
        try { setMapTilesEnabled(e.target.checked) } catch { onError('Could not save the map setting in this browser.') }
      }} />Show OpenStreetMap background</label>
      <p className="note">Enabled by default. Map requests share the viewport and this site's origin with OpenStreetMap, not photo files or photo URLs. This setting is saved in this browser.</p>
    </section>
    {admin && <section className="panel wide"><h2>Family accounts</h2>{users.map(u => <div className="resource" key={u.id}><strong>{u.name}</strong><span>{u.email}</span></div>)}
      <form className="family-form" onSubmit={async e => {
        e.preventDefault(); const form = e.currentTarget
        try { await api('/users', { method: 'POST', body: JSON.stringify(Object.fromEntries(new FormData(form))) }); form.reset(); refresh() } catch (e) { onError((e as Error).message) }
      }}><label>Name<input name="name" required /></label><label>Email<input name="email" type="email" required /></label><label>Initial password<input name="password" type="password" minLength={12} required /></label><button className="secondary">Add account</button></form></section>}
  </div>
  <div className="settings-grid settings-panel" role="tabpanel" id={`${prefix}-processing-panel`} aria-labelledby={`${prefix}-processing-tab`} hidden={tab !== 'processing'} tabIndex={0}>
    <VisualSettings library={library} onError={onError} />
    <section className="panel wide"><div className="panel-heading"><h2>Processing and imports</h2><button className="icon" aria-label="Refresh server status" onClick={refresh}><RefreshCw size={17} /></button></div>
      <BackgroundIngests onError={onError} />
      {status?.imports.map(i => <div className="resource" key={i.id}><span>Import {i.id.slice(0, 8)}</span><span>{i.adopted}/{i.files} · {i.state}</span></div>)}
      {status?.jobs.map(j => <div className="resource" key={j.id}><span>{j.name}{j.error && <small className="error">{j.error}</small>}</span><span className="status-chip">{j.status}</span>{j.status === 'failed' && <button className="text-button" onClick={async () => {
        try { await api(`/jobs/${j.id}/retry`, { method: 'POST' }); refresh() } catch (e) { onError((e as Error).message) }
      }}>Retry</button>}</div>)}
      {!status && <p className="loading" role="status">Loading processing and imports…</p>}
      {status && !status.jobs.length && !status.imports.length && <p className="note">No processing jobs or imports.</p>}
    </section>
  </div></div>
}
