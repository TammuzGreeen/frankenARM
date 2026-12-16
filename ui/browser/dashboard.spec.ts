import { expect, test } from '@playwright/test'
import type { Job, Overview } from '../src/lib/types'

const job = (id: string, title: string): Job => ({
  id, state: 'extracting', active: true, created_at: '', category: 'movie',
  category_pending: false, identity_origin: 'recognition', facts: { title },
  editable_fields: [], photo: null, simulated: true, engines: [],
  recognition_error: '', problem: '', sources: [],
  progress: { percent: 42, done: 3, total: 7 }, published: false,
  publish_candidate: false, publish_route: 'release-corrected',
})

for (const width of [375, 390, 768, 1440]) {
  test(`dashboard renders through loading, empty and changing jobs at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 })
    const errors: string[] = []
    page.on('pageerror', e => errors.push(e.message))
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
    const failedRequests: string[] = []
    page.on('response', r => { if (r.status() >= 400) failedRequests.push(`${r.status()} ${r.url()}`) })
    page.on('requestfailed', r => failedRequests.push(r.url()))

    // Keep the first poll pending: the old crash happened before any API reply.
    let release!: () => void
    const pending = new Promise<void>(resolve => { release = resolve })
    let current: Job | null = null
    await page.route('**/api/ui/overview', async route => {
      await pending
      await route.fulfill({ json: { job: current, categories: [], fields: {} } satisfies Overview })
    })
    // Synthetic jobs have no stored cycle; the details view reads the cycle's evidence record.
    await page.route('**/api/cycles/*', route => route.fulfill({ json: { evidence: {}, sources: [] } }))
    // All unmocked requests, including status and built assets, use uarm.web.
    await page.goto('/ui/')
    await expect(page.getByRole('heading', { name: 'UARM', exact: true })).toBeVisible()
    await expect(page.getByText('Current job', { exact: true })).toBeVisible()
    await expect(page.getByText('Live camera', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Interrupt job and eject disc' })).toBeVisible()
    release()
    await expect(page.getByRole('heading', { name: 'Waiting for disc' })).toBeVisible()
    current = job('a'.repeat(32), 'Browser regression disc A')
    await expect(page.getByRole('heading', { name: 'Browser regression disc A' })).toBeVisible()
    await page.getByRole('button', { name: 'View details' }).click()
    await expect(page.getByRole('button', { name: 'Hide details' })).toBeVisible()
    current = null
    await expect(page.getByRole('heading', { name: 'Waiting for disc' })).toBeVisible()
    current = job('b'.repeat(32), 'Browser regression disc B')
    await expect(page.getByRole('heading', { name: 'Browser regression disc B' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'View details' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Hide details' })).toHaveCount(0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(errors).toEqual([])
    expect(failedRequests).toEqual([])
  })
}
