import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { api, type Asset } from './api'
import { MediaImage } from './ui'
import { useMapTilesEnabled } from './preferences'
import './map.css'

type Cluster = { id: string; count: number; latitude: number; longitude: number; asset_id: string }
type ViewportPage = { items: Asset[]; total: number; next_cursor: string | null }

export function MapView({ library, onOpen }: { library: string; onOpen: (id: string) => void }) {
  const element = useRef<HTMLDivElement>(null), map = useRef<L.Map | null>(null), markers = useRef<L.LayerGroup | null>(null)
  const epoch = useRef(0), controller = useRef<AbortController | null>(null), paging = useRef(false)
  const viewport = useRef<URLSearchParams | null>(null), reload = useRef<() => void>(() => {})
  const externalTiles = useMapTilesEnabled()
  const [tileError, setTileError] = useState(false), [tileAttempt, setTileAttempt] = useState(0)
  const [error, setError] = useState(''), [count, setCount] = useState(0), [photos, setPhotos] = useState<Asset[]>([])
  const [loading, setLoading] = useState(true), [loadingMore, setLoadingMore] = useState(false)
  const [next, setNext] = useState<string | null>(null), [truncated, setTruncated] = useState(false)
  const openAsset = useRef(onOpen)
  openAsset.current = onOpen

  async function loadMore() {
    if (!viewport.current || !next || paging.current) return
    const request = epoch.current, query = new URLSearchParams(viewport.current)
    query.set('cursor', next); paging.current = true; setLoadingMore(true); setError('')
    try {
      const result = await api<ViewportPage>(`/geo/assets?${query}`, { signal: controller.current?.signal })
      if (request !== epoch.current) return
      setPhotos(old => [...old, ...result.items.filter(item => !old.some(a => a.id === item.id))])
      setNext(result.next_cursor); setCount(result.total)
    } catch (e) { if (request === epoch.current) setError((e as Error).message) }
    finally { if (request === epoch.current) { paging.current = false; setLoadingMore(false) } }
  }

  useEffect(() => {
    if (!element.current) return
    const instance = L.map(element.current, { center: [20, 0], zoom: 2, minZoom: 0, maxZoom: 20, worldCopyJump: true })
    map.current = instance; markers.current = L.layerGroup().addTo(instance)
    return () => { instance.remove(); map.current = null }
  }, [])
  useEffect(() => {
    if (!map.current) return
    setTileError(false)
    if (!externalTiles) return
    // OSM requires a Referer. Override only tile images: send the origin,
    // never photo paths, query strings, hashes, or media tickets.
    const layer = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { referrerPolicy: 'origin', attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors', maxNativeZoom: 19, maxZoom: 20 })
    layer.on('tileerror', () => { setTileError(true); layer.remove() })
    layer.addTo(map.current)
    return () => { layer.off(); layer.remove() }
  }, [externalTiles, tileAttempt])
  useEffect(() => {
    const instance = map.current
    if (!instance || !library) return
    let timer: ReturnType<typeof setTimeout> | undefined
    const invalidate = () => {
      epoch.current++; controller.current?.abort()
      if (timer) clearTimeout(timer)
      viewport.current = null; paging.current = false
      setPhotos([]); setNext(null); setCount(0); setError(''); setLoading(true); setLoadingMore(false)
      setTruncated(false); markers.current?.clearLayers()
    }
    const load = () => {
      invalidate()
      const request = epoch.current
      timer = setTimeout(async () => {
        const bounds = instance.getBounds(), abort = new AbortController()
        controller.current = abort
        const normalize = (n: number) => ((n + 180) % 360 + 360) % 360 - 180
        const world = bounds.getEast() - bounds.getWest() >= 360
        const query = new URLSearchParams({ library_id: library, west: String(world ? -180 : normalize(bounds.getWest())), east: String(world ? 180 : normalize(bounds.getEast())), south: String(Math.max(-90, bounds.getSouth())), north: String(Math.min(90, bounds.getNorth())), zoom: String(Math.floor(instance.getZoom())) })
        try {
          const [result, page] = await Promise.all([
            api<{ clusters: Cluster[]; truncated: boolean }>(`/geo/clusters?${query}`, { signal: abort.signal }),
            api<ViewportPage>(`/geo/assets?${query}`, { signal: abort.signal }),
          ])
          if (request !== epoch.current) return
          viewport.current = query
          markers.current?.clearLayers(); setCount(page.total); setTruncated(result.truncated)
          setPhotos(page.items); setNext(page.next_cursor)
          for (const cluster of result.clusters) {
            const icon = L.divIcon({ className: 'map-cluster', html: `<span>${cluster.count}</span>`, iconSize: [38, 38] })
            L.marker([cluster.latitude, cluster.longitude], { icon }).addTo(markers.current!).on('click', () => {
              if (cluster.count === 1) openAsset.current(cluster.asset_id)
              else instance.setView([cluster.latitude, cluster.longitude], Math.min(20, instance.getZoom() + 2))
            })
          }
        } catch (e) { if (request === epoch.current) setError((e as Error).message) }
        finally { if (request === epoch.current) setLoading(false) }
      }, 200)
    }
    reload.current = load
    instance.on('movestart zoomstart', invalidate); instance.on('moveend zoomend', load); load()
    return () => {
      instance.off('movestart zoomstart', invalidate); instance.off('moveend zoomend', load)
      if (timer) clearTimeout(timer)
      epoch.current++; controller.current?.abort(); viewport.current = null
    }
  }, [library])

  return <div className="map-layout"><div><div className="map-controls">
    <span>{loading ? 'Updating…' : `${count} geotagged items in view`}</span></div>
    {!externalTiles && <p className="note">Map background is disabled in <a href="#settings">Settings</a>.</p>}
    {tileError && <p role="alert" className="error">Map background unavailable. Photo locations still work. <button className="text-button" onClick={() => setTileAttempt(n => n + 1)}>Retry map background</button></p>}
    <div ref={element} className="photo-map" aria-label="Photo locations" />
    {truncated && <p>Zoom in to see all clusters. The photo list includes the entire viewport.</p>}</div>
    <aside className="panel map-results" aria-label="Photos in view" aria-busy={loading || loadingMore}><h2>Photos in view</h2>
      {loading ? <p role="status">Updating…</p> : <p className="note">{photos.length} of {count} items</p>}
      {error && <div role="alert" className="error">{error} <button className="text-button" onClick={() => next ? void loadMore() : reload.current()}>Retry</button></div>}
      {!loading && !error && count === 0 && <p className="note">No geotagged photos or videos in this area.</p>}
      {photos.map(a => <button className="viewport-photo" key={a.id} onClick={() => onOpen(a.id)}>
        <span className="viewport-thumbnail"><MediaImage asset={a} /></span><span className="viewport-filename">{a.name}</span>
      </button>)}
      {next && <button className="secondary" disabled={loadingMore} onClick={() => void loadMore()}>{loadingMore ? 'Loading…' : 'Load more photos'}</button>}
    </aside></div>
}
