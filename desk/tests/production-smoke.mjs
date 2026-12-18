/* Anonymous HTTPS production smoke — never needs or stores credentials. */
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium } from 'playwright'

const domain = process.env.PANEL_URL || 'https://panel.swimtab.ru'
if (!domain.startsWith('https://')) throw new Error('Production test requires HTTPS')
const executablePath = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : '/usr/bin/google-chrome')

const root = new URL('../', import.meta.url)
const folder = join(new URL(root).pathname.replace(/^\/(\w:)/, '$1'), '.review')
await mkdir(folder, { recursive: true })

const browser = await chromium.launch({ executablePath, headless: true })
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 })
  const errors = []
  const assetErrors = []
  const thirdPartyFailures = new Set()
  const expectedOrigin = new URL(domain).origin
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', message => {
    if (message.type() !== 'error') return
    // The unauthenticated /api/auth/me probe intentionally returns 401.
    const url = message.location().url || ''
    const value = message.text()
    if (url.includes('/api/auth/me') && /401/.test(value)) return
    if (/Failed to load resource/.test(value) && url && !url.startsWith(expectedOrigin)) return
    errors.push(value)
  })
  page.on('response', response => {
    const url = new URL(response.url())
    if (url.origin !== expectedOrigin || (url.pathname === '/api/auth/me' && response.status() === 401)) return
    if (response.status() >= 400) assetErrors.push(`${response.status()} ${url.pathname}`)
  })
  page.on('requestfailed', request => {
    const url = new URL(request.url())
    if (url.origin === expectedOrigin) assetErrors.push(`Request failed: ${url.pathname}`)
    else thirdPartyFailures.add(url.hostname)
  })

  const response = await page.goto(domain + '/', { waitUntil: 'domcontentloaded', timeout: 30000 })
  assert.equal(response?.status(), 200, 'Panel HTML did not load')
  await page.getByRole('textbox').first().waitFor({ timeout: 15000 })
  assert.match(await page.title(), /SwimTab Panel/i)

  const health = await page.request.get(domain + '/api/health')
  assert.equal(health.status(), 200)
  assert.equal((await health.json()).status, 'ok')

  for (const endpoint of ['/api/users', '/api/rules', '/api/audit', '/api/files?path=%2F']) {
    const result = await page.request.get(domain + endpoint)
    assert.equal(result.status(), 401, `${endpoint} exposed without login`)
  }

  await page.screenshot({ path: join(folder, 'production-login-desktop.png') })
  await page.setViewportSize({ width: 430, height: 900 })
  await page.screenshot({ path: join(folder, 'production-login-mobile.png') })
  const widths = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: innerWidth }))
  assert.ok(widths.document <= widths.viewport + 1, 'Mobile login page overflows horizontally')
  assert.deepEqual(errors, [], `Unhandled client exception: ${errors.join('; ')}`)
  assert.deepEqual(assetErrors, [], `First-party resource errors: ${assetErrors.join('; ')}`)
  if (thirdPartyFailures.size) console.log('External asset requests failed:', [...thirdPartyFailures].join(', '))

  console.log('Production HTTPS, login UI, anonymous API protection and mobile width: OK')
} finally {
  await browser.close()
}
