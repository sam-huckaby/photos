import { useEffect, useRef, useState } from 'react'
import { X, ChevronLeft, ChevronRight, Info, Download, Trash2, Play, Image, ZoomIn, ZoomOut, Pencil, Archive } from 'lucide-react'
import { api, ticket, bytes, type Asset, type Album } from './api'
import { MediaImage, Modal } from './ui'
type Resource = { id: string; name: string; size: number; role: string; status: string }
type Version = { version: number; state: string; metadata: unknown; created_at: number }
export function Viewer({ asset, albums, onClose, onPrevious, onNext, onChanged, onError }: {
  asset: Asset; albums: Album[]; onClose: () => void; onPrevious?: () => void; onNext?: () => void; onChanged: () => void; onError: (s: string) => void;
}) {
  const [info, setInfo] = useState(false), [editing, setEditing] = useState(false), [play, setPlay] = useState(asset.media_type === 'video')
  const [url, setUrl] = useState(''), [zoom, setZoom] = useState(1), [versions, setVersions] = useState<Version[]>([]), [resources, setResources] = useState<Resource[]>([])
  const video = useRef<HTMLVideoElement>(null), position = useRef(0)
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null), canvas = useRef<HTMLDivElement>(null)
  useEffect(() => {
    setPlay(asset.media_type === 'video'); setUrl(''); setZoom(1); position.current = 0
    api<Version[]>(`/assets/${asset.id}/versions`).then(setVersions).catch(e => onError(e.message))
    api<Resource[]>(`/assets/${asset.id}/resources`).then(setResources).catch(e => onError(e.message))
  }, [asset.id, asset.version])
  useEffect(() => {
    let active = true
    async function renew() { if (play && !asset.deleted_at) try { const next = await ticket(asset.id, 'playback'); if (active) { position.current = video.current?.currentTime || position.current; setUrl(next) } } catch (e) { onError((e as Error).message) } }
    void renew(); const timer = setInterval(renew, 240000)
    return () => { active = false; clearInterval(timer) }
  }, [asset.id, play])
  useEffect(() => {
    const old = document.body.style.overflow; document.body.style.overflow = 'hidden'
    function key(e: KeyboardEvent) {
      if (editing || ['INPUT', 'TEXTAREA', 'SELECT'].includes((e.target as HTMLElement).tagName)) return
      if (e.key === 'Escape') onClose()
      if (e.key === 'ArrowLeft') onPrevious?.()
      if (e.key === 'ArrowRight') onNext?.()
      if (e.key === 'i') setInfo(v => !v)
    }
    window.addEventListener('keydown', key)
    return () => { document.body.style.overflow = old; window.removeEventListener('keydown', key) }
  }, [onClose, onPrevious, onNext, editing])
  async function mutate(path: string, method = 'POST', data?: unknown) {
    try { await api(`/assets/${asset.id}${path}`, { method, body: data === undefined ? undefined : JSON.stringify(data) }); onChanged() }
    catch (error) { onError((error as Error).message) }
  }
  return <div className="viewer" role="dialog" aria-modal="true" aria-label={asset.name}>
    <header className="viewer-toolbar"><button className="icon" aria-label="Close viewer" onClick={onClose}><X /></button><span>{asset.name}</span><div className="viewer-actions">
      {!asset.deleted_at && <><button className="icon" aria-label="Download original" onClick={async () => { try { const a = document.createElement('a'); a.href = await ticket(asset.id, 'original'); a.click() } catch (e) { onError((e as Error).message) } }}><Download size={20} /></button>
        {!play && <><button className="icon" aria-label="Zoom out" onClick={() => setZoom(z => Math.max(1, z - 0.5))}><ZoomOut size={20} /></button><button className="icon" aria-label="Zoom in" onClick={() => setZoom(z => Math.min(5, z + 0.5))}><ZoomIn size={20} /></button></>}
        <button className="icon" aria-label="Edit metadata" onClick={() => setEditing(true)}><Pencil size={19} /></button>
        <button className="icon" aria-label={asset.archived ? 'Unarchive' : 'Archive photo'} onClick={() => void mutate('', 'PATCH', { archived: !asset.archived })}><Archive size={19} /></button></>}
      <button className="icon" aria-label="Show details" aria-pressed={info} onClick={() => setInfo(!info)}><Info size={20} /></button>
      {asset.deleted_at ? <button className="primary" onClick={() => void mutate('/restore')}>Restore</button> : <button className="icon" aria-label="Move to trash" onClick={() => { if (confirm(asset.storage_type === 'indexed' ? 'Move this indexed file to its source trash directory? It stays there until you manually empty it. The phone copy is not deleted.' : 'Move to trash for 30 days? The phone copy is not deleted.')) void mutate('', 'DELETE') }}><Trash2 size={20} /></button>}
    </div></header>
    <div className="viewer-body"><button className="viewer-arrow" aria-label="Previous photo" disabled={!onPrevious} onClick={onPrevious}><ChevronLeft /></button>
      <div className={`viewer-media ${zoom > 1 ? 'zoomed' : ''}`} ref={canvas} onDoubleClick={() => setZoom(z => z === 1 ? 2 : 1)}
        onPointerDown={e => { if (zoom <= 1 || !canvas.current) return; drag.current = { x: e.clientX, y: e.clientY, left: canvas.current.scrollLeft, top: canvas.current.scrollTop }; canvas.current.setPointerCapture(e.pointerId) }}
        onPointerMove={e => { if (!drag.current || !canvas.current) return; canvas.current.scrollLeft = drag.current.left - e.clientX + drag.current.x; canvas.current.scrollTop = drag.current.top - e.clientY + drag.current.y }}
        onPointerUp={() => { drag.current = null }}>
        {play && !asset.deleted_at ? url ? <video ref={video} key={url} src={url} controls autoPlay playsInline onLoadedMetadata={() => { if (video.current && position.current) video.current.currentTime = position.current }} onError={() => onError('This browser cannot play the original codec. Generate a compatible playback rendition or download the original.')} /> : <p>Loading video…</p> :
          <div className="zoom-surface" style={{ width: `${zoom * 100}%`, height: `${zoom * 100}%` }}><MediaImage asset={asset} kind="preview" /></div>}
        {asset.media_type === 'live' && !asset.deleted_at && <button className="live-toggle secondary" onClick={() => setPlay(!play)}>{play ? <Image size={17} /> : <Play size={17} />}{play ? 'Show photo' : 'Play Live Photo'}</button>}
      </div><button className="viewer-arrow" aria-label="Next photo" disabled={!onNext} onClick={onNext}><ChevronRight /></button>
      {info && <aside className="details"><h2>Details</h2><dl><dt>Filename</dt><dd>{asset.name}</dd><dt>Captured</dt><dd>{asset.captured_at || 'Unknown'}</dd><dt>Dimensions</dt><dd>{asset.width && asset.height ? `${asset.width} × ${asset.height}` : 'Processing'}</dd><dt>Description</dt><dd>{asset.description || '—'}</dd><dt>Rating</dt><dd>{asset.rating ? `${asset.rating} / 5` : 'Unrated'}</dd><dt>Location</dt><dd>{asset.latitude !== null ? `${asset.latitude?.toFixed(6)}, ${asset.longitude?.toFixed(6)}` : 'Not set'}</dd><dt>Protection</dt><dd>Stored on server<br /><small>Independent backup not verified</small></dd></dl>
        <h3>Original resources</h3>{resources.map(r => <div className="resource" key={r.id}><span>{r.name}<small>{r.role} · {bytes(r.size)}</small></span><button className="icon" aria-label={`Download ${r.name}`} onClick={async () => { try { const a = document.createElement('a'); a.href = await ticket(asset.id, `resource:${r.id}`); a.click() } catch (e) { onError((e as Error).message) } }}><Download size={16} /></button></div>)}
        <label>Add to album<select defaultValue="" onChange={async e => { const id = e.target.value; if (!id) return; try { await api('/assets/bulk', { method: 'POST', body: JSON.stringify({ selection: { ids: [asset.id] }, action: 'add_to_album', album_id: id }) }); onChanged() } catch (e) { onError((e as Error).message) } }}><option value="">Choose an album</option>{albums.map(a => <option value={a.id} key={a.id}>{a.name}</option>)}</select></label>
        <label>Set as album cover<select defaultValue="" onChange={async e => { const id = e.target.value; if (!id) return; try { await api(`/albums/${id}`, { method: 'PATCH', body: JSON.stringify({ cover_asset_id: asset.id }) }); onChanged() } catch (e) { onError((e as Error).message) } }}><option value="">Choose an album</option>{albums.map(a => <option value={a.id} key={a.id}>{a.name}</option>)}</select></label>
        <h3>Versions</h3>{versions.map(v => <details key={v.version}><summary>Version {v.version} · {v.state}</summary><pre>{JSON.stringify(v.metadata, null, 2)}</pre><button className="text-button" onClick={async () => { try {
          const rs = await api<Resource[]>(`/assets/${asset.id}/resources?version=${v.version}`)
          for (const r of rs.filter(r => r.status === 'verified')) { const a = document.createElement('a'); a.href = await ticket(asset.id, `resource:${r.id}`); a.click() }
        } catch (e) { onError((e as Error).message) } }}>Download version resources</button></details>)}
      </aside>}
    </div>
    {editing && <MetadataEditor asset={asset} onClose={() => setEditing(false)} onSave={onChanged} />}
  </div>
}
function MetadataEditor({ asset, onClose, onSave }: { asset: Asset; onClose: () => void; onSave: () => void }) {
  const [error, setError] = useState(''), [busy, setBusy] = useState(false)
  return <Modal title="Edit metadata" onClose={onClose}><form onSubmit={async e => {
    e.preventDefault(); const form = new FormData(e.currentTarget); setBusy(true); setError('')
    const body: Record<string, unknown> = { name: form.get('name'), description: form.get('description'), rating: Number(form.get('rating')) }
    const date = String(form.get('date') || '')
    if (date) body.captured_at = new Date(date).toISOString()
    if (form.get('clear_location') === 'on') body.clear_location = true
    else if (form.get('latitude') !== '' || form.get('longitude') !== '') {
      if (form.get('latitude') === '' || form.get('longitude') === '') { setError('Supply both coordinates'); setBusy(false); return }
      body.latitude = Number(form.get('latitude')); body.longitude = Number(form.get('longitude'))
    }
    try { await api(`/assets/${asset.id}`, { method: 'PATCH', body: JSON.stringify(body) }); onSave() }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }}>
    <label>Filename<input name="name" defaultValue={asset.name} required maxLength={512} /></label>
    <label>Description<textarea name="description" defaultValue={asset.description} maxLength={10000} /></label>
    <label>Capture date<input name="date" type="datetime-local" /></label>
    <label>Rating<select name="rating" defaultValue={asset.rating}>{[0, 1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n ? `${n} stars` : 'Unrated'}</option>)}</select></label>
    <div className="form-row"><label>Latitude<input name="latitude" type="number" step="any" min={-90} max={90} defaultValue={asset.latitude ?? ''} /></label><label>Longitude<input name="longitude" type="number" step="any" min={-180} max={180} defaultValue={asset.longitude ?? ''} /></label></div>
    <label className="checkbox"><input type="checkbox" name="clear_location" />Remove location</label>
    <p className="note">These changes update the catalog. Original file bytes, including embedded GPS metadata, are preserved.</p>
    {error && <p className="error" role="alert">{error}</p>}<button className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
  </form></Modal>
}
