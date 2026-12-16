import { expect, test } from '@playwright/test'
import type { Job } from '../src/lib/types'
import type { DiscMapping } from '../src/lib/discMapping'

const cycle = 'a'.repeat(32)
const job: Job = {
  id: cycle, state: 'review', active: false, created_at: '', category: 'tv', category_pending: false,
  identity_origin: 'recognition', facts: { series: 'Fixture', season: 1, disc: 1 },
  editable_fields: [], photo: null, simulated: false, engines: [], recognition_error: '', problem: '',
  sources: [0, 1, 2].map(id => ({ id, state: id === 2 ? 'failed' : 'complete', selected: true, percent: null, error: id === 2 ? 'Extraction error' : null })),
  progress: { percent: 100, done: 2, total: 3 }, published: false, publish_candidate: true, publish_route: 'release-corrected',
}
const proposal: DiscMapping = {
  disc: { series: 'Fixture', season: 1, disc: 1 },
  playlists: [{ playlist: '00000.mpls', sources: [0, 1], duration_seconds: 3000 }, { playlist: '00001.mpls', sources: [2] }],
  rows: [{ playlist: '00000.mpls', sources: [0, 1], number: 7, title: 'Fixture episode',
    versions: { '0': 'enhanced', '1': 'original' }, engram: { verdict: 'agree', confidence: 0.8 },
    field_sources: { number: 'Engram', title: 'Masterlist', versions: 'Masterlist' } }],
  versions: ['unverified', 'enhanced', 'original'], engram_verify_available: true, engram: { state: 'completed' },
}

for (const width of [320, 375, 390, 768, 1440]) {
  test(`TV corrections require preview then explicit publication at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1100 })
    const writes: string[] = []
    let conflict = true
    let holdNextPoll = false
    let markHeld!: () => void
    let releaseHeld!: () => void
    const pollHeld = new Promise<void>(resolve => { markHeld = resolve })
    const pollRelease = new Promise<void>(resolve => { releaseHeld = resolve })
    await page.route('**/api/ui/overview', route => route.fulfill({ json: { job, categories: ['tv'], fields: { tv: ['series', 'season', 'disc'] } } }))
    await page.route(`**/api/cycles/${cycle}`, route => route.fulfill({ json: { id: cycle, drive: 'fixture', category: 'tv', state: 'review', evidence: {}, sources: [] } }))
    await page.route('**/api/disc-mapping?*', async route => {
      if (holdNextPoll) {
        holdNextPoll = false; markHeld()
        await pollRelease
      }
      await route.fulfill({ json: proposal })
    })
    await page.route('**/api/disc-mapping/confirm', async route => {
      writes.push('confirm')
      const body = route.request().postDataJSON()
      expect(body.cycle).toBe(cycle)
      expect(body.assignments).toHaveLength(1)
      expect(body.assignments[0].sources).toEqual([0, 1])
      if (conflict && !body.override_engram) {
        await route.fulfill({ status: 409, json: { error: 'Engram disagrees; explicit override required' } })
      } else {
        conflict = false
        await route.fulfill({ json: { identities: { saved: [0, 1], skipped: [] } } })
      }
    })
    await page.route('**/api/manual/preview-corrected', async route => {
      writes.push('preview')
      await route.fulfill({ json: { preview_token: 'fixture-token', items: [0, 1].map(source_id => ({
        source_id, eligible: true, state: 'complete', filename: `tv/Fixture/Season 01/Fixture-S01E07-${source_id}.mkv`,
      })) } })
    })
    await page.route('**/api/manual/publish-preview', async route => {
      writes.push('publish')
      expect(route.request().postDataJSON()).toEqual({ cycle, preview_token: 'fixture-token' })
      await route.fulfill({ json: { items: [0, 1].map(source_id => ({ source_id, id: `request-${source_id}`, state: 'requested' })) } })
    })
    await page.route('**/api/manual/requests/*', route => route.fulfill({ json: { state: 'completed', path: 'fixture.mkv' } }))
    page.on('dialog', dialog => dialog.accept())
    await page.goto('/ui/')
    await page.getByRole('button', { name: 'Corrections', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Run details', exact: true })).toBeVisible()
    await expect(page.getByLabel('00000.mpls episode', { exact: true })).toHaveCount(1)
    await expect(page.getByLabel('Source 0 version')).toHaveValue('enhanced')
    await expect(page.getByText('Recorded: Engram agrees · 80%')).toBeVisible()
    const nextPoll = page.waitForResponse(response => response.url().includes('/api/disc-mapping?'))
    await page.getByLabel('00000.mpls episode title', { exact: true }).fill('Human correction')
    // Let the real periodic reload run; it must not discard edits.
    await nextPoll
    await expect(page.getByLabel('00000.mpls episode title', { exact: true })).toHaveValue('Human correction')
    if (width === 320) {
      holdNextPoll = true
      await pollHeld
    }
    await page.getByRole('button', { name: 'Use corrections and preview filenames' }).click()
    await expect(page.getByRole('heading', { name: 'Filename preview' })).toBeVisible()
    expect(writes).toEqual(['confirm', 'confirm', 'preview'])
    if (width === 320) {
      const staleResponse = page.waitForResponse(response => response.url().includes('/api/disc-mapping?'))
      releaseHeld()
      await staleResponse
    }
    await page.getByRole('button', { name: 'Edit corrections', exact: true }).click()
    await expect(page.getByLabel('00000.mpls episode title', { exact: true })).toHaveValue('Human correction')
    await page.getByLabel('00000.mpls episode title', { exact: true }).fill('New correction')
    await expect(page.getByRole('button', { name: 'Publish 2 files', exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: 'Use corrections and preview filenames' }).click()
    await page.getByRole('button', { name: 'Publish 2 files', exact: true }).click()
    await expect(page.getByText('Source 0: requested', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Check publication results' }).click()
    await expect(page.getByText('Source 0: Published · fixture.mkv', { exact: true })).toBeVisible()
    expect(writes.filter(w => w === 'publish')).toHaveLength(1)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}
