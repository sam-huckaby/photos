import { useEffect, useState } from 'react'
import { api, type Library } from './api'
import { Modal } from './ui'

type Detail = {
  id: string; name: string; state: string; owner: boolean
  lifecycle: {
    managed_trash: number; indexed_trash: number; pending: number
    cleanup_errors: { id: string; name: string; error: string }[]
    operation: { state: string; error: string | null } | null
  }
}
export const retentionNotice = 'Managed photos are permanently deleted automatically after 30 days in Trash. Indexed photos stay in the source’s .photos-trash until you explicitly empty indexed Trash. A deleting library stays visible until its retained photos are gone. Backups and snapshots are not deleted.'

export function LibraryDeletion({ library, onUpdated, trash = false }: { library: string; onUpdated: () => void; trash?: boolean }) {
  const [detail, setDetail] = useState<Detail | null>(null)
  const [dialog, setDialog] = useState(false), [emptyDialog, setEmptyDialog] = useState(false)
  const [mode, setMode] = useState<'transfer' | 'delete'>('transfer'), [destination, setDestination] = useState('new')
  const [destinations, setDestinations] = useState<Library[]>([])
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  useEffect(() => {
    setDetail(null); setDialog(false); setEmptyDialog(false); setError('')
    if (!library) return
    let active = true
    const refresh = () => api<Detail>(`/libraries/${library}`).then(v => { if (active) setDetail(v) }).catch(() => { /* parent refresh handles a completed removal */ })
    void refresh()
    const timer = setInterval(() => void refresh(), 3000)
    return () => { active = false; clearInterval(timer) }
  }, [library])
  async function action(path: string, body?: unknown) {
    setBusy(true); setError('')
    try {
      await api(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
      setDialog(false); setEmptyDialog(false)
      onUpdated()
      // An empty library can finish removal before this refresh reaches the server.
      setDetail(await api<Detail>(`/libraries/${library}`).catch(() => null))
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  if (!detail) return null
  const operation = detail.lifecycle.operation
  const deleting = detail.state === 'deleting'
  return <section className="panel wide library-deletion">
    {!trash && <h2>{detail.state === 'active' ? 'Delete library' : 'Library operation'}</h2>}
    {(trash || detail.state !== 'active') && <p className="note">{retentionNotice}</p>}
    {detail.state !== 'active' && <div role="status">
      <strong>{deleting ? 'Deleting' : 'Transferring'} · {operation?.state}</strong>
      <p>{detail.lifecycle.pending} pending changes · {detail.lifecycle.managed_trash} managed photos in Trash · {detail.lifecycle.indexed_trash} indexed photos in Trash</p>
      <p className="note">Uploads and library changes are disabled. Progress survives closing the browser and server restarts.</p>
      {operation?.error && <p role="alert" className="error">{operation.error} Processing will retry safely.</p>}
      {deleting && operation && ['trashing', 'waiting'].includes(operation.state) && detail.owner && <>
        <p className="note">Cancellation restores only surviving photos trashed by this operation. Previously trashed photos stay in Trash; permanently deleted photos cannot be recovered.</p>
        <button className="secondary" disabled={busy} onClick={() => void action(`/libraries/${library}/deletion/cancel`)}>Cancel deletion and restore</button>
      </>}
    </div>}
    {error && <p role="alert" className="error">{error}</p>}
    {detail.lifecycle.cleanup_errors.map(e => <p role="alert" className="error" key={e.id}>{e.name}: {e.error}. Retrying every five minutes.</p>)}
    {detail.owner && detail.state === 'active' && !trash && <>
      <p className="note">Remove this library for all members. Choose whether to transfer its photos or move them to Trash.</p>
      <button className="secondary danger" disabled={busy} onClick={async () => {
        try {
          const libraries = await api<Library[]>('/libraries')
          setDestinations(libraries.filter(l => l.owner && l.id !== library && l.state === 'active'))
          setMode('transfer'); setDestination('new'); setError(''); setDialog(true)
        } catch (e) { setError((e as Error).message) }
      }}>Delete library</button>
    </>}
    {trash && detail.owner && detail.lifecycle.indexed_trash > 0 && (!operation || !['trashing', 'restoring', 'transferring'].includes(operation.state)) &&
      <button className="secondary danger" disabled={busy} onClick={() => setEmptyDialog(true)}>Empty indexed Trash permanently</button>}
    {dialog && <Modal title={`Delete library: ${detail.name}`} onClose={() => { if (!busy) setDialog(false) }}>
      <form onSubmit={e => {
        e.preventDefault()
        const name = new FormData(e.currentTarget).get('new_name')
        void action(`/libraries/${library}/deletion`, mode === 'delete' ? { mode } : { mode, ...(destination === 'new' ? { new_library_name: name } : { destination_id: destination }) })
      }}>
        <p>This affects everyone with access to this library.</p>
        <label className="checkbox"><input type="radio" name="mode" checked={mode === 'transfer'} onChange={() => setMode('transfer')} />Keep photos and transfer them to another library</label>
        <label className="checkbox"><input type="radio" name="mode" checked={mode === 'delete'} onChange={() => setMode('delete')} />Delete photos by moving them to Trash</label>
        {mode === 'transfer' ? <>
          <label>Destination library<select value={destination} onChange={e => setDestination(e.target.value)}><option value="new">Create a new library</option>{destinations.map(l => <option key={l.id} value={l.id}>{l.name}</option>)}</select></label>
          {destination === 'new' && <label>New library name<input name="new_name" required maxLength={200} /></label>}
          <p className="note">Original files are not moved or copied. Metadata, albums, sources and existing Trash transfer with them. Destination members will gain access. Devices and integrations must be configured again; they are not redirected automatically.</p>
        </> : <><p className="note">{retentionNotice}</p><p className="note">Previously trashed photos keep their existing deletion deadlines. Canceling cannot recover photos already permanently deleted.</p></>}
        {error && <p role="alert" className="error">{error}</p>}
        <div className="library-actions"><button type="button" className="secondary" disabled={busy} onClick={() => setDialog(false)}>Cancel</button><button className="primary destructive" disabled={busy}>{busy ? 'Starting…' : mode === 'transfer' ? 'Transfer photos and delete library' : 'Trash photos and delete library'}</button></div>
      </form>
    </Modal>}
    {emptyDialog && <Modal title="Permanently empty indexed Trash?" onClose={() => { if (!busy) setEmptyDialog(false) }}>
      <p>This permanently deletes the indexed photo resources currently in this library’s source-local Trash. It cannot be undone. Other source files and backups are left alone.</p>
      <button className="secondary" disabled={busy} onClick={() => setEmptyDialog(false)}>Cancel</button>
      <button className="primary destructive" disabled={busy} onClick={() => void action(`/libraries/${library}/trash/empty-indexed`)}>Permanently delete indexed Trash</button>
      {error && <p role="alert" className="error">{error}</p>}
    </Modal>}
  </section>
}
