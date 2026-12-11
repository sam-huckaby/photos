import { useCallback, useEffect, useState } from 'react'
import { api, bytes } from './api'
import './libraries.css'
import { LibraryDeletion } from './LibraryDeletion'

export type Ingest = { id: string; source_id: string; library_id: string; library_name: string; path: string; phase: string; state: string; error: string | null; files: number; bytes: number; indexed: number; skipped: number; failed: number }
type Detail = {
  id: string; name: string; state: string; owner: boolean; configure_sources: boolean; approved_roots: string[]
  members: { id: string; name: string; email: string; owner: boolean }[]
  sources: { id: string; path: string; trash_path: string; available: boolean; error: string | null }[]
  ingests: Ingest[]
  operations: { id: string; name: string; operation: string; state: string; error: string | null }[]
}
export function IngestProgress({ runs, onRefresh, onError, canControl = true }: { runs: Ingest[]; onRefresh: () => void; onError: (error: string) => void; canControl?: boolean }) {
  const [busy, setBusy] = useState('')
  async function control(run: Ingest, action: string) {
    setBusy(run.id)
    try { await api(`/ingests/${run.id}/${action}`, { method: 'POST' }); onRefresh() }
    catch (e) { onError((e as Error).message) } finally { setBusy('') }
  }
  if (!runs.length) return <p className="note">No background indexing jobs.</p>
  return <div className="ingest-progress">
    <p className="banner">Feel free to close this window and come back later. Jobs run on the server; review steps wait for your confirmation.</p>
    <p className="note">Thumbnail processing may continue after indexing finishes.</p>
    {runs.map(run => <section className="ingest-run" key={run.id} aria-label={`Indexing ${run.library_name}`}>
      <div className="panel-heading"><strong>{run.library_name}</strong><span className="status-chip">{run.phase === 'scan' ? 'Scanning' : 'Indexing'} · {run.state}</span></div>
      <p className="source-path">{run.path}</p>
      <a className="text-button" href={`#library/${run.library_id}`}>Open library settings</a>
      <p className="note">{run.files.toLocaleString()} files · {bytes(run.bytes)} · {run.indexed} indexed · {run.skipped} skipped · {run.failed} failed</p>
      {run.phase === 'index' && <progress aria-label="Indexing progress" max={Math.max(1, run.files)} value={run.indexed + run.skipped} />}
      {run.state === 'review' && <p className="note">Review this scan before starting. Supported photos and videos will be indexed in place; other files remain untouched. No duplicate media copy is created.</p>}
      {run.error && <p role="alert" className="error">{run.error}</p>}
      {canControl && <div className="library-actions">
        {run.state === 'review' && <button className="primary" disabled={busy === run.id} onClick={() => void control(run, 'start')}>Start indexing</button>}
        {['queued', 'running'].includes(run.state) && <button className="secondary" disabled={busy === run.id} onClick={() => void control(run, 'pause')}>Pause</button>}
        {['paused', 'failed'].includes(run.state) && <button className="secondary" disabled={busy === run.id} onClick={() => void control(run, 'resume')}>{run.state === 'failed' ? 'Retry indexing' : 'Resume'}</button>}
        {!['done', 'cancelled'].includes(run.state) && <button className="text-button danger" disabled={busy === run.id} onClick={() => { if (confirm('Cancel this job? Already indexed photos stay in the library. Source files are not deleted.')) void control(run, 'cancel') }}>Cancel job</button>}
      </div>}
    </section>)}
  </div>
}
export function BackgroundIngests({ onError }: { onError: (error: string) => void }) {
  const [runs, setRuns] = useState<Ingest[]>([])
  const refresh = useCallback(() => { api<Ingest[]>('/ingests').then(setRuns).catch(e => onError(e.message)) }, [])
  useEffect(() => { refresh(); const timer = setInterval(refresh, 3000); return () => clearInterval(timer) }, [refresh])
  return <IngestProgress runs={runs} onRefresh={refresh} onError={onError} canControl={false} />
}
export function LibrarySettings({ library, onUpdated, onError }: { library: string; onUpdated: () => void; onError: (error: string) => void }) {
  const [detail, setDetail] = useState<Detail | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const refresh = useCallback(() => {
    if (!library) return
    api<Detail>(`/libraries/${library}`).then(setDetail).catch(e => setError(e.message))
  }, [library])
  useEffect(() => { setDetail(null); setError(''); refresh(); const timer = setInterval(refresh, 2000); return () => clearInterval(timer) }, [refresh])
  async function action(path: string, data?: unknown, method = 'POST') {
    setBusy(true); setError('')
    try { const result = await api<{ id: string }>(path, { method, body: data === undefined ? undefined : JSON.stringify(data) }); refresh(); onUpdated(); return result }
    catch (e) { setError((e as Error).message); throw e } finally { setBusy(false) }
  }
  return <div className="library-settings">
    {error && <p role="alert" className="error">{error}</p>}
    {!detail ? <p role="status">Loading library…</p> : <>
      <section className="panel"><h2>Library</h2>
        {detail.owner && detail.state === 'active' ? <form key={detail.id} onSubmit={async e => { e.preventDefault(); try { await action(`/libraries/${library}`, { name: new FormData(e.currentTarget).get('name') }, 'PATCH') } catch { /* shown above */ } }}>
          <label>Library name<input name="name" defaultValue={detail.name} maxLength={200} required /></label><button className="secondary" disabled={busy}>Save library</button>
        </form> : <p>{detail.name}</p>}
      </section>
      <section className="panel"><h2>Members</h2>
        <p className="note">Members can browse, upload, organize, trash, and restore this library's photos. Only the owner manages membership. Other private libraries are not shared.</p>
        {detail.members.map(member => <div className="resource" key={member.id}><span>{member.name}<small>{member.email}{member.owner ? ' · Owner' : ' · Contributor'}</small></span>
          {detail.owner && detail.state === 'active' && !member.owner && <button className="text-button danger" disabled={busy} onClick={() => { if (confirm(`Remove ${member.name} from this library?`)) void action(`/libraries/${library}/members/${member.id}`, undefined, 'DELETE').catch(() => {}) }}>Remove member</button>}
        </div>)}
        {detail.owner && detail.state === 'active' && <form onSubmit={async e => { e.preventDefault(); const form = e.currentTarget; try { await action(`/libraries/${library}/members`, { email: new FormData(form).get('email') }); form.reset() } catch { /* shown above */ } }}>
          <label>Existing account email<input name="email" type="email" required /></label><button className="secondary" disabled={busy}>Add member</button>
        </form>}
      </section>
      <section className="panel wide"><h2>Source folders</h2>
        <p className="note">Indexing is read-only and recursive. Originals stay in their existing folders. Symlinks and .photos-trash are excluded. Use Scan folder again to discover new files; this is not a continuous filesystem watcher.</p>
        {detail.sources.map(source => <div className="source-entry" key={source.id}><strong className="source-path">{source.path}</strong>
          <p className="note">{source.available ? 'Available' : 'Unavailable — catalog preserved'} · Trash directory: <span className="source-path">{source.trash_path}</span></p>
          {source.error && <p className="error">{source.error}</p>}
          {detail.configure_sources && <button className="secondary" disabled={busy || !source.available || detail.ingests.some(run => run.source_id === source.id && !['done', 'cancelled'].includes(run.state))} onClick={() => void action(`/sources/${source.id}/scan`).catch(() => {})}>Scan folder</button>}
        </div>)}
        <p className="note">An explicit Trash action moves indexed files into the source's .photos-trash directory on the same filesystem. They stay there until you manually empty it. Restore never overwrites existing files. Managed uploads still use 30-day retention.</p>
        {detail.configure_sources ? <form onSubmit={async e => {
          e.preventDefault(); const form = e.currentTarget
          try { const result = await action(`/libraries/${library}/sources`, { path: new FormData(form).get('path') }); if (result) await action(`/sources/${result.id}/scan`); form.reset() } catch { /* shown above */ }
        }}><p className="note">Approved server roots: {detail.approved_roots.length ? detail.approved_roots.join(', ') : 'None. Configure PHOTOS_INGEST_ROOTS before adding a source.'}</p>
          <label>Server source folder<input name="path" placeholder="/mnt/Media/Family" required /></label>
          <button className="secondary" disabled={busy || !detail.approved_roots.length}>Add folder and scan</button>
        </form> : <p className="note">An administrator who owns this library must configure source folders.</p>}
      </section>
      <section className="panel wide"><h2>Indexing progress</h2><IngestProgress runs={detail.ingests} onRefresh={refresh} onError={onError} canControl={detail.configure_sources} /></section>
      {detail.operations.length > 0 && <section className="panel wide"><h2>File operations needing attention</h2>{detail.operations.map(op => <div className="source-entry" key={op.id}><strong>{op.name} · {op.operation} · {op.state}</strong><p className="error">{op.error}</p>
        <button className="secondary" disabled={busy || op.state === 'pending'} onClick={() => void action(`/source-operations/${op.id}/retry`).catch(() => {})}>Retry file operation</button>
      </div>)}</section>}
      <LibraryDeletion library={library} onUpdated={onUpdated} />
    </>}
  </div>
}
