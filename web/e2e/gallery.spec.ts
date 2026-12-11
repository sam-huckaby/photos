import { test, expect } from '@playwright/test'
import { readFile, access } from 'node:fs/promises'
const account = { email: 'e2e@photos.local', password: 'local-only-e2e-password' }
const tilePng = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aD1sAAAAASUVORK5CYII=', 'base64')
test.beforeEach(async ({ page }) => {
  // Never send automated browsing/zoom traffic to the public tile provider.
  await page.route('https://tile.openstreetmap.org/**', route => route.fulfill({ contentType: 'image/png', body: tilePng }))
  await page.goto('/')
  await page.getByLabel('Email', { exact: true }).fill(account.email)
  await page.getByLabel('Password', { exact: true }).fill(account.password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Photos', exact: true })).toBeVisible()
  await expect(page.locator('.count')).toHaveText('37 items')
})
test('gallery, media filters, metadata, and no marketing filler', async ({ page }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  await expect.poll(async () => {
    const response = await page.request.get('/api/v1/status', { headers: { Authorization: `Bearer ${token}` } })
    const status = await response.json()
    return status.jobs.filter((j: { status: string }) => ['pending', 'running'].includes(j.status)).length
  }, { timeout: 120000 }).toBe(0)
  await page.reload()
  await page.getByRole('combobox', { name: 'Media type' }).selectOption('photo')
  await expect(page.locator('.count')).toHaveText('32 items')
  const open = page.locator('.photo-open').first()
  await expect.poll(() => open.locator('img').evaluateAll(images => images.some(img => (img as HTMLImageElement).naturalWidth > 0))).toBe(true)
  await open.click()
  await page.getByRole('button', { name: 'Show details' }).click()
  await expect(page.getByRole('heading', { name: 'Original resources' })).toBeVisible()
  await expect(page.getByText('Independent backup not verified')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByRole('combobox', { name: 'Media type' }).selectOption('video')
  await expect(page.locator('.count')).toHaveText('5 items')
  await page.getByRole('combobox', { name: 'Media type' }).selectOption('')
  await expect(page.locator('.count')).toHaveText('37 items')
  await expect(page.locator('.photo-card').first()).toBeVisible()
  await expect(page.getByText('THE EVERYDAY & THE EXTRAORDINARY', { exact: true })).toHaveCount(0)
  await expect(page.locator('body')).not.toContainText('The big adventures')
  await page.screenshot({ path: '../data/screenshots/prototype-gallery.png', fullPage: true })
})
test('visual search is explicit and shows configuration guidance when disabled', async ({ page }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const library = await page.getByLabel('Library', { exact: true }).inputValue()
  const status = await (await page.request.get(`/api/v1/libraries/${library}/visual`, { headers: { Authorization: `Bearer ${token}` } })).json()
  expect(status.enabled).toBe(false)
  await page.getByLabel('Search mode').selectOption('visual')
  await expect(page.getByText('Describe what you want to find.', { exact: false })).toBeVisible()
  await expect(page.locator('.photo-open')).toHaveCount(0)
  await page.getByLabel('Search photos', { exact: true }).fill('a horse')
  await expect(page.getByRole('alert')).toContainText(status.available ? 'Enable visual search for this library' : 'Visual search is disabled on this server')
  await page.getByLabel('Search photos', { exact: true }).fill('')
  await page.getByLabel('Search mode').selectOption('metadata')
  await expect(page.locator('.count')).toHaveText('37 items')
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await page.getByRole('tab', { name: 'Processing and Imports' }).click()
  const panel = page.getByRole('region', { name: 'Visual search indexing' })
  await expect(panel.getByRole('heading', { name: 'Visual search', exact: true })).toBeVisible()
  if (!status.available) await expect(panel.getByRole('button', { name: 'Enable visual search and index photos' })).toBeDisabled()
})
test('actual visual indexing persists beyond the browser and ranks without date grouping', async ({ page, browser }) => {
  test.skip(!process.env.PHOTOS_VISUAL_MODEL, 'Requires the actual local offline CLIP artifact/runtime')
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const headers = { Authorization: `Bearer ${token}` }
  const library = await page.getByLabel('Library', { exact: true }).inputValue()
  const control = (action: string) => page.request.post(`/api/v1/libraries/${library}/visual`, { headers, data: { action } })
  await expect.poll(async () => (await (await page.request.get('/api/v1/status', { headers })).json()).jobs.filter((j: { status: string }) => ['pending', 'running'].includes(j.status)).length, { timeout: 120000 }).toBe(0)
  try {
    // A separate window starts the durable job and closes immediately.
    const other = await browser.newContext()
    await other.addInitScript(value => sessionStorage.setItem('photos-token', value!), token)
    const tab = await other.newPage()
    await tab.route('https://tile.openstreetmap.org/**', route => route.fulfill({ contentType: 'image/png', body: tilePng }))
    await tab.goto('/#settings')
    await tab.getByRole('tab', { name: 'Processing and Imports' }).click()
    await tab.getByRole('button', { name: 'Enable visual search and index photos' }).click()
    const confirmation = tab.getByRole('dialog', { name: 'Enable visual search?' })
    await expect(confirmation).toContainText('continues after you close the browser')
    const enableRequests: string[] = []
    tab.on('request', request => {
      if (request.method() === 'POST' && request.url().endsWith(`/libraries/${library}/visual`)) enableRequests.push(request.postData() || '')
    })
    for (const dismiss of ['cancel', 'escape', 'close']) {
      if (dismiss === 'cancel') await confirmation.getByRole('button', { name: 'Cancel', exact: true }).click()
      else if (dismiss === 'escape') await tab.keyboard.press('Escape')
      else await confirmation.getByRole('button', { name: 'Close dialog' }).click()
      await expect(confirmation).toHaveCount(0)
      const status = await (await page.request.get(`/api/v1/libraries/${library}/visual`, { headers })).json()
      expect(status.enabled).toBe(false)
      expect(status.pending).toBe(0)
      expect(enableRequests).toHaveLength(0)
      await tab.getByRole('button', { name: 'Enable visual search and index photos' }).click()
    }
    await expect(confirmation.getByRole('button', { name: 'Cancel', exact: true })).toBeFocused()
    await confirmation.getByRole('button', { name: 'Enable and start indexing' }).click()
    await expect(tab.getByRole('button', { name: 'Pause visual indexing' })).toBeVisible()
    expect(enableRequests).toHaveLength(1)
    await other.close()
    await expect.poll(async () => {
      const status = await (await page.request.get(`/api/v1/libraries/${library}/visual`, { headers })).json()
      expect(status.failed).toBe(0)
      return status.indexed
    }, { timeout: 120000 }).toBe(32)
    await page.getByLabel('Search mode').selectOption('visual')
    const responseReady = page.waitForResponse(response => response.url().endsWith('/visual/search') && response.status() === 200)
    await page.getByLabel('Search photos', { exact: true }).fill('a water bottle')
    const result = await responseReady
    const found = await result.json()
    expect(found.items).toHaveLength(32)
    expect(found.items.every((a: { media_type: string }) => a.media_type === 'photo')).toBe(true)
    await expect(page.locator('.photo-open').first()).toHaveAttribute('aria-label', `Open ${found.items[0].name}`)
    await expect(page.locator('.date-heading')).toHaveCount(0)
    await expect(page.getByRole('combobox', { name: 'Sort order' })).toHaveCount(0)
    await page.locator('.select-photo').first().click()
    await expect(page.getByRole('button', { name: /^Select all .* matching$/ })).toHaveCount(0)
    await page.getByRole('button', { name: 'Clear selection' }).click()
    await control('pause')
    expect((await page.request.post('/api/v1/visual/search', { headers, data: { query: 'a beach', filter: { library_id: library } } })).ok()).toBe(true)
  } finally {
    await control('disable')
  }
})
test('multi-select, album creation, rename, cover, remove and delete', async ({ page }) => {
  await page.locator('.select-photo').nth(0).click()
  await page.locator('.select-photo').nth(1).click()
  await page.locator('.select-photo').nth(2).click()
  await expect(page.locator('.selection-toolbar')).toContainText('3 selected')
  await page.getByRole('button', { name: 'Add to album', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Album name', { exact: true }).fill('Browser collection')
  await dialog.getByRole('button', { name: 'Add to album', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Browser collection', exact: true })).toBeVisible()
  await expect(page.locator('.count')).toHaveText('3 items')
  await page.getByRole('button', { name: 'Album settings' }).click()
  await dialog.getByLabel('Album name').fill('Renamed collection')
  await dialog.getByLabel('Description').fill('A browser test album')
  await dialog.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Renamed collection', exact: true })).toBeVisible()
  await page.locator('.photo-open').first().click()
  await page.getByRole('button', { name: 'Show details' }).click()
  await page.getByLabel('Set as album cover').selectOption({ label: 'Renamed collection' })
  await expect(page.locator('.viewer')).toHaveCount(0)
  await page.locator('.select-photo').first().click()
  await page.getByRole('button', { name: 'Remove from album', exact: true }).click()
  await expect(page.locator('.count')).toHaveText('2 items')
  await page.getByRole('button', { name: 'Album settings' }).click()
  page.once('dialog', d => d.accept())
  await dialog.getByRole('button', { name: 'Delete album' }).click()
  await expect(page.getByRole('heading', { name: 'Albums', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Photos', exact: true }).click()
  await expect(page.locator('.count')).toHaveText('37 items')
  await page.getByLabel('Not in an album').check()
  await expect(page.locator('.count')).toHaveText('37 items')
})
test('full-filter selection, favorite, archive, trash, and restore', async ({ page }) => {
  await page.locator('.select-photo').first().click()
  await page.getByRole('button', { name: 'Select all 37 matching' }).click()
  await expect(page.locator('.selection-toolbar')).toContainText('37 selected')
  await page.getByRole('button', { name: 'Clear selection' }).click()
  await page.locator('.select-photo').first().click()
  await page.locator('.bulk-actions').getByRole('button', { name: 'Favorite', exact: true }).click()
  await page.getByRole('button', { name: 'Favorites', exact: true }).click()
  await expect(page.locator('.count')).toHaveText('1 items')
  await page.locator('.select-photo').first().click()
  await page.locator('.bulk-actions').getByRole('button', { name: 'Archive', exact: true }).click()
  await page.locator('.sidebar').getByRole('button', { name: 'Archive', exact: true }).click()
  await expect(page.locator('.count')).toHaveText('1 items')
  await page.locator('.select-photo').first().click()
  await page.getByRole('button', { name: 'Unarchive', exact: true }).click()
  await expect(page.locator('.count')).toHaveText('0 items')
  await page.getByRole('button', { name: 'Favorites', exact: true }).click()
  await page.locator('.select-photo').first().click()
  await page.getByRole('button', { name: 'Unfavorite', exact: true }).click()
  await page.getByRole('button', { name: 'Photos', exact: true }).click()
  await page.locator('.select-photo').first().click()
  page.once('dialog', d => d.accept())
  await page.locator('.bulk-actions').getByRole('button', { name: 'Trash', exact: true }).click()
  await expect(page.locator('.count')).toHaveText('36 items')
  await page.locator('.sidebar').getByRole('button', { name: 'Trash', exact: true }).click()
  await page.locator('.select-photo').first().click()
  await page.getByRole('button', { name: 'Restore', exact: true }).click()
  await expect(page.locator('.count')).toHaveText('0 items')
})
test('web album, favorites and trash views explicitly include archived photos', async ({ page }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const headers = { Authorization: `Bearer ${token}` }
  const photo = (await (await page.request.get('/api/v1/assets?limit=1', { headers })).json()).items[0]
  const album = await (await page.request.post('/api/v1/albums', { headers, data: { library_id: photo.library_id, name: 'Archived album test' } })).json()
  await page.request.post(`/api/v1/albums/${album.id}/assets/${photo.id}`, { headers })
  await page.request.patch(`/api/v1/assets/${photo.id}`, { headers, data: { archived: true, favorite: true } })
  try {
    await page.goto(`/#album/${album.id}`)
    await page.reload() // Album setup happened through the API, outside the UI's album cache.
    await expect(page.getByRole('heading', { name: 'Archived album test', exact: true })).toBeVisible()
    await expect(page.locator('.count')).toHaveText('1 items')
    const external = await (await page.request.get(`/api/v1/assets?album_id=${album.id}`, { headers })).json()
    expect(external.items).toEqual([])
    await page.locator('.select-photo').first().click()
    page.once('dialog', dialog => dialog.accept())
    await page.locator('.bulk-actions').getByRole('button', { name: 'Trash', exact: true }).click()
    await expect(page.locator('.count')).toHaveText('0 items')
    await page.locator('.sidebar').getByRole('button', { name: 'Trash', exact: true }).click()
    await expect(page.locator('.count')).toHaveText('1 items')
    await page.locator('.select-photo').first().click()
    await page.getByRole('button', { name: 'Restore', exact: true }).click()
    await expect(page.locator('.count')).toHaveText('0 items')
    await page.getByRole('button', { name: 'Favorites', exact: true }).click()
    await expect(page.locator('.count')).toHaveText('1 items')
  } finally {
    await page.request.patch(`/api/v1/assets/${photo.id}`, { headers, data: { archived: false, favorite: false } })
    await page.request.delete(`/api/v1/albums/${album.id}`, { headers })
  }
})

test('Trash notice, date toggle, thumbnails, viewer preview and restore', async ({ page }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const headers = { Authorization: `Bearer ${token}` }
  const catalog = await (await page.request.get('/api/v1/assets?media_type=photo&limit=200', { headers })).json()
  const dated = catalog.items.filter((a: { captured_at: string | null }) => a.captured_at)
  const fixtures = [dated[0], dated.find((a: { captured_at: string }) => a.captured_at.slice(0, 10) !== dated[0].captured_at.slice(0, 10))]
  expect(fixtures.every(Boolean)).toBe(true)
  const dateLabel = (value: string) => new Date(`${value.slice(0, 10)}T12:00:00`).toLocaleDateString('en-US', { year: 'numeric', month: 'long', day: 'numeric' })
  try {
    for (const photo of fixtures) {
      await page.request.delete(`/api/v1/assets/${photo.id}`, { headers })
    }
    await page.locator('.sidebar').getByRole('button', { name: 'Trash', exact: true }).click()
    await expect(page.locator('.trash-notice')).toContainText('permanently deleted automatically after 30 days')
    await expect(page.locator('.trash-notice')).toContainText('until you explicitly empty indexed Trash')
    await expect(page.getByRole('button', { name: 'Deleted date', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await expect(page.locator('.count')).toHaveText('2 items')
    await expect(page.locator('.date-heading h2')).toHaveCount(1)
    await expect(page.locator('.date-heading h2')).toContainText('Deleted ')
    await expect.poll(() => page.locator('.photo-card img').evaluateAll(images => images.length === 2 && images.every(img => (img as HTMLImageElement).naturalWidth > 0)), { timeout: 60000 }).toBe(true)
    await page.getByRole('button', { name: 'Capture date', exact: true }).click()
    await expect(page.locator('.date-heading h2').first()).toHaveText(dateLabel(fixtures[0].captured_at))
    const slider = page.getByRole('slider', { name: 'Jump to date' })
    await slider.focus(); await page.keyboard.press('End')
    await expect(page.locator('.date-heading h2').first()).toHaveText(dateLabel(fixtures[1].captured_at))
    await page.getByRole('button', { name: 'Deleted date', exact: true }).click()
    await expect(page.locator('.count')).toHaveText('2 items')
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.getByRole('button', { name: 'Capture date', exact: true })).toBeVisible()
    await page.locator('.photo-open').first().click()
    await expect.poll(() => page.locator('.viewer-media img').evaluateAll(images => images.some(img => (img as HTMLImageElement).naturalWidth > 0)), { timeout: 60000 }).toBe(true)
    await expect(page.getByRole('button', { name: 'Download original', exact: true })).toHaveCount(0)
    const restore = page.locator('.viewer').getByRole('button', { name: 'Restore', exact: true })
    await expect(restore).toBeEnabled()
    await expect(restore).toHaveCSS('color', 'rgb(255, 255, 255)')
    await expect(restore).toHaveCSS('background-color', 'rgb(53, 102, 76)')
    await restore.click()
    await expect(page.locator('.viewer')).toHaveCount(0)
    await expect(page.locator('.count')).toHaveText('1 items')
    await page.locator('.select-photo').first().click()
    await page.getByRole('button', { name: 'Restore', exact: true }).click()
    await expect(page.locator('.count')).toHaveText('0 items')
    await expect(page.locator('.trash-notice')).toBeVisible()
  } finally {
    for (const photo of fixtures) {
      const state = await (await page.request.get(`/api/v1/assets/${photo.id}`, { headers })).json()
      if (state.deleted_at !== null) await page.request.post(`/api/v1/assets/${photo.id}/restore`, { headers })
    }
  }
})

test('location editing and automatic viewport browsing', async ({ page }) => {
  await page.locator('.photo-open').first().click()
  await page.getByRole('button', { name: 'Edit metadata' }).click()
  const dialog = page.getByRole('dialog', { name: 'Edit metadata' })
  await dialog.getByLabel('Latitude', { exact: true }).fill('0')
  await dialog.getByLabel('Longitude', { exact: true }).fill('0')
  await dialog.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.locator('.viewer')).toHaveCount(0)
  await page.getByRole('button', { name: 'Map', exact: true }).click()
  await expect(page.locator('.photo-map')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Photos in view' })).toBeVisible()
  await expect(page.locator('.viewport-photo').first()).toBeVisible()
  await expect(page.getByRole('checkbox', { name: 'Load OpenStreetMap tiles' })).toHaveCount(0)
  await expect(page.locator('.leaflet-tile-loaded').first()).toBeVisible()
  await page.screenshot({ path: '../data/screenshots/prototype-map.png', fullPage: true })
  await page.locator('.viewport-photo').first().click()
  await expect(page.locator('.viewer')).toBeVisible()
})

test('map list follows zoom and pan, paginates, and discards obsolete responses', async ({ page }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const catalog = await (await page.request.get('/api/v1/assets?limit=3', { headers: { Authorization: `Bearer ${token}` } })).json()
  const fixtures = catalog.items
  let phase = 'initial'
  const requests: URL[] = []
  let release!: () => void, started!: () => void
  const barrier = new Promise<void>(resolve => { release = resolve })
  const pending = new Promise<void>(resolve => { started = resolve })
  await page.route('**/api/v1/geo/clusters?*', route => route.fulfill({ json: { clusters: [], truncated: false } }))
  await page.route('**/api/v1/geo/assets?*', async route => {
    const url = new URL(route.request().url()), mode = phase
    requests.push(url)
    if (mode === 'stale') { started(); await barrier }
    const result = mode === 'initial'
      ? { items: url.searchParams.has('cursor') ? fixtures.slice(2) : fixtures.slice(0, 2), total: 3, next_cursor: url.searchParams.has('cursor') ? null : 'page2' }
      : mode === 'empty' ? { items: [], total: 0, next_cursor: null }
      : { items: [{ ...fixtures[0], name: mode === 'stale' ? 'Obsolete photo' : 'Current viewport photo' }], total: 1, next_cursor: null }
    await route.fulfill({ json: result }).catch(() => {})
  })
  await page.getByRole('button', { name: 'Map', exact: true }).click()
  const sidebar = page.getByRole('complementary', { name: 'Photos in view' })
  await expect(sidebar).toContainText('2 of 3 items')
  await sidebar.getByRole('button', { name: 'Load more photos' }).click()
  await expect(sidebar.locator('.viewport-photo')).toHaveCount(3)
  const initialWest = requests[0].searchParams.get('west')
  phase = 'zoom'
  await page.getByRole('button', { name: 'Zoom in', exact: true }).click()
  await expect(sidebar).toContainText('Current viewport photo')
  expect(requests.at(-1)!.searchParams.get('zoom')).toBe('3')
  expect(requests.at(-1)!.searchParams.has('cursor')).toBe(false)
  expect(requests.at(-1)!.searchParams.get('west')).not.toBe(initialWest)
  const zoomWest = requests.at(-1)!.searchParams.get('west')
  phase = 'stale'
  await page.locator('.photo-map').focus()
  await page.keyboard.press('ArrowRight')
  await pending
  expect(requests.at(-1)!.searchParams.get('west')).not.toBe(zoomWest)
  phase = 'empty'
  await page.keyboard.press('ArrowRight')
  await expect(sidebar).toContainText('No geotagged photos or videos in this area.')
  release()
  await expect(sidebar.locator('.viewport-photo')).toHaveCount(0)
  await expect(sidebar).not.toContainText('Obsolete photo')
})
test('mobile navigation and integration settings', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('textbox', { name: 'Search photos' }).fill('photo_img_2878')
  await expect(page.locator('.count')).toHaveText('1 items')
  await page.screenshot({ path: '../data/screenshots/prototype-mobile.png', fullPage: true })
  await page.getByRole('button', { name: 'Navigation', exact: true }).click()
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Storage', exact: true })).toBeVisible()
  await page.getByLabel('Token name').fill('Browser clock')
  await page.getByRole('button', { name: 'Create read-only token' }).click()
  await expect(page.getByText('Copy this token now. It will not be shown again.')).toBeVisible()
})

test('settings tabs separate general controls from processing and imports', async ({ page }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const status = await (await page.request.get('/api/v1/status', { headers: { Authorization: `Bearer ${token}` } })).json()
  let retried = false
  await page.route('**/api/v1/status', route => route.fulfill({ json: {
    ...status, imports: [{ id: 'tab-test-import', state: 'adopted', files: 12, adopted: 12 }],
    jobs: [{ id: 'tab-test-job', name: 'Test processing job', status: retried ? 'pending' : 'failed', error: retried ? null : 'Test processing error' }],
  } }))
  await page.route('**/api/v1/jobs/tab-test-job/retry', async route => { retried = true; await route.fulfill({ status: 204 }) })
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  const general = page.getByRole('tab', { name: 'General', exact: true })
  const processing = page.getByRole('tab', { name: 'Processing and Imports', exact: true })
  await expect(general).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('tabpanel', { name: 'General' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Storage', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'API tokens and devices' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Family accounts' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Refresh server status' })).toBeHidden()
  await page.getByLabel('Token name').fill('Keep this draft')
  await processing.click()
  await expect(processing).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('heading', { name: 'Storage', exact: true })).toBeHidden()
  await expect(page.getByText('Import tab-test')).toBeVisible()
  await expect(page.getByText('Test processing error')).toBeVisible()
  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(page.locator('.status-chip')).toHaveText('pending')
  await expect(page.getByText('Test processing error')).toHaveCount(0)
  await page.getByRole('button', { name: 'Refresh server status' }).click()
  await processing.focus(); await page.keyboard.press('Home')
  await expect(general).toBeFocused()
  await expect(page.getByLabel('Token name')).toHaveValue('Keep this draft')
  await page.keyboard.press('ArrowRight')
  await expect(processing).toBeFocused()
  await expect(page.getByRole('tabpanel', { name: 'Processing and Imports' })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(general).toBeVisible()
  await expect(processing).toBeVisible()
  await general.click()
  await expect(page.getByRole('heading', { name: 'Storage', exact: true })).toBeVisible()
})

test('trailing gallery space lets scrolling reach the final date at every viewport size', async ({ page }) => {
  const slider = page.getByRole('slider', { name: 'Jump to date' })
  const gallery = page.getByTestId('gallery')
  await expect(slider).toBeVisible()
  for (const viewport of [{ width: 1280, height: 720 }, { width: 390, height: 844 }, { width: 1280, height: 1000 }]) {
    await page.setViewportSize(viewport)
    await expect.poll(async () => {
      const layout = (await page.locator('.gallery-layout').boundingBox())!
      const images = (await gallery.boundingBox())!
      const dates = (await slider.boundingBox())!
      return dates.x >= images.x + images.width && Math.abs(images.x - layout.x) < 1.5
    }).toBe(true)
    await slider.hover()
    await expect(page.locator('.date-tooltip')).toHaveCSS('opacity', '1')
    const tooltip = (await page.locator('.date-tooltip').boundingBox())!
    const handle = (await page.locator('.date-handle').boundingBox())!
    expect(tooltip.x + tooltip.width).toBeLessThan(handle.x)
    await gallery.evaluate(element => element.scrollTo(0, 0))
    await expect.poll(() => slider.getAttribute('aria-valuenow')).toBe('0')
    await expect.poll(async () => {
      await gallery.evaluate(element => element.scrollTo(0, element.scrollHeight))
      return slider.getAttribute('aria-valuenow')
    }).toBe(await slider.getAttribute('aria-valuemax'))
    const space = await gallery.evaluate(element => {
      const rows = element.querySelectorAll('.gallery-row')
      const finalRow = rows[rows.length - 1]
      return finalRow ? element.getBoundingClientRect().bottom - finalRow.getBoundingClientRect().bottom : 0
    })
    expect(space).toBeGreaterThan(0)
  }
  await page.getByRole('combobox', { name: 'Sort order' }).selectOption('oldest')
  await expect(slider).toHaveAttribute('aria-valuenow', '0')
  await expect.poll(async () => {
    await gallery.evaluate(element => element.scrollTo(0, element.scrollHeight))
    return slider.getAttribute('aria-valuenow')
  }).toBe(await slider.getAttribute('aria-valuemax'))
})

test('wide side margins scroll the gallery without changing photo width or intercepting other panels', async ({ page }) => {
  await page.setViewportSize({ width: 3400, height: 1100 })
  const gallery = page.getByTestId('gallery')
  const workspace = (await page.locator('.workspace').boundingBox())!
  const main = (await page.locator('.main').boundingBox())!
  const bounds = (await gallery.boundingBox())!
  expect(main.width).toBeLessThan(workspace.width)
  const y = bounds.y + Math.min(200, bounds.height / 2)
  const margins = [(workspace.x + main.x) / 2, (main.x + main.width + workspace.x + workspace.width) / 2]
  for (const x of margins) {
    await gallery.evaluate(element => { element.scrollTop = 0; window.scrollTo(0, 0) })
    await page.mouse.move(x, y)
    await page.mouse.wheel(0, 300)
    await expect.poll(() => gallery.evaluate(element => element.scrollTop)).toBe(300)
    expect(await page.evaluate(() => window.scrollY)).toBe(0)
    expect((await gallery.boundingBox())!.width).toBe(bounds.width)
    await page.mouse.wheel(0, -150)
    await expect.poll(() => gallery.evaluate(element => element.scrollTop)).toBe(150)
  }
  // Wheel input directly over images remains native and must not be doubled.
  await gallery.evaluate(element => { element.scrollTop = 0 })
  await page.mouse.move(bounds.x + bounds.width / 2, y)
  await page.mouse.wheel(0, 200)
  await expect.poll(() => gallery.evaluate(element => element.scrollTop)).toBe(200)
  await page.mouse.move(100, y) // Sidebar is outside the gallery's workspace.
  await page.mouse.wheel(0, 200)
  await expect.poll(() => gallery.evaluate(element => element.scrollTop)).toBe(200)
  await gallery.evaluate(element => { element.scrollTop = 0; window.scrollTo(0, 0) })
  await page.locator('.photo-open').first().click()
  await expect(page.locator('.viewer')).toBeVisible()
  await page.mouse.move(margins[0], y)
  await page.mouse.wheel(0, 200)
  await expect.poll(() => gallery.evaluate(element => element.scrollTop)).toBe(0)
  await page.getByRole('button', { name: 'Close viewer', exact: true }).click()
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Storage', exact: true })).toBeVisible()
  await expect(gallery).toHaveCount(0)
})

test('date scrubber seeks unloaded dates without changing filters or total', async ({ page }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const headers = { Authorization: `Bearer ${token}` }
  const catalog = await (await page.request.get('/api/v1/assets?limit=200', { headers })).json()
  const photo = catalog.items.find((a: { media_type: string }) => a.media_type === 'photo')
  const originalDate = photo.captured_at
  await page.request.patch(`/api/v1/assets/${photo.id}`, { headers, data: { captured_at: '2001-01-02T12:00:00Z' } })
  try {
    // Force small pages to exercise seeking beyond the loaded results.
    await page.route('**/api/v1/assets?*', async route => {
      const url = new URL(route.request().url()); url.searchParams.set('limit', '2')
      await route.fulfill({ response: await route.fetch({ url: url.toString() }) })
    })
    await page.reload()
    await page.getByRole('combobox', { name: 'Media type' }).selectOption('photo')
    await expect(page.locator('.count')).toHaveText('32 items')
    const slider = page.getByRole('slider', { name: 'Jump to date' })
    await expect(slider).toBeVisible()
    await slider.focus(); await page.keyboard.press('End')
    await expect(page.locator('.date-heading h2').first()).toContainText('2001')
    await expect(page.locator('.count')).toHaveText('32 items')
    await expect(page.getByRole('combobox', { name: 'Media type' })).toHaveValue('photo')
    await expect(slider).toHaveAttribute('aria-valuetext', /January 2, 2001/)
    await slider.focus(); await page.keyboard.press('Home')
    await expect(page.locator('.date-heading h2').first()).not.toContainText('2001')
    const bounds = await slider.boundingBox()
    await page.mouse.move(bounds!.x + bounds!.width / 2, bounds!.y + 2)
    await page.mouse.down()
    await page.mouse.move(bounds!.x + bounds!.width / 2, bounds!.y + bounds!.height - 1, { steps: 8 })
    await page.mouse.up()
    await expect(page.locator('.date-heading h2').first()).toContainText('2001')
    await page.getByRole('combobox', { name: 'Sort order' }).selectOption('oldest')
    await expect(page.locator('.date-heading h2').first()).toContainText('2001')
    await slider.focus(); await page.keyboard.press('End')
    await expect(page.locator('.date-heading h2').first()).not.toContainText('2001')
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(slider).toBeVisible()
    await slider.focus(); await page.keyboard.press('Home')
    await expect(page.locator('.date-heading h2').first()).toContainText('2001')
    await page.getByRole('combobox', { name: 'Sort order' }).selectOption('name')
    await expect(slider).toHaveCount(0)
  } finally {
    // Fixture date is normally known; restore it without touching any user library.
    if (originalDate) await page.request.patch(`/api/v1/assets/${photo.id}`, { headers, data: { captured_at: originalDate } })
  }
})

test('map tiles send only origin referrer and fail cleanly', async ({ page }) => {
  const referrers: string[] = []
  let deny = true
  await page.route('https://tile.openstreetmap.org/**', async route => {
    referrers.push((await route.request().allHeaders()).referer || '')
    if (deny) await route.fulfill({ status: 403, body: 'Blocked' })
    else await route.fulfill({
      contentType: 'image/png',
      body: tilePng,
    })
  })
  await page.getByRole('button', { name: 'Map', exact: true }).click()
  await expect.poll(() => referrers.length).toBeGreaterThan(0)
  expect(referrers.every(value => value === 'http://127.0.0.1:8089/')).toBe(true)
  await expect(page.getByRole('alert')).toContainText('Map background unavailable')
  await expect(page.locator('.leaflet-tile-pane img')).toHaveCount(0)
  await expect(page.locator('.photo-map')).toBeVisible()
  deny = false
  await page.getByRole('button', { name: 'Retry map background' }).click()
  await expect(page.locator('.leaflet-tile-loaded').first()).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('map backgrounds default on and can be disabled persistently in General settings', async ({ page }) => {
  const tileRequests: string[] = []
  page.on('request', request => { if (request.url().startsWith('https://tile.openstreetmap.org/')) tileRequests.push(request.url()) })
  await page.getByRole('button', { name: 'Map', exact: true }).click()
  await expect(page.locator('.leaflet-tile-loaded').first()).toBeVisible()
  await expect(page.getByRole('checkbox')).toHaveCount(0)
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  const toggle = page.getByRole('checkbox', { name: 'Show OpenStreetMap background' })
  await expect(toggle).toBeChecked()
  await toggle.uncheck()
  await page.reload()
  await expect(toggle).not.toBeChecked()
  const before = tileRequests.length
  await page.getByRole('button', { name: 'Map', exact: true }).click()
  await expect(page.getByRole('complementary', { name: 'Photos in view' })).toHaveAttribute('aria-busy', 'false')
  await expect(page.getByText('Map background is disabled in')).toBeVisible()
  await expect(page.locator('.leaflet-tile-pane img')).toHaveCount(0)
  expect(tileRequests.length).toBe(before)
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await toggle.check()
  await page.getByRole('button', { name: 'Map', exact: true }).click()
  await expect(page.locator('.leaflet-tile-loaded').first()).toBeVisible()
})

test('create a joint library, index in place after closing the page, and trash/restore source files', async ({ page, context }) => {
  const token = await page.evaluate(() => sessionStorage.getItem('photos-token'))
  const headers = { Authorization: `Bearer ${token}` }
  await page.request.post('/api/v1/users', { headers, data: { name: 'Source family member', email: 'source-family@example.test', password: 'another-test-password' } })
  await page.getByRole('button', { name: 'New library', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Create library' })
  await dialog.getByLabel('Library name').fill('Family indexing test')
  await dialog.getByRole('button', { name: 'Create library', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Library settings', exact: true })).toBeVisible()
  const library = await page.getByLabel('Library', { exact: true }).inputValue()
  await page.getByLabel('Existing account email').fill('source-family@example.test')
  await page.getByRole('button', { name: 'Add member', exact: true }).click()
  await expect(page.getByText('source-family@example.test', { exact: false })).toBeVisible()
  const detail = await (await page.request.get(`/api/v1/libraries/${library}`, { headers })).json()
  const root = detail.approved_roots[0]
  const original = await readFile(`${root}/one.jpg`)
  await page.getByLabel('Server source folder').fill(root)
  await page.getByRole('button', { name: 'Add folder and scan', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Start indexing', exact: true })).toBeVisible({ timeout: 30000 })
  await expect(page.locator('.ingest-run')).toContainText('3 files')
  await expect(page.getByText('Feel free to close this window and come back later.', { exact: false })).toBeVisible()
  expect(await readFile(`${root}/one.jpg`)).toEqual(original)
  const progressUrl = page.url()
  // Close after the server has accepted the durable job, not while navigation
  // can still cancel the browser's unacknowledged POST.
  const accepted = page.waitForResponse(response => /\/ingests\/[^/]+\/start$/.test(response.url()) && response.request().method() === 'POST' && response.ok())
  await page.getByRole('button', { name: 'Start indexing', exact: true }).click()
  await accepted
  await page.close()
  const returned = await context.newPage()
  await returned.goto(progressUrl)
  await returned.getByLabel('Email', { exact: true }).fill(account.email)
  await returned.getByLabel('Password', { exact: true }).fill(account.password)
  await returned.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(returned.getByRole('heading', { name: 'Library settings', exact: true })).toBeVisible()
  await expect(returned.locator('.ingest-run .status-chip')).toHaveText('Indexing · done', { timeout: 30000 })
  await expect(returned.locator('.ingest-run')).toContainText('2 indexed · 1 skipped')
  expect(await readFile(`${root}/one.jpg`)).toEqual(original)
  await returned.getByRole('button', { name: 'Settings', exact: true }).click()
  await returned.getByRole('tab', { name: 'Processing and Imports' }).click()
  await expect(returned.locator('.ingest-run')).toContainText('Family indexing test')
  await returned.getByRole('button', { name: 'Photos', exact: true }).click()
  await expect(returned.locator('.count')).toHaveText('2 items')
  await returned.getByRole('textbox', { name: 'Search photos' }).fill('one.jpg')
  await expect(returned.locator('.count')).toHaveText('1 items')
  await expect.poll(() => returned.locator('.photo-card img').evaluateAll(images => images.some(img => (img as HTMLImageElement).naturalWidth > 0)), { timeout: 30000 }).toBe(true)
  await returned.locator('.select-photo').first().click()
  returned.once('dialog', dialog => dialog.accept())
  await returned.locator('.bulk-actions').getByRole('button', { name: 'Trash', exact: true }).click()
  await expect(returned.locator('.count')).toHaveText('0 items')
  await expect(access(`${root}/one.jpg`)).rejects.toThrow()
  await returned.locator('.sidebar').getByRole('button', { name: 'Trash', exact: true }).click()
  await expect(returned.locator('.count')).toHaveText('1 items')
  await expect(returned.locator('.trash-notice')).toContainText('until you explicitly empty indexed Trash')
  await returned.locator('.select-photo').first().click()
  await returned.getByRole('button', { name: 'Restore', exact: true }).click()
  await expect(returned.locator('.count')).toHaveText('0 items')
  expect(await readFile(`${root}/one.jpg`)).toEqual(original)
  await returned.close()
})
