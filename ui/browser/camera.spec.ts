import { expect, test } from '@playwright/test'

test('MJPEG first frame, pause/resume, capture interruption and recovery', async ({ page, request }) => {
  const errors: string[] = []
  page.on('pageerror', e => errors.push(e.message))
  const streams: string[] = []
  page.on('request', r => { if (r.url().includes('/api/camera/live')) streams.push(r.url()) })
  await request.get('/__test/camera/recover')
  await page.goto('/ui/')
  const image = page.getByRole('img', { name: 'Live camera view of the drive tray' })
  await expect(image).toBeVisible()
  await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(160)
  await expect(page.getByText('Connecting to camera…', { exact: true })).toHaveCount(0, { timeout: 5000 })
  await page.screenshot({ path: '../state/benchmark-v4/ui-browser/camera-live.png', fullPage: true })
  await page.getByRole('button', { name: 'Pause camera preview' }).click()
  await expect(page.getByText('Camera paused', { exact: true })).toBeVisible()
  await expect(image).toHaveCount(0)
  const frozen = page.getByRole('img', { name: 'Paused camera frame' })
  await expect(frozen).toBeVisible()
  const frame = await frozen.evaluate((canvas: HTMLCanvasElement) => ({
    width: canvas.width, data: canvas.toDataURL(),
    pixel: Array.from(canvas.getContext('2d')!.getImageData(80, 45, 1, 1).data),
  }))
  expect(frame.width).toBe(160)
  expect(frame.pixel[3]).toBe(255)
  expect(Math.max(...frame.pixel.slice(0, 3))).toBeGreaterThan(200)
  await page.screenshot({ path: '../state/benchmark-v4/ui-browser/camera-paused.png', fullPage: true })
  const pausedRequests = streams.length
  await page.clock.install()
  await page.clock.runFor(21000)
  expect(streams).toHaveLength(pausedRequests)
  expect(await frozen.evaluate((canvas: HTMLCanvasElement) => canvas.toDataURL())).toBe(frame.data)
  await page.getByRole('button', { name: 'Resume camera preview' }).click()
  await expect(frozen).toBeHidden()
  await expect(image).toBeVisible()
  await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(160)
  await request.get('/__test/camera/capture')
  await page.clock.runFor(4000)
  await expect(page.getByText('Preview paused during disc capture', { exact: true })).toBeVisible()
  await expect(image).toHaveCount(0)
  // Capture ending while user-paused must not silently restart the preview.
  await page.getByRole('button', { name: 'Pause camera preview' }).click()
  await request.get('/__test/camera/recover')
  await page.clock.runFor(4000)
  await expect(page.getByText('Camera paused', { exact: true })).toBeVisible()
  await expect(image).toHaveCount(0)
  await page.getByRole('button', { name: 'Resume camera preview' }).click()
  await expect(image).toBeVisible()
  await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(160)
  await expect(page.getByText('Connecting to camera…', { exact: true })).toHaveCount(0)
  // Host sessions are bounded: prove automatic reconnect after the 20 s renewal.
  const beforeRenewal = streams.length
  await page.clock.runFor(20000)
  await expect.poll(() => streams.length).toBeGreaterThan(beforeRenewal)
  await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(160)
  await expect(page.getByText('Connecting to camera…', { exact: true })).toHaveCount(0)
  // A refused local stream must display an error and recover on the next retry.
  await request.get('/__test/camera/fail')
  await page.clock.runFor(20000)
  await expect(page.getByText('Reconnecting to camera…', { exact: true })).toBeVisible()
  await request.get('/__test/camera/recover')
  await page.clock.runFor(20000)
  await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(160)
  await expect(page.getByText('Reconnecting to camera…', { exact: true })).toHaveCount(0)
  expect(errors).toEqual([])
})
