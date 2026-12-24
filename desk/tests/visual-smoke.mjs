import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium } from 'playwright'

const root = new URL('../', import.meta.url)
const folder = join(new URL(root).pathname.replace(/^\/(\w:)/, '$1'), '.review')
const port = process.env.PANEL_PORT || '4177'
const executablePath = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : '/usr/bin/google-chrome')

await mkdir(folder, { recursive: true })
const browser = await chromium.launch({ headless: true, executablePath })
const errors = []

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 }, deviceScaleFactor: 1 })
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (message) => { if (message.type() === 'error') errors.push(`Console: ${message.text()}`) })
  page.on('requestfailed', (request) => errors.push(`Request: ${request.url()} (${request.failure()?.errorText})`))
  await page.goto(`http://127.0.0.1:${port}/?demo=1`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('heading', { name: /Соревнования/ }).waitFor()
  await page.locator('.publication-row').first().waitFor({ timeout: 15000 })
  await page.screenshot({ path: join(folder, 'publications.png') })
  console.log('Publications:', await page.locator('.publication-row').count(), 'rows')

  await page.getByRole('tab', { name: 'Мой старт' }).click()
  await page.getByRole('heading', { name: 'Файл соревнования' }).waitFor()
  assert.equal(await page.getByRole('heading', { name: 'Проверка' }).count(), 1)
  assert.equal(await page.getByRole('heading', { name: 'Публикация' }).count(), 1)
  assert.equal(await page.getByRole('button', { name: 'Опубликовать страницу' }).isDisabled(), true)
  await page.getByRole('tab', { name: 'Сведения' }).click()

  await page.getByRole('button', { name: /Доступы/ }).click()
  await page.getByRole('heading', { name: 'Матрица операций' }).waitFor()
  assert.equal(await page.locator('.permissions-table tbody tr').count(), 6)
  const toggle = page.getByRole('button', { name: /Публикатор ГНП: Заменять существующие файлы/ })
  assert.equal(await toggle.getAttribute('aria-pressed'), 'true')
  await toggle.click()
  assert.equal(await toggle.getAttribute('aria-pressed'), 'false')
  await toggle.click()
  assert.equal(await toggle.getAttribute('aria-pressed'), 'true')

  assert.equal(await page.locator('.below-matrix').count(), 0)
  assert.equal(await page.getByRole('heading', { name: 'Проверить путь' }).count(), 0)
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.screenshot({ path: join(folder, 'access.png') })
  console.log('Access matrix: 6 rows, toggles, no lower detail panels')

  await page.getByRole('button', { name: 'Добавить доступ' }).click()
  await page.getByPlaceholder('Например, Секретарь серии').fill('Новый секретарь')
  await page.getByPlaceholder('publisher-series').fill('publisher-new')
  await page.getByLabel('Год', { exact: true }).selectOption('*')
  await page.getByLabel('Серия', { exact: true }).selectOption('*')
  assert.equal(await page.getByLabel('Соревнование', { exact: true }).isDisabled(), true)
  await page.getByRole('button', { name: 'Добавить строку' }).click()
  assert.equal(await page.locator('.permissions-table tbody tr').count(), 7)
  await page.getByText('Все годы / Все серии', { exact: true }).waitFor()
  await page.getByRole('button', { name: 'Сбросить' }).click()
  assert.equal(await page.locator('.permissions-table tbody tr').count(), 6)
  console.log('Add demo rule and reset OK')

  await page.getByRole('button', { name: /События/ }).click()
  await page.getByText('Демонстрационные записи.').waitFor()
  assert.equal(await page.locator('.event-item').count(), 7)
  await page.screenshot({ path: join(folder, 'events.png') })
  await page.getByRole('button', { name: 'Когда пусто' }).click()
  await page.getByRole('heading', { name: 'Пока нет событий' }).waitFor()
  await page.screenshot({ path: join(folder, 'events-empty.png') })
  console.log('Events: 7 demos and empty-state toggle OK')

  await page.setViewportSize({ width: 430, height: 900 })
  await page.getByRole('button', { name: /Доступы/ }).click()
  await page.screenshot({ path: join(folder, 'access-mobile.png') })
  const widths = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: window.innerWidth }))
  assert.ok(widths.document <= widths.viewport + 1, `Unexpected horizontal page overflow ${JSON.stringify(widths)}`)
  console.log('Mobile: no page horizontal overflow')

  assert.deepEqual(errors, [], `Browser exceptions: ${errors.join('; ')}`)
  console.log('Browser smoke test passed')
} finally {
  await browser.close()
}
