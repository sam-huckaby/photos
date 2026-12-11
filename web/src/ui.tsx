import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { X, Image } from 'lucide-react'
import { ticket, type Asset } from './api'
export function Modal({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const titleID = useId()
  useEffect(() => { dialog.current?.showModal(); return () => dialog.current?.close() }, [])
  return <dialog ref={dialog} className="modal" aria-labelledby={titleID} onCancel={onClose}><header><h2 id={titleID}>{title}</h2><button className="icon" aria-label="Close dialog" onClick={onClose}><X /></button></header>{children}</dialog>
}
export function MediaImage({ asset, kind = 'thumbnail' }: { asset: Pick<Asset, 'id' | 'version' | 'name'>; kind?: string }) {
  const [url, setUrl] = useState(''), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true; setFailed(false)
    ticket(asset.id, kind).then(url => { if (active) setUrl(url) }).catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [asset.id, asset.version, kind, attempt])
  useEffect(() => {
    if (!failed || attempt >= 6) return
    const timer = setTimeout(() => setAttempt(n => n + 1), 5000)
    return () => clearTimeout(timer)
  }, [failed, attempt])
  return failed ? <span className="image-fallback"><Image size={22} /><span>Preview unavailable</span></span> : url ? <img src={url} alt={asset.name} onError={() => setFailed(true)} loading="lazy" /> : <span className="image-placeholder" />
}
