import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { useVirtualizer } from '@tanstack/react-virtual'
import { Aperture, Images, Heart, Folder, Trash2, Settings, Upload, Search, X, LogOut, Plus, Menu, Archive, MapPin, Check, CheckSquare, SlidersHorizontal, Download, Tag as TagIcon, MoreHorizontal } from 'lucide-react'
import { api, type Asset, type Album, type Library, type Page, type Filter, type Selection, type Tag, token } from './api'
import { uploadFile } from './upload'
import { Modal, MediaImage } from './ui'
import { LibraryDeletion, retentionNotice } from './LibraryDeletion'
import { Viewer } from './Viewer'
import { SettingsPanel } from './Settings'
import { LibrarySettings } from './LibrarySettings'
import { MapView } from './MapView'
import { DateScrubber, type DateBucket } from './DateScrubber'
import { useGalleryMarginScroll } from './useGalleryMarginScroll'
import './style.css'
import './timeline.css'
import './trash.css'
import './visual.css'

function App() {
  const [authenticated, setAuthenticated] = useState(Boolean(token()))
  useEffect(() => { const logout = () => setAuthenticated(false); window.addEventListener('photos-logout', logout); return () => window.removeEventListener('photos-logout', logout) }, [])
  return authenticated ? <LibraryApp onLogout={() => setAuthenticated(false)} /> : <Login onLogin={() => setAuthenticated(true)} />
}
function Login({ onLogin }: { onLogin: () => void }) {
  const [initialized, setInitialized] = useState<boolean | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false)
  useEffect(() => { api<{ initialized: boolean }>('/health').then(v => setInitialized(v.initialized)).catch(e => setError(e.message)) }, [])
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault(); setBusy(true); setError('')
    try {
      const result = await api<{ token: string }>(`/auth/${initialized ? 'login' : 'bootstrap'}`, { method: 'POST', body: JSON.stringify(Object.fromEntries(new FormData(e.currentTarget))) })
      sessionStorage.setItem('photos-token', result.token); onLogin()
    } catch (error) { setError((error as Error).message) } finally { setBusy(false) }
  }
  return <main className="login"><form onSubmit={submit}><div className="brand"><Aperture />Photos</div><h1>{initialized === false ? 'Create account' : 'Sign in'}</h1>
    {initialized === false && <><label>Name<input name="name" autoComplete="name" required /></label><label>Bootstrap token<input name="bootstrap_token" type="password" required /></label></>}
    <label>Email<input type="email" name="email" autoComplete="username" required /></label>
    <label>Password<input type="password" name="password" autoComplete={initialized ? 'current-password' : 'new-password'} minLength={12} required /></label>
    {error && <p role="alert" className="error">{error}</p>}
    <button className="primary" disabled={busy || initialized === null}>{busy ? 'Signing in…' : initialized ? 'Sign in' : 'Create account'}</button>
  </form></main>
}
type View = 'photos' | 'albums' | 'favorites' | 'archive' | 'map' | 'trash' | 'settings' | 'library'
function route() {
  const parts = location.hash.replace('#', '').split('/')
  return { view: (['photos', 'albums', 'favorites', 'archive', 'map', 'trash', 'settings', 'library'].includes(parts[0]) ? parts[0] : 'photos') as View, album: parts[0] === 'album' ? parts[1] : '', library: parts[0] === 'library' ? parts[1] : '' }
}
function LibraryApp({ onLogout }: { onLogout: () => void }) {
  const [location, setLocation] = useState(route), [libraries, setLibraries] = useState<Library[]>([]), [library, setLibrary] = useState('')
  const [albums, setAlbums] = useState<Album[]>([]), [tags, setTags] = useState<Tag[]>([])
  const [user, setUser] = useState({ name: '', admin: false }), [assets, setAssets] = useState<Asset[]>([])
  const [cursor, setCursor] = useState<string | null>(null), [total, setTotal] = useState(0), [loading, setLoading] = useState(false)
  const [query, setQuery] = useState(''), [media, setMedia] = useState(''), [unassigned, setUnassigned] = useState(false)
  const [searchMode, setSearchMode] = useState<'metadata' | 'visual'>('metadata')
  const [trashDateBasis, setTrashDateBasis] = useState<'deleted' | 'capture'>('deleted')
  const [from, setFrom] = useState(''), [to, setTo] = useState(''), [rating, setRating] = useState(0), [tag, setTag] = useState(''), [sort, setSort] = useState('newest')
  const [advanced, setAdvanced] = useState(false), [density, setDensity] = useState(220), [refresh, setRefresh] = useState(0)
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false), [mobileNav, setMobileNav] = useState(false)
  const [selected, setSelected] = useState(new Set<string>()), [allMatching, setAllMatching] = useState(false), [excluded, setExcluded] = useState(new Set<string>())
  const [viewer, setViewer] = useState<Asset | null>(null), [albumDialog, setAlbumDialog] = useState<'create' | 'add' | 'edit' | null>(null)
  const [tagDialog, setTagDialog] = useState(false)
  const [createLibrary, setCreateLibrary] = useState(false), [libraryBusy, setLibraryBusy] = useState(false), [libraryError, setLibraryError] = useState('')
  function refreshLibraries() { api<Library[]>('/libraries').then(v => {
    setLibraries(v)
    setLibrary(current => v.some(l => l.id === current) ? current : v[0]?.id || '')
  }).catch(e => setError(e.message)) }
  const epoch = useRef(0), anchor = useRef(0), fileInput = useRef<HTMLInputElement>(null), searchTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const selectDate = useRef<string | null>(null)
  const view = location.view, albumID = location.album
  const libraryState = libraries.find(l => l.id === library)?.state || 'active'
  const canVisualSearch = !['trash', 'settings', 'library', 'map', 'albums'].includes(view)
  const visualSearch = canVisualSearch && searchMode === 'visual'
  const currentAlbum = albums.find(a => a.id === albumID)
  const filter: Filter = useMemo(() => ({
    library_id: library, ...(albumID ? { album_id: albumID } : {}), ...(!visualSearch && query ? { q: query } : {}),
    ...(media ? { media_type: media } : {}), ...(view === 'favorites' ? { favorite: true } : {}),
    ...(view === 'archive' ? { archived: true } : {}), ...(view === 'trash' ? { trash: true } : {}),
    ...(view === 'trash' ? { date_basis: trashDateBasis } : {}),
    ...(albumID || view === 'favorites' || view === 'trash' ? { include_archived: true } : {}),
    ...(unassigned ? { unassigned: true } : {}), ...(from ? { from: `${from}T00:00:00` } : {}),
    ...(to ? { to: `${to}T23:59:59~` } : {}), ...(rating ? { min_rating: rating } : {}),
    ...(tag ? { tag_id: tag } : {}), sort: albumID ? currentAlbum?.sort_order || 'newest' : sort,
  }), [library, albumID, query, media, view, unassigned, from, to, rating, tag, sort, currentAlbum?.sort_order, trashDateBasis, visualSearch])
  const filterKey = JSON.stringify(filter)
  const selection: Selection = allMatching && !visualSearch ? { filter, exclude_ids: [...excluded] } : { ids: [...selected] }
  const selectionCount = allMatching ? Math.max(0, total - excluded.size) : selected.size
  const selectionMode = allMatching || selected.size > 0
  function clearSelection() { setSelected(new Set()); setAllMatching(false); setExcluded(new Set()) }
  function navigate(view: View, album = '') { window.location.hash = view === 'library' ? `library/${album || library}` : album ? `album/${album}` : view; setMobileNav(false) }
  useEffect(() => { const update = () => setLocation(route()); window.addEventListener('hashchange', update); return () => window.removeEventListener('hashchange', update) }, [])
  useEffect(() => {
    api<Library[]>('/libraries').then(v => {
      setLibraries(v)
      let saved = ''
      try { saved = localStorage.getItem('photos-library') || '' } catch { /* browser storage is optional */ }
      const requested = route().library || saved
      setLibrary(v.find(item => item.id === requested)?.id || v[0]?.id || '')
    }).catch(e => setError(e.message))
    api<typeof user>('/me').then(setUser).catch(e => setError(e.message))
  }, [])
  useEffect(() => { if (library) try { localStorage.setItem('photos-library', library) } catch { /* browser storage is optional */ } }, [library])
  useEffect(() => { const timer = setInterval(refreshLibraries, 5000); return () => clearInterval(timer) }, [])
  useEffect(() => { setRefresh(n => n + 1) }, [libraryState])
  useEffect(() => {
    if (libraryState === 'active' || selectionMode || viewer || busy) return
    const timer = setInterval(() => setRefresh(n => n + 1), 5000)
    return () => clearInterval(timer)
  }, [libraryState, selectionMode, viewer, busy])
  useEffect(() => {
    setViewer(null); setAssets([]); setAlbums([]); setTags([]); setBuckets([]); setTotal(0); clearSelection()
  }, [library])
  useEffect(() => { if (location.library && libraries.some(item => item.id === location.library)) setLibrary(location.library) }, [location.library, libraries])
  useEffect(() => {
    if (!library) return
    api<Album[]>(`/albums?library_id=${library}`).then(setAlbums).catch(e => setError(e.message))
    api<Tag[]>(`/tags?library_id=${library}`).then(setTags).catch(e => setError(e.message))
  }, [library, refresh])
  const [buckets, setBuckets] = useState<DateBucket[]>([]), [jumpVersion, setJumpVersion] = useState(0)
  const load = useCallback(async (next?: string, seek = false) => {
    if (!library) return
    const request = ++epoch.current; setLoading(true)
    setError('')
    try {
      if (visualSearch) {
        setBuckets([]); setCursor(null)
        if (!query.trim()) { setAssets([]); setTotal(0); return }
        const result = await api<Page>('/visual/search', { method: 'POST', body: JSON.stringify({ query, filter, limit: 100 }) })
        if (request !== epoch.current) return
        setAssets(result.items); setTotal(result.items.length); setJumpVersion(n => n + 1)
        return
      }
      const params = new URLSearchParams(Object.entries(filter).map(([k, v]) => [k, String(v)])); params.set('limit', '100')
      if (next) params.set('cursor', next)
      const result = await api<Page>(`/assets?${params}`)
      if (request !== epoch.current) return
      setAssets(old => next && !seek ? [...old, ...result.items] : result.items); setCursor(result.next_cursor)
      if (seek) setJumpVersion(n => n + 1)
      if (!next) {
        const counts = await api<{ total: number; buckets: DateBucket[] }>(`/timeline/buckets?${params}`)
        if (request === epoch.current) {
          setTotal(counts.total)
          setBuckets(filter.sort === 'oldest' ? [...counts.buckets].reverse() : counts.buckets)
          if (selectDate.current && filter.from?.startsWith(selectDate.current)) { setAllMatching(true); setExcluded(new Set()); selectDate.current = null }
        }
      }
    } catch (error) { if (request === epoch.current) setError((error as Error).message) }
    finally { if (request === epoch.current) setLoading(false) }
  }, [library, filterKey, refresh, visualSearch, query])
  useEffect(() => {
    clearSelection(); setViewer(null); setAssets([]); setTotal(0); setBuckets([]); setJumpVersion(n => n + 1)
    if (!['settings', 'albums', 'map', 'library'].includes(view)) void load()
    return () => { epoch.current++ }
  }, [load, view])
  const isSelected = (asset: Asset) => allMatching ? !excluded.has(asset.id) : selected.has(asset.id)
  function toggle(index: number, range = false) {
    const ids = range ? assets.slice(Math.min(anchor.current, index), Math.max(anchor.current, index) + 1).map(a => a.id) : [assets[index].id]
    if (allMatching) setExcluded(old => { const next = new Set(old); for (const id of ids) { if (range || next.has(id)) next.delete(id); else next.add(id) } return next })
    else setSelected(old => { const next = new Set(old); for (const id of ids) { if (range || !next.has(id)) next.add(id); else next.delete(id) } return next })
    if (!range) anchor.current = index
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable || viewer || albumDialog) return
      if ((e.ctrlKey || e.metaKey) && e.key === 'a' && assets.length) { e.preventDefault(); setSelected(new Set(assets.map(a => a.id))) }
      if (e.key === 'Escape') clearSelection()
    }
    window.addEventListener('keydown', key); return () => window.removeEventListener('keydown', key)
  }, [assets, viewer, albumDialog])
  async function act(action: string, extra: Record<string, unknown> = {}, chosen: Selection = selection) {
    setBusy(true); setError('')
    try {
      const result = await api<{ failed?: number; results?: { error?: string; status: string }[] }>('/assets/bulk', { method: 'POST', body: JSON.stringify({ selection: chosen, action, ...extra }) })
      clearSelection(); setRefresh(n => n + 1)
      if (result.failed) throw new Error(`${result.failed} items could not be changed: ${result.results?.find(r => r.status === 'failed')?.error || 'See Library settings for recovery.'}`)
    } catch (error) { setError((error as Error).message); throw error } finally { setBusy(false) }
  }
  async function exportPhotos() {
    setBusy(true); setError('')
    try {
      const result = await api<{ url: string }>('/exports', { method: 'POST', body: JSON.stringify({ selection }) })
      const link = document.createElement('a'); link.href = result.url; link.download = 'photos.zip'; link.click()
    } catch (error) { setError((error as Error).message) } finally { setBusy(false) }
  }
  async function upload(files: FileList | null) {
    if (!files) return
    setBusy(true)
    try { for (const file of Array.from(files)) await uploadFile(file, library, setNotice); setNotice('Uploads verified. Previews are processing.'); setRefresh(n => n + 1) }
    catch (error) { setError(`${(error as Error).message}. Select the same files to resume.`) }
    finally { setBusy(false); if (fileInput.current) fileInput.current.value = '' }
  }
  const title = albumID ? currentAlbum?.name || 'Album' : ({ photos: 'Photos', albums: 'Albums', favorites: 'Favorites', archive: 'Archive', map: 'Map', trash: 'Trash', settings: 'Settings', library: 'Library settings' }[view])
  return <div className="app">
    <aside className={`sidebar ${mobileNav ? 'visible' : ''}`}><a href="#photos" className="brand"><Aperture size={28} />Photos</a>
      <select aria-label="Library" value={library} onChange={e => { setLibrary(e.target.value); navigate('photos') }}>{libraries.map(l => <option value={l.id} key={l.id}>{l.name}{l.state && l.state !== 'active' ? ` · ${l.state === 'deleting' ? 'Deleting' : 'Transferring'}` : ''}</option>)}</select>
      <div className="library-buttons"><button className="text-button" onClick={() => { setLibraryError(''); setCreateLibrary(true) }}><Plus size={14} />New library</button><button className="icon" aria-label="Library settings" onClick={() => navigate('library')}><Settings size={16} /></button></div>
      <nav>{([['photos', Images, 'Photos'], ['albums', Folder, 'Albums'], ['favorites', Heart, 'Favorites'], ['archive', Archive, 'Archive'], ['map', MapPin, 'Map']] as const).map(([v, Icon, label]) =>
        <button key={v} className={view === v && !albumID ? 'active' : ''} onClick={() => navigate(v)}><Icon size={19} />{label}</button>)}</nav>
      <div className="album-nav"><div className="section-label"><span>Albums</span><button className="icon" aria-label="Create album" onClick={() => setAlbumDialog('create')}><Plus size={17} /></button></div>
        {albums.map(a => <button key={a.id} className={albumID === a.id ? 'active' : ''} onClick={() => navigate('photos', a.id)}><Folder size={16} /><span>{a.name}</span><small>{a.count}</small></button>)}</div>
      <nav className="sidebar-bottom"><button className={view === 'trash' ? 'active' : ''} onClick={() => navigate('trash')}><Trash2 size={18} />Trash</button><button className={view === 'settings' ? 'active' : ''} onClick={() => navigate('settings')}><Settings size={18} />Settings</button>
        <div className="profile"><span>{user.name}</span><button className="icon" aria-label="Sign out" onClick={async () => { await api('/auth/logout', { method: 'POST' }).catch(() => {}); sessionStorage.removeItem('photos-token'); onLogout() }}><LogOut size={17} /></button></div></nav>
    </aside>
    <div className="workspace"><header className="topbar"><button className="icon mobile-menu" aria-label="Navigation" onClick={() => setMobileNav(!mobileNav)}><Menu /></button>
      <div className="search"><Search size={19} /><input aria-label="Search photos" placeholder={visualSearch ? 'Describe a photo' : 'Search filenames and descriptions'} maxLength={250} onChange={e => { const value = e.target.value; if (searchTimer.current) clearTimeout(searchTimer.current); searchTimer.current = setTimeout(() => setQuery(value), 350) }} /></div>
      <select aria-label="Search mode" disabled={!canVisualSearch} value={visualSearch ? 'visual' : 'metadata'} onChange={e => setSearchMode(e.target.value as 'metadata' | 'visual')}><option value="metadata">Filename / description</option><option value="visual">Visual search</option></select>
      <button className="secondary" disabled={busy || !library || libraryState !== 'active'} onClick={() => fileInput.current?.click()}><Upload size={17} /><span>Upload</span></button>
      <input ref={fileInput} hidden type="file" multiple accept="image/*,video/*,.heic,.heif" onChange={e => void upload(e.target.files)} /></header>
      <main className="main"><div className="page-heading"><div><h1>{title}</h1>{albumID && currentAlbum?.description && <p className="album-description">{currentAlbum.description}</p>}</div>
        <div className="heading-actions">{albumID && <button className="secondary" onClick={() => setAlbumDialog('edit')}><MoreHorizontal size={18} />Album settings</button>}
          {view === 'albums' && <button className="primary" onClick={() => setAlbumDialog('create')}><Plus size={17} />Create album</button>}
          {!['settings', 'albums', 'map', 'library'].includes(view) && <><button className="icon" aria-label="Filters" aria-pressed={advanced} onClick={() => setAdvanced(!advanced)}><SlidersHorizontal size={19} /></button><select aria-label="Grid size" value={density} onChange={e => setDensity(Number(e.target.value))}><option value={150}>Small</option><option value={220}>Medium</option><option value={320}>Large</option></select></>}</div></div>
        {error && <div className="banner error" role="alert">{error}<button className="icon" aria-label="Dismiss error" onClick={() => setError('')}><X size={16} /></button></div>}
        {notice && <div className="banner" role="status">{notice}<button className="icon" aria-label="Dismiss notification" onClick={() => setNotice('')}><X size={16} /></button></div>}
        {libraryState !== 'active' && <p className="banner" role="status">Library {libraryState === 'deleting' ? 'Deleting' : 'Transferring'} — uploads and changes are disabled. Open Library settings for progress and recovery.</p>}
        {view === 'trash' && <><p className="banner trash-notice">{retentionNotice}</p><LibraryDeletion library={library} onUpdated={refreshLibraries} trash /></>}
        {visualSearch && <p className="note" role="status">{query.trim() ? 'Up to 100 indexed photos, ranked by visual similarity within your filters. Nearest matches may not contain the requested subject.' : 'Describe what you want to find. Enable indexing for this library in Settings → Processing and Imports.'}</p>}
        {!library && view !== 'settings' ? <div className="empty">No libraries. Create a new library to get started.</div> : view === 'library' ? <LibrarySettings library={library} onUpdated={refreshLibraries} onError={setError} /> : view === 'settings' ? <SettingsPanel library={library} admin={user.admin} onError={setError} /> : view === 'map' ? <MapView library={library} onOpen={async id => { try { setViewer(await api<Asset>(`/assets/${id}`)) } catch (e) { setError((e as Error).message) } }} /> :
          view === 'albums' ? <div className="album-grid">{albums.map(a => <button className="album-card" key={a.id} onClick={() => navigate('photos', a.id)}><div className="album-cover">{a.cover_asset_id ? <MediaImage asset={{ id: a.cover_asset_id, version: a.cover_version || 1, name: a.name }} /> : <Folder size={44} strokeWidth={1} />}</div><h2>{a.name}</h2><span>{a.count} photos and videos</span></button>)}
            {albums.length === 0 && <div className="empty">No albums</div>}</div> :
            <><div className="filters"><select aria-label="Media type" value={media} onChange={e => setMedia(e.target.value)}><option value="">All media</option><option value="photo">Photos</option><option value="video">Videos</option><option value="live">Live Photos</option></select>
              {!albumID && !visualSearch && <select aria-label="Sort order" value={sort} onChange={e => setSort(e.target.value)}><option value="newest">Newest first</option><option value="oldest">Oldest first</option><option value="name">Filename</option></select>}
              {view === 'trash' && <div className="trash-date-toggle" role="group" aria-label="Group Trash by">
                <button aria-pressed={trashDateBasis === 'deleted'} onClick={() => setTrashDateBasis('deleted')}>Deleted date</button>
                <button aria-pressed={trashDateBasis === 'capture'} onClick={() => setTrashDateBasis('capture')}>Capture date</button>
              </div>}
              <label className="checkbox"><input type="checkbox" checked={unassigned} onChange={e => setUnassigned(e.target.checked)} />Not in an album</label>
              <span className="count">{total.toLocaleString()} items</span></div>
              {advanced && <div className="advanced-filters"><label>{view === 'trash' && trashDateBasis === 'deleted' ? 'Deleted from' : 'From'}<input type="date" value={from} onChange={e => setFrom(e.target.value)} /></label><label>{view === 'trash' && trashDateBasis === 'deleted' ? 'Deleted to' : 'To'}<input type="date" value={to} onChange={e => setTo(e.target.value)} /></label>
                <label>Minimum rating<select value={rating} onChange={e => setRating(Number(e.target.value))}><option value={0}>Any</option>{[1, 2, 3, 4, 5].map(n => <option value={n} key={n}>{n} stars</option>)}</select></label><label>Tag<select value={tag} onChange={e => setTag(e.target.value)}><option value="">Any</option>{tags.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label></div>}
              {selectionMode && <div className="selection-toolbar"><button className="icon" aria-label="Clear selection" onClick={clearSelection}><X size={18} /></button><strong>{selectionCount.toLocaleString()} selected</strong>
                {!allMatching && !visualSearch && <button className="text-button" onClick={() => { setAllMatching(true); setExcluded(new Set()) }}>Select all {total.toLocaleString()} matching</button>}
                <div className="bulk-actions"><button disabled={busy} onClick={() => setAlbumDialog('add')}><Folder size={16} />Add to album</button>
                  {albumID && <button disabled={busy} onClick={() => void act('remove_from_album', { album_id: albumID }).catch(() => {})}>Remove from album</button>}
                  <button disabled={busy} title="Favorite selection" onClick={() => void act('favorite', { value: view !== 'favorites' }).catch(() => {})}><Heart size={17} />{view === 'favorites' ? 'Unfavorite' : 'Favorite'}</button>
                  <button disabled={busy} onClick={() => void act('archive', { value: view !== 'archive' }).catch(() => {})}><Archive size={17} />{view === 'archive' ? 'Unarchive' : 'Archive'}</button>
                  <button disabled={busy} onClick={() => setTagDialog(true)}><TagIcon size={16} />Tag</button>
                  <button disabled={busy} onClick={() => void exportPhotos()}><Download size={17} />Download ZIP</button>
                  <button disabled={busy} className="danger" onClick={() => { if (view === 'trash' || confirm(`Move ${selectionCount} items to Trash? Indexed files will move to their source's trash directory; managed uploads use 30-day retention.`)) void act(view === 'trash' ? 'restore' : 'trash').catch(() => {}) }}><Trash2 size={17} />{view === 'trash' ? 'Restore' : 'Trash'}</button></div></div>}
              {busy && <p className="loading" role="status">Working…</p>}
              {!loading && !assets.length ? <div className="empty">{view === 'trash' ? 'Trash is empty' : 'No matching photos or videos'}</div> :
                <Gallery assets={assets} density={density} ranked={visualSearch} buckets={visualSearch || filter.sort === 'name' ? [] : buckets} jumpVersion={jumpVersion} dateBasis={view === 'trash' ? trashDateBasis : 'capture'}
                  onJump={date => { clearSelection(); void load(filter.sort === 'oldest' ? date : `${date}~`, true) }}
                  selected={isSelected} onToggle={toggle} onOpen={(index, e) => { if (selectionMode || e.shiftKey || e.metaKey || e.ctrlKey) toggle(index, e.shiftKey); else setViewer(assets[index]) }}
                  onFavorite={asset => void act('favorite', { value: !asset.favorite }, { ids: [asset.id] }).catch(() => {})} onDay={day => {
                    if (from === day && to === day) { setAllMatching(true); setExcluded(new Set()); return }
                    selectDate.current = day; setFrom(day); setTo(day); setAdvanced(true)
                  }} />}
              {loading && <p className="loading">Loading…</p>}{cursor && !loading && <button className="secondary load-more" onClick={() => void load(cursor)}>Load more</button>}</>}
      </main></div>
    {createLibrary && <Modal title="Create library" onClose={() => setCreateLibrary(false)}><form onSubmit={async e => {
      e.preventDefault(); setLibraryBusy(true); setLibraryError('')
      try {
        const result = await api<{ id: string }>('/libraries', { method: 'POST', body: JSON.stringify({ name: new FormData(e.currentTarget).get('name') }) })
        await api<Library[]>('/libraries').then(setLibraries)
        setLibrary(result.id); setCreateLibrary(false); navigate('library', result.id)
      } catch (e) { setLibraryError((e as Error).message) } finally { setLibraryBusy(false) }
    }}><label>Library name<input name="name" required maxLength={200} /></label><p className="note">The new library is private until you add members. Source folders can be configured next.</p>
      {libraryError && <p role="alert" className="error">{libraryError}</p>}<button className="primary" disabled={libraryBusy}>{libraryBusy ? 'Creating…' : 'Create library'}</button>
    </form></Modal>}
    {viewer && <Viewer asset={viewer} albums={albums} onClose={() => setViewer(null)} onChanged={() => { setViewer(null); setRefresh(n => n + 1) }} onError={setError}
      onPrevious={assets.findIndex(a => a.id === viewer.id) > 0 ? () => setViewer(assets[assets.findIndex(a => a.id === viewer.id) - 1]) : undefined}
      onNext={assets.findIndex(a => a.id === viewer.id) >= 0 && assets.findIndex(a => a.id === viewer.id) < assets.length - 1 ? () => setViewer(assets[assets.findIndex(a => a.id === viewer.id) + 1]) : undefined} />}
    {albumDialog && <AlbumDialog mode={albumDialog} album={currentAlbum} albums={albums} library={library} count={selectionCount} selection={selection}
      onClose={() => setAlbumDialog(null)} onDone={id => { setAlbumDialog(null); clearSelection(); setRefresh(n => n + 1); if (id) navigate('photos', id) }} onError={setError} />}
    {tagDialog && <Modal title="Tag selection" onClose={() => setTagDialog(false)}><form onSubmit={async e => {
      e.preventDefault(); const form = new FormData(e.currentTarget)
      try {
        const id = form.get('tag') || (await api<{ id: string }>('/tags', { method: 'POST', body: JSON.stringify({ library_id: library, name: form.get('name') }) })).id
        await act('tag', { tag_id: id }); setTagDialog(false)
      } catch (error) { setError((error as Error).message) }
    }}><label>Existing tag<select name="tag"><option value="">Create a tag</option>{tags.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label><label>New tag name<input name="name" /></label><button className="primary" disabled={busy}>Apply</button></form></Modal>}
  </div>
}
function dateOf(asset: Asset, basis: 'capture' | 'deleted' = 'capture') { return basis === 'deleted' && asset.deleted_at !== null ? new Date(asset.deleted_at * 1000).toISOString().slice(0, 10) : asset.captured_at?.slice(0, 10) || new Date(asset.created_at * 1000).toISOString().slice(0, 10) }
function Gallery({ assets, density, buckets, ranked = false, jumpVersion, dateBasis, onJump, selected, onToggle, onOpen, onFavorite, onDay }: { assets: Asset[]; density: number; buckets: DateBucket[]; ranked?: boolean; jumpVersion: number; dateBasis: 'capture' | 'deleted'; onJump: (date: string) => void; selected: (a: Asset) => boolean; onToggle: (n: number, range?: boolean) => void; onOpen: (n: number, e: React.MouseEvent) => void; onFavorite: (a: Asset) => void; onDay: (date: string) => void }) {
  const parent = useRef<HTMLDivElement>(null), [width, setWidth] = useState(900)
  useGalleryMarginScroll(parent)
  const [height, setHeight] = useState(0)
  const [visibleDate, setVisibleDate] = useState('')
  useEffect(() => {
    const observer = new ResizeObserver(entries => { setWidth(entries[0].contentRect.width); setHeight(entries[0].contentRect.height) })
    if (parent.current) observer.observe(parent.current)
    return () => observer.disconnect()
  }, [])
  const columns = Math.max(2, Math.floor(width / density)), size = (width - (columns - 1) * 8) / columns
  const rows = useMemo(() => {
    const result: ({ date: string } | { indices: number[] })[] = []
    let indices: number[] = [], last = ''
    assets.forEach((asset, index) => {
      const date = dateOf(asset, dateBasis)
      if (!ranked && date !== last) { if (indices.length) result.push({ indices }); indices = []; result.push({ date }); last = date }
      indices.push(index)
      if (indices.length === columns) { result.push({ indices }); indices = [] }
    })
    if (indices.length) result.push({ indices })
    return result
  }, [assets, columns, dateBasis, ranked])
  // Let the final date heading reach the top without scrolling its photos away.
  const lastDateIndex = rows.reduce((last, row, index) => 'date' in row ? index : last, 0)
  const lastDateHeight = 48 + (rows.length - lastDateIndex - 1) * (size + 8)
  // A pixel of slack avoids fractional row heights leaving the preceding date active.
  const trailingSpace = buckets.length && rows.length ? Math.max(0, height - lastDateHeight + 1) : 0
  const virtual = useVirtualizer({ count: rows.length, getScrollElement: () => parent.current, estimateSize: index => 'date' in rows[index] ? 48 : size + 8, paddingEnd: trailingSpace, overscan: 3 })
  useEffect(() => virtual.measure(), [size, rows])
  useEffect(() => { virtual.scrollToOffset(0); setVisibleDate(assets[0] ? dateOf(assets[0], dateBasis) : '') }, [jumpVersion, dateBasis])
  function updateDate() {
    // Scroll events can arrive before the rendered virtual range updates.
    // Look up the actual offset rather than searching the previous visible rows.
    const first = virtual.getVirtualItemForOffset(parent.current?.scrollTop || 0)
    if (!first) return
    for (let n = first.index; n >= 0; n--) {
      const item = rows[n]
      if ('date' in item) { setVisibleDate(item.date); break }
    }
  }
  return <div className={`gallery-layout ${buckets.length ? 'with-dates' : ''}`}><div ref={parent} className="gallery-scroll" data-testid="gallery" onScroll={updateDate}><div style={{ height: virtual.getTotalSize(), position: 'relative' }}>
    {virtual.getVirtualItems().map(row => { const item = rows[row.index]; return <div key={row.key} style={{ position: 'absolute', width: '100%', transform: `translateY(${row.start}px)` }}>
      {'date' in item ? <div className="date-heading"><button className="icon" aria-label={`Select ${item.date}`} onClick={() => onDay(item.date)}><CheckSquare size={17} /></button><h2>{dateBasis === 'deleted' ? 'Deleted ' : ''}{new Date(`${item.date}T12:00:00`).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' })}</h2></div> :
        <div className="gallery-row" style={{ gridTemplateColumns: `repeat(${columns},1fr)`, height: size }}>{item.indices.map(index => { const a = assets[index]; return <div className={`photo-card ${selected(a) ? 'selected' : ''}`} key={a.id}>
          <button className="photo-open" aria-label={`Open ${a.name}`} onClick={e => onOpen(index, e)}><MediaImage asset={a} />{a.media_type !== 'photo' && <span className="media-badge">{a.media_type === 'live' ? 'LIVE' : 'VIDEO'}</span>}</button>
          <button className={`select-photo ${selected(a) ? 'checked' : ''}`} aria-label={`${selected(a) ? 'Deselect' : 'Select'} ${a.name}`} aria-pressed={selected(a)} onClick={e => onToggle(index, e.shiftKey)}>{selected(a) ? <Check size={16} /> : <span />}</button>
          <button className={`favorite ${a.favorite ? 'is-favorite' : ''}`} aria-label={`${a.favorite ? 'Unfavorite' : 'Favorite'} ${a.name}`} onClick={() => onFavorite(a)}><Heart size={16} fill={a.favorite ? 'currentColor' : 'none'} /></button>
        </div> })}</div>}
    </div> })}</div></div>{buckets.length > 0 && <DateScrubber buckets={buckets} current={visibleDate || (assets[0] ? dateOf(assets[0], dateBasis) : '')} onJump={onJump} />}</div>
}
function AlbumDialog({ mode, album, albums, library, count, selection, onClose, onDone, onError }: { mode: 'create' | 'add' | 'edit'; album?: Album; albums: Album[]; library: string; count: number; selection: Selection; onClose: () => void; onDone: (id?: string) => void; onError: (error: string) => void }) {
  const [busy, setBusy] = useState(false), [existing, setExisting] = useState(mode === 'add' ? albums[0]?.id || '' : ''), [error, setError] = useState('')
  return <Modal title={mode === 'edit' ? 'Album settings' : mode === 'add' ? `Add ${count} items to album` : 'Create album'} onClose={onClose}><form onSubmit={async e => {
    e.preventDefault(); setBusy(true); setError(''); const data = Object.fromEntries(new FormData(e.currentTarget))
    try {
      let id = existing
      if (mode === 'edit' && album) { await api(`/albums/${album.id}`, { method: 'PATCH', body: JSON.stringify(data) }); onDone(); return }
      if (!id) id = (await api<{ id: string }>('/albums', { method: 'POST', body: JSON.stringify({ name: data.name, description: data.description, library_id: library }) })).id
      if (mode === 'add' || count) await api('/assets/bulk', { method: 'POST', body: JSON.stringify({ selection, action: 'add_to_album', album_id: id }) })
      onDone(id)
    } catch (error) { setError((error as Error).message) } finally { setBusy(false) }
  }}>
    {mode === 'add' && <label>Album<select value={existing} onChange={e => setExisting(e.target.value)}><option value="">Create new album</option>{albums.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>}
    {(!existing || mode === 'edit') && <><label>Album name<input name="name" defaultValue={album?.name || ''} required maxLength={200} /></label><label>Description<textarea name="description" defaultValue={album?.description || ''} /></label></>}
    {mode === 'edit' && <label>Sort order<select name="sort_order" defaultValue={album?.sort_order || 'newest'}><option value="newest">Newest first</option><option value="oldest">Oldest first</option><option value="name">Filename</option></select></label>}
    {error && <p className="error" role="alert">{error}</p>}<div className="dialog-actions">{mode === 'edit' && album && <button className="danger secondary" type="button" disabled={busy} onClick={async () => {
      if (!confirm('Delete this album? Photos and videos will not be deleted.')) return
      try { await api(`/albums/${album.id}`, { method: 'DELETE' }); onDone(); window.location.hash = 'albums' } catch (e) { onError((e as Error).message) }
    }}>Delete album</button>}<button className="primary" disabled={busy}>{busy ? 'Saving…' : mode === 'add' ? 'Add to album' : 'Save'}</button></div>
  </form></Modal>
}
createRoot(document.getElementById('root')!).render(<App />)
