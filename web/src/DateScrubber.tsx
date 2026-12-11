import { useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'

export type DateBucket = { date: string; count: number }
export function DateScrubber({ buckets, current, onJump }: { buckets: DateBucket[]; current: string; onJump: (date: string) => void }) {
  const track = useRef<HTMLDivElement>(null)
  const [preview, setPreview] = useState<number | null>(null)
  const dragging = useRef(false), target = useRef(0)
  if (!buckets.length) return null
  const found = buckets.findIndex(b => b.date === current)
  const index = preview ?? Math.max(0, found)
  const fraction = (n: number) => buckets.length === 1 ? 0 : n / (buckets.length - 1)
  const label = (n: number) => new Date(`${buckets[n].date}T12:00:00`).toLocaleDateString(undefined, { month: 'long', year: 'numeric', day: 'numeric' })
  const pick = (e: PointerEvent) => {
    const rect = track.current!.getBoundingClientRect()
    target.current = Math.round(Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height)) * (buckets.length - 1))
    setPreview(target.current)
  }
  const jump = (n: number) => { onJump(buckets[n].date); setPreview(null) }
  function key(e: KeyboardEvent) {
    let next = index
    if (e.key === 'ArrowDown' || e.key === 'ArrowRight') next++
    else if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') next--
    else if (e.key === 'PageDown') next += 10
    else if (e.key === 'PageUp') next -= 10
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = buckets.length - 1
    else return
    e.preventDefault(); jump(Math.max(0, Math.min(buckets.length - 1, next)))
  }
  let lastLabel = -1
  return <div className={`date-scrubber ${preview !== null ? 'scrubbing' : ''}`} aria-label="Timeline dates">
    <div ref={track} className="date-track" role="slider" tabIndex={0} aria-label="Jump to date" aria-orientation="vertical"
      aria-valuemin={0} aria-valuemax={Math.max(1, buckets.length - 1)} aria-valuenow={index} aria-valuetext={label(index)}
      onKeyDown={key} onPointerDown={e => { if (e.button !== 0) return; dragging.current = true; e.currentTarget.setPointerCapture(e.pointerId); pick(e) }}
      onPointerMove={e => { if (dragging.current) pick(e) }}
      onPointerUp={e => { if (!dragging.current) return; pick(e); dragging.current = false; jump(target.current) }}
      onPointerCancel={() => { dragging.current = false; setPreview(null) }}>
      {buckets.map((b, n) => {
        const year = b.date.slice(0, 4), month = b.date.slice(0, 7)
        const newYear = n === 0 || year !== buckets[n - 1].date.slice(0, 4)
        const boundary = newYear || month !== buckets[n - 1].date.slice(0, 7)
        if (!boundary) return null
        const show = fraction(n) - lastLabel >= 0.1
        if (show) lastLabel = fraction(n)
        return <span key={b.date} className={`date-tick ${newYear ? 'year' : ''}`} style={{ top: `${fraction(n) * 100}%` }}>
          {show && <span>{newYear ? year : new Date(`${b.date}T12:00:00`).toLocaleDateString(undefined, { month: 'short' })}</span>}
        </span>
      })}
      <span className="date-handle" style={{ top: `${fraction(index) * 100}%` }}><span className="date-tooltip">{label(index)}</span></span>
    </div>
  </div>
}
