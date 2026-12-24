/* Browser smoke for the real Jinja2-built standalone athletes.html. */
import assert from 'node:assert/strict'
import { access, mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { chromium } from 'playwright'

const root = fileURLToPath(new URL('../', import.meta.url))
const folder = join(root, '.review')
const file = join(folder, 'athletes-production.html')
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : undefined)

await mkdir(folder, { recursive: true })
await access(file)
const browser = await chromium.launch({ headless: true, ...(chrome ? { executablePath: chrome } : {}) })
const issues = []

try {
  for (const [label, width, height] of [
    ['desktop', 1440, 1000], ['phone', 390, 844], ['small-phone', 375, 812],
  ]) {
    const page = await browser.newPage({ viewport: { width, height } })
    page.on('pageerror', err => issues.push(`${label}: ${err.message}`))
    await page.goto(pathToFileURL(file).href, { waitUntil: 'domcontentloaded' })
    assert.equal(await page.getByRole('heading', { name: 'Когда плывёт мой спортсмен?' }).count(), 1)
    assert.equal(await page.getByText('Найдите спортсмена', { exact: true }).count(), 1)
    assert.equal(await page.locator('.profile-card').count(), 0, 'No arbitrary athlete should be preselected')
    const search = page.locator('#search')
    await search.fill('Соко')
    assert.equal(await page.locator('.suggestion').count(), 1)
    await page.locator('.suggestion').click()
    assert.equal(await page.getByRole('heading', { name: 'Соколова Арина' }).count(), 1)
    assert.equal(await page.locator('.next-time strong').innerText(), '09:16')
    assert.match(await page.locator('.next-meta').innerText(), /Заплыв 3/)
    assert.match(await page.locator('.next-meta').innerText(), /Дорожка 4/)
    assert.match(page.url(), /athlete=a-/)

    await page.locator('#tab-program').click()
    assert.equal(await page.locator('.program-row').count(), 2)
    await page.locator('#tab-athlete').click()
    assert.equal(await page.locator('.race').count(), 1)
    await page.locator('#clear-search').click()
    await search.fill('Иван')
    await page.locator('.suggestion').click()
    assert.match(await page.locator('.race-result').innerText(), /НЕ ЯВИЛСЯ/)
    const scrollWidths = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth])
    assert.ok(scrollWidths[0] <= scrollWidths[1] + 1, `${label} horizontal overflow ${scrollWidths}`)
    await page.screenshot({ path: join(folder, `athletes-production-${label}.png`), fullPage: true })

    const deepLink = page.url()
    await page.goto(deepLink, { waitUntil: 'domcontentloaded' })
    assert.equal(await page.getByRole('heading', { name: 'Иванов Павел' }).count(), 1)
    await page.close()
  }
  assert.deepEqual(issues, [], `Browser exceptions: ${issues.join('; ')}`)
  console.log('Production athletes.html browser checks passed: 1440, 390, 375px')
} finally {
  await browser.close()
}
