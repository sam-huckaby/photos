import { createSHA256 } from 'hash-wasm'
import { api } from './api'

type Upload = { id: string; name: string; size: number; offset: number; status?: string }
export async function uploadFile(file: File, library: string, progress: (value: string) => void) {
  progress(`Checking ${file.name}`)
  const hasher = await createSHA256()
  hasher.init()
  for (let offset = 0; offset < file.size; offset += 1024 * 1024) {
    hasher.update(new Uint8Array(await file.slice(offset, offset + 1024 * 1024).arrayBuffer()))
  }
  const sha256 = hasher.digest()
  const key = `photos-upload:${library}:${sha256}`
  let session: { id: string; version: number; uploads: Upload[] }
  const saved = localStorage.getItem(key)
  if (saved) session = JSON.parse(saved)
  else {
    const video = file.type.startsWith('video/') || /\.(mp4|mov|webm|m4v)$/i.test(file.name)
    session = await api('/assets', { method: 'POST', body: JSON.stringify({
      library_id: library, name: file.name, media_type: video ? 'video' : 'photo',
      resources: [{ name: file.name, role: video ? 'video' : 'still',
        mime: file.type || (video ? 'video/mp4' : /\.heic$/i.test(file.name) ? 'image/heic' : 'application/octet-stream'),
        size: file.size, sha256 }],
    }) })
    localStorage.setItem(key, JSON.stringify(session))
  }
  const upload = session.uploads[0]
  const state = await api<{ offset: number; status: string }>(`/uploads/${upload.id}`)
  if (state.status !== 'verified') {
    for (let offset = state.offset; offset < file.size;) {
      const chunk = file.slice(offset, offset + 4 * 1024 * 1024)
      const response = await api<{ offset: number }>(`/uploads/${upload.id}`, {
        method: 'PATCH', headers: { 'Upload-Offset': String(offset), 'Content-Type': 'application/octet-stream' }, body: chunk,
      })
      offset = response.offset
      progress(`${file.name} · ${Math.round(offset / file.size * 100)}%`)
    }
    await api(`/uploads/${upload.id}/complete`, { method: 'POST' })
  }
  await api(`/assets/${session.id}/finalize`, { method: 'POST', body: JSON.stringify({ version: session.version }) })
  localStorage.removeItem(key)
}
