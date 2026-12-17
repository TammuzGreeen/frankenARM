import { expect, test } from '@playwright/test'
import type { Job, Overview } from '../src/lib/types'

const id = 'c'.repeat(32)
const job: Job = {
  id, state: 'review', active: false, created_at: '', category: 'tv', category_pending: false, identity_origin: 'recognition',
  facts: { series: 'Star Trek' }, editable_fields: ['series'], photo: null, simulated: false, engines: [],
  recognition_error: '', problem: '', sources: [], progress: { percent: 100, done: 1, total: 1 },
  published: false, publish_candidate: false, publish_route: 'release-corrected',
}
const evidence = {
  simulated: false, video_metadata_observations: [{}],
  recognition: [{ engine: 'primary', model: 'qwen:7b', fields: {}, stages: { A: { fields: { series: 'Star Trek' } } } }],
  policy_source_1: { field_evidence: { fields: { series: 'Star Trek' }, engram: { role: 'both', strength: 'strong', confidence: 0.9,
    details: { vote_count: 3, target_votes: 4 }, identity: { series: { value: 'Star Trek', tier: 2 } } } } },
}
const proposal = (verdict: string, available = true) => ({
  status: 'proposed', note: 'Episode numbers come from Engram.', order_basis: 'engram', versions: ['unverified', 'theatrical'],
  disc: { series: 'Star Trek', season: 1, disc: 1 }, playlists: [], scanned_playlists: [], rows: [
    { playlist: '00001', sources: [1], duration_seconds: 2700, title: 'Pilot', number: 1, versions: {}, engram: { verdict, code: 'S01E02', confidence: 0.8 } }],
  engram: { state: 'completed' }, engram_verify_available: available,
})

async function open(page: import('@playwright/test').Page, disc: unknown) {
  await page.route('**/api/ui/overview**', r => r.fulfill({ json: { job, categories: ['tv'], fields: { tv: ['series'] } } satisfies Overview }))
  await page.route(`**/api/cycles/${id}`, r => r.fulfill({ json: { id, evidence, sources: [] } }))
  await page.route('**/api/disc-mapping?**', r => r.fulfill({ json: disc }))
  await page.goto('/ui/')
  await page.getByRole('button', { name: 'Corrections' }).click()
}

test('shows Engram evidence and a disagreement that needs an explicit override', async ({ page }) => {
  await open(page, proposal('disagree'))
  await expect(page.getByTestId('engram-evidence')).toContainText('Engram (content)')
  await expect(page.getByTestId('engram-line')).toContainText('identity and mapping evidence · strong · confidence 0.9')
  await expect(page.getByTestId('engram-verdict')).toHaveText('Engram disagrees: S01E02 80%')
  const bodies: unknown[] = []
  await page.route('**/api/disc-mapping/confirm', async r => {
    bodies.push(r.request().postDataJSON())
    await r.fulfill({ json: { identities: { saved: [1], skipped: [] } } })
  })
  await page.getByLabel(/Confirm despite Engram disagreement/).check()
  await page.getByRole('button', { name: 'Confirm episodes' }).click()
  await expect(page.getByText('Disc contents confirmed. Saved the identity of 1 title(s)')).toBeVisible()
  expect(bodies[0]).toMatchObject({ cycle: id, series: 'Star Trek', season: 1, disc: 1, override_engram: true,
    assignments: [{ sources: [1], title: 'Pilot', number: 1 }] })
})

test('queues Engram verification, and says so when the host does not offer it', async ({ page }) => {
  await open(page, proposal('agree'))
  await expect(page.getByTestId('engram-verdict')).toHaveText('Engram agrees (S01E02 80%)')
  await expect(page.getByLabel(/Confirm despite Engram disagreement/)).toHaveCount(0)
  let queued = 0
  await page.route('**/api/engram/verify', async r => { queued++; await r.fulfill({ json: { state: 'requested' }, status: 202 }) })
  await page.getByRole('button', { name: 'Verify with Engram again' }).click()
  await expect(page.getByText('Engram verification queued.')).toBeVisible()
  expect(queued).toBe(1)
  await page.unroute('**/api/disc-mapping?**')
  await page.route('**/api/disc-mapping?**', r => r.fulfill({ json: { ...proposal('agree', false), engram: null } }))
  await page.reload(); await page.getByRole('button', { name: 'Corrections' }).click()
  await expect(page.getByText('Engram verification is not enabled on the host.')).toBeVisible()
})
