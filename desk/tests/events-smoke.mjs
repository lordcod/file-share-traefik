import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { existsSync } from 'node:fs'

const port = process.env.PANEL_PORT || '4177'
const fallback = process.platform === 'win32' ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' : '/usr/bin/google-chrome'
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH || (existsSync(fallback) ? fallback : undefined) })
const root = { id: 1, username: 'admin', role: 'admin', active: true, is_root: true }
const event = (id, operation, overrides = {}) => ({ id, operation, source: 'ftp', username: 'publisher', created_at: '2026-12-18T21:00:30Z', path: '/2026/GNP/03/index.html', allowed: true, detail: '', ...overrides })
const technical = Array.from({ length: 100 }, (_, i) => event(200 - i, ['list', 'cwd', 'read'][i % 3]))
const bulk = Array.from({ length: 100 }, (_, i) => event(400 - i, 'replace', { detail: 'legacy transfer complete' }))
const meaningful = [
  event(100, 'replace', { detail: 'legacy transfer complete' }),
  event(99, 'replace', { detail: 'legacy transfer complete', created_at: '2026-12-18T21:00:20Z' }),
  event(98, 'create', { path: '/2026/GNP/03/result.pdf', created_at: '2026-12-18T21:00:10Z' }),
  event(97, 'replace', { allowed: false, detail: 'ACL denied', created_at: '2026-12-18T21:00:01Z' }),
  event(96, 'list', { allowed: false, detail: 'command rejected', created_at: '2026-12-18T20:59:59Z' }),
  event(95, 'login', { allowed: false, detail: 'TLS required', path: '/', created_at: '2026-12-18T20:59:58Z' }),
  event(94, 'login', { source: 'panel', username: 'admin', path: '', created_at: '2026-12-18T20:59:57Z' }),
  event(93, 'rule.update', { source: 'panel', username: 'admin', detail: 'Rule 42 updated', path: '/2026/GNP', created_at: '2026-12-18T20:59:56Z' }),
  event(92, 'catalog.update', { source: 'catalog', username: 'collector', created_at: '2026-12-18T20:59:55Z' }),
  event(91, 'replace', { detail: 'MFMT', created_at: '2026-12-18T20:59:54Z' }),
]
let stage = 0
let failRefresh = false
const requests = []
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, timezoneId: 'Europe/Stockholm' })
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    const path = url.pathname
    if (path === '/api/auth/me') return route.fulfill({ json: { user: root, csrf_token: 'test' } })
    if (path === '/api/publications') return route.fulfill({ json: { competitions: [] } })
    if (path === '/api/audit') {
      requests.push(url.searchParams.get('before_id'))
      if (failRefresh) return route.fulfill({ status: 503, json: { detail: 'Service unavailable' } })
      if (stage === 1) return route.fulfill({ json: [] })
      if (stage === 2) return route.fulfill({ json: url.searchParams.has('before_id') ? [event(300, 'create')] : bulk })
      return route.fulfill({ json: url.searchParams.has('before_id') ? meaningful : technical })
    }
    return route.fulfill({ json: [] })
  })
  await page.goto('http://127.0.0.1:' + port + '/#events')
  await page.getByText('В загруженных записях ничего не найдено.').waitFor()
  assert.equal(await page.locator('.event-item').count(), 0)
  await page.getByRole('button', { name: 'Загрузить ещё' }).click()
  await page.getByText('Операции с файлами · 3', { exact: true }).waitFor()
  assert.deepEqual(requests, [null, '101'])
  assert.equal(await page.locator('.event-item').count(), 8)
  assert.equal(await page.locator('.events-day').count(), 2)
  assert.match(await page.locator('.events-day').first().innerText(), /19 декабря 2026/)
  assert.match(await page.locator('.events-day').nth(1).innerText(), /18 декабря 2026/)
  assert.equal(await page.locator('.event-time').first().innerText(), '00:00:30')
  await page.getByRole('button', { name: /Операции с файлами · 3/ }).click()
  assert.equal(await page.locator('.event-members li').count(), 3)
  assert.equal(await page.locator('.event-members li').filter({ hasText: '/2026/GNP/03/index.html' }).count(), 2)
  assert.equal(await page.getByText('legacy transfer complete').count(), 0)
  assert.equal(await page.getByText('MFMT', { exact: true }).count(), 0)
  await page.getByRole('button', { name: 'FTP', exact: true }).click()
  assert.equal(await page.locator('.event-item').count(), 5)
  await page.getByRole('button', { name: 'Отказы', exact: true }).click()
  assert.equal(await page.locator('.event-item').count(), 3)
  await page.getByRole('button', { name: /Замена файла/ }).click()
  await page.getByText('Нет разрешения на эту операцию.').waitFor()
  await page.getByRole('button', { name: 'Входы', exact: true }).click()
  assert.equal(await page.locator('.event-item').count(), 2)
  await page.getByRole('button', { name: 'Права', exact: true }).click()
  assert.equal(await page.locator('.event-item').count(), 1)
  await page.getByRole('button', { name: /Изменено правило/ }).click()
  await page.getByText('Правило №42', { exact: true }).waitFor()
  await page.getByRole('button', { name: 'Каталог', exact: true }).click()
  assert.equal(await page.locator('.event-item').count(), 1)
  await page.getByRole('button', { name: 'Все', exact: true }).click()
  await page.getByRole('searchbox').fill('result.pdf')
  assert.equal(await page.locator('.event-item').count(), 1)
  await page.getByRole('searchbox').fill('')
  await page.setViewportSize({ width: 390, height: 844 })
  const widths = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: innerWidth }))
  assert.ok(widths.document <= widths.viewport + 1, JSON.stringify(widths))
  failRefresh = true
  await page.getByRole('button', { name: 'Обновить', exact: true }).click()
  await page.getByRole('alert').waitFor()
  assert.equal(await page.locator('.event-item').count(), 8)
  failRefresh = false; stage = 2
  await page.getByRole('button', { name: 'Повторить', exact: true }).click()
  await page.getByText('Операции с файлами · 100', { exact: true }).waitFor()
  assert.equal(await page.locator('.event-item').count(), 1)
  await page.getByRole('button', { name: 'Загрузить ещё' }).click()
  await page.getByText('Операции с файлами · 101', { exact: true }).waitFor()
  assert.equal(requests.at(-1), '301')
  await page.getByRole('button', { name: /Операции с файлами · 101/ }).click()
  assert.equal(await page.locator('.event-members li').count(), 101)
  assert.equal(await page.getByRole('button', { name: 'Загрузить ещё' }).count(), 0)
  stage = 1
  await page.getByRole('button', { name: 'Обновить', exact: true }).click()
  await page.getByRole('heading', { name: 'Пока нет событий' }).waitFor()
  assert.equal(await page.getByText('Демонстрационные записи.').count(), 0)
  assert.deepEqual(errors, [])
  console.log('Events smoke passed: raw cursor, technical filtering, grouping, Moscow day/time, categories, localized details, search, mobile, refresh recovery, empty live.')
} finally { await browser.close() }

