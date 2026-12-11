import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'
import { Modal } from './ui'

type Status = {
  available: boolean; enabled: boolean; paused: boolean; can_manage: boolean; discovering: boolean;
  eligible: number; indexed: number; pending: number; failed: number; waiting_previews: number;
  blocked_low_space: boolean; worker_cooling_down: boolean; threads: number | null; max_rss_mib: number | null;
  failures: { asset_id: string; error: string | null }[]
}
export function VisualSettings({ library, onError }: { library: string; onError: (s: string) => void }) {
  const [status, setStatus] = useState<Status | null>(null), [busy, setBusy] = useState(false)
  const [confirmEnable, setConfirmEnable] = useState(false)
  const cancelEnable = useRef<HTMLButtonElement>(null)
  useEffect(() => { setConfirmEnable(false) }, [library, status?.enabled, status?.available, status?.can_manage])
  useEffect(() => { if (confirmEnable) cancelEnable.current?.focus() }, [confirmEnable])
  const epoch = useRef(0)
  const refresh = useCallback(async () => {
    const request = ++epoch.current
    if (!library) return
    try {
      const value = await api<Status>(`/libraries/${library}/visual`)
      if (request === epoch.current) setStatus(value)
    } catch (e) { if (request === epoch.current) onError((e as Error).message) }
  }, [library, onError])
  useEffect(() => {
    setStatus(null); void refresh()
    const timer = setInterval(() => void refresh(), 5000)
    return () => { clearInterval(timer); epoch.current++ }
  }, [refresh])
  async function control(action: string) {
    setBusy(true)
    try { await api(`/libraries/${library}/visual`, { method: 'POST', body: JSON.stringify({ action }) }); await refresh() }
    catch (e) { onError((e as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="panel wide" aria-label="Visual search indexing"><h2>Visual search</h2>
    <p className="note">Find photos by what they show. CLIP runs locally; photos and queries are not sent to a model provider. Disabled by default.</p>
    {!status ? <p role="status">Loading visual indexing…</p> : <>
      {!status.available && <p className="note">Not configured on this server. A local model and offline worker must be configured before enabling a library.</p>}
      <dl><dt>Status</dt><dd>{!status.enabled ? 'Disabled' : status.paused ? 'Indexing paused' : 'Enabled'}</dd>
        <dt>Photos indexed</dt><dd>{status.indexed} / {status.eligible}</dd>
        <dt>Queued or processing</dt><dd>{status.pending}</dd><dt>Waiting for previews</dt><dd>{status.waiting_previews}</dd>
        <dt>Failed</dt><dd>{status.failed}</dd>
        {status.available && <><dt>Worker budget</dt><dd>{status.threads} CPU threads · {status.max_rss_mib} MiB RSS watchdog</dd></>}
      </dl>
      {status.blocked_low_space && <p role="status">Indexing paused by the free-space reserve.</p>}
      {status.enabled && status.discovering && <p role="status">Discovering existing photo previews in bounded, restartable batches…</p>}
      {status.worker_cooling_down && <p role="status">The visual worker failed. Indexing is cooling down for up to a minute; verify the model/runtime and retry.</p>}
      <p className="note">Photos only for now; videos and Live Photos are not indexed. Results are nearest visual matches, not guaranteed object detections. Pausing indexing keeps search available; disabling hides search and retains derived data for reuse.</p>
      {status.can_manage && <div className="heading-actions">
        {!status.enabled ? <button className="secondary" disabled={busy || !status.available} onClick={() => setConfirmEnable(true)}>Enable visual search and index photos</button> : <>
          <button className="secondary" disabled={busy || !status.available} onClick={() => void control(status.paused ? 'resume' : 'pause')}>{status.paused ? 'Resume visual indexing' : 'Pause visual indexing'}</button>
          <button className="secondary" disabled={busy || !status.available} onClick={() => void control('index')}>Index missing photos</button>
          {(status.failed > 0 || status.worker_cooling_down) && <button className="secondary" disabled={busy || !status.available} onClick={() => void control('retry')}>Retry failed visual jobs</button>}
          <button className="text-button" disabled={busy} onClick={() => void control('disable')}>Disable visual search</button>
        </>}
      </div>}
      {status.failures.map(item => <p className="note error" key={item.asset_id}>{item.asset_id.slice(0, 8)}: {item.error}</p>)}
      {confirmEnable && !status.enabled && status.available && status.can_manage && <Modal title="Enable visual search?" onClose={() => setConfirmEnable(false)}>
        <p>This starts background indexing of existing photo previews in this library. New photos will be indexed automatically when their previews are ready.</p>
        <p>Indexing uses server CPU and memory and continues after you close the browser. Photos and search queries stay on your server; they are not sent to a model provider.</p>
        <p>You can pause indexing or disable visual search later in these settings. Originals are not changed.</p>
        <div className="heading-actions"><button ref={cancelEnable} className="secondary" onClick={() => setConfirmEnable(false)}>Cancel</button>
          <button className="primary" disabled={busy} onClick={() => { setConfirmEnable(false); void control('enable') }}>Enable and start indexing</button></div>
      </Modal>}
    </>}
  </section>
}
