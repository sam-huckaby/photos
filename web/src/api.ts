export type Asset = {
  id: string; library_id: string; name: string; media_type: 'photo' | 'video' | 'live';
  captured_at: string | null; favorite: boolean; version: number; deleted_at: number | null;
  updated_at: number;
  created_at: number; archived: boolean; description: string; rating: number;
  latitude: number | null; longitude: number | null; width: number | null; height: number | null;
  storage_type: 'managed' | 'indexed'; file_state: string;
  similarity?: number;
}
export type Library = { id: string; name: string; owner?: boolean; state?: 'active' | 'transferring' | 'deleting' | 'removed' }
export type Album = Library & { library_id: string; count: number; description: string; cover_asset_id: string | null; cover_version: number | null; sort_order: string }
export type Filter = { library_id?: string; album_id?: string; q?: string; media_type?: string; favorite?: boolean; archived?: boolean; include_archived?: boolean; trash?: boolean; unassigned?: boolean; from?: string; to?: string; min_rating?: number; tag_id?: string; sort?: string; date_basis?: 'capture' | 'deleted' }
export type Selection = { ids: string[] } | { filter: Filter; exclude_ids: string[] }
export type Tag = { id: string; name: string }
export type Page = { items: Asset[]; next_cursor: string | null }

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}
export function token() { return sessionStorage.getItem('photos-token') || '' }
export async function api<T>(path: string, options: RequestInit = {}, attempt = 0): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    ...options,
    headers: { ...(token() ? { Authorization: `Bearer ${token()}` } : {}),
      ...(typeof options.body === 'string' ? { 'Content-Type': 'application/json' } : {}), ...options.headers },
  })
  if (!response.ok) {
    const data = await response.json().catch(() => ({ error: response.statusText }))
    if ([429, 503].includes(response.status) && attempt < 3) {
      await new Promise(resolve => setTimeout(resolve, 250 * 2 ** attempt))
      return api<T>(path, options, attempt + 1)
    }
    if (response.status === 401 && !path.startsWith('/auth/')) {
      sessionStorage.removeItem('photos-token')
      window.dispatchEvent(new Event('photos-logout'))
    }
    throw new ApiError(response.status, data.error || 'Request failed')
  }
  return response.status === 204 ? undefined as T : response.json()
}
export async function ticket(asset_id: string, kind: string) {
  return (await api<{ url: string }>('/media-tickets', {
    method: 'POST', body: JSON.stringify({ asset_id, kind }),
  })).url
}
export function bytes(value: number) {
  if (!Number.isFinite(value)) return 'Unavailable'
  if (value < 1024) return `${value} B`
  const units = ['KiB', 'MiB', 'GiB', 'TiB']
  let size = value / 1024, i = 0
  while (size >= 1024 && i < units.length - 1) { size /= 1024; i++ }
  return `${size.toFixed(1)} ${units[i]}`
}
