/* Panel integration: Live Info token lifecycle against mocked authorized API. */
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const port = process.env.PANEL_PORT || '4177'
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : undefined)
const browser = await chromium.launch({ headless: true, ...(chrome ? { executablePath: chrome } : {}) })
const page = await browser.newPage({ viewport: { width: 420, height: 900 } })
const issues = []
const first = {
  id: '2026/GNP/01', year: 2026, series: 'GNP', code: '01', title: 'Кубок Водный',
  url: '/2026/GNP/01/index.html', sessionDates: ['2026-12-25'], sourceUpdatedAtLocal: null,
}
const second = { ...first, id: '2026/GNP/02', code: '02', title: 'Кубок Зимний', url: '/2026/GNP/02/index.html' }
const tokens = new Map()
let created = 0, revoked = 0, connects = 0
const tickets = []
let published = false, bound = false, lastSeen = null
try {
  page.on('pageerror', error => issues.push(error.message))
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async value => { window.copiedToken = value } } })
    window.protocolLaunches = []
    document.addEventListener('click', event => {
      const link = event.target.closest?.('a')
      if (link?.href.startsWith('swimtab-sync://')) {
        event.preventDefault()
        window.protocolLaunches.push(link.href)
      }
    }, true)
  })
  await page.route('**/api/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    let response
    if (url.pathname === '/api/auth/me') response = { user: { id: 'test', username: 'test', role: 'admin' }, csrf_token: 'test-csrf' }
    else if (url.pathname === '/api/publications') response = { competitions: [first, second] }
    else if (url.pathname === '/api/files') response = { files: [] }
    else if (url.pathname === '/api/athletes/status') {
      const id = url.searchParams.get('publication_id')
      assert.ok([first.id, second.id].includes(id))
      const current = id === first.id && published
      response = { published: current, url: '/' + id + '/athletes.html', source: current ? 'live-info' : null, updated_at: current ? '2026-12-25T10:00:00Z' : null, revision: current ? 'rev1' : null, live_connected: tokens.has(id), live_expected_name: tokens.get(id)?.expected_name ?? null, live_bound: id === first.id && tokens.has(id) && bound, live_last_seen_at: id === first.id && tokens.has(id) ? lastSeen : null }
    } else if (url.pathname === '/api/athletes/live/connect') {
      assert.equal(request.method(), 'POST')
      assert.equal(request.headers()['x-csrf-token'], 'test-csrf')
      const body = request.postDataJSON()
      assert.equal(body.publication_id, first.id)
      assert.equal(body.expected_name, 'Название из Meet Manager')
      const ticket = String(++connects).padStart(43, 'A')
      tickets.push(ticket)
      response = { ...body, ticket, live_connected: tokens.has(body.publication_id) }
    } else if (url.pathname === '/api/athletes/live/token') {
      assert.equal(request.method(), 'POST')
      const body = request.postDataJSON()
      assert.equal(body.publication_id, first.id)
      assert.equal(body.expected_name, 'Название из Meet Manager')
      response = { ...body, token: 'test-token-' + ++created }
      tokens.set(body.publication_id, response)
      bound = false
      lastSeen = null
    } else if (url.pathname === '/api/athletes/live/revoke') {
      assert.equal(request.method(), 'POST')
      assert.deepEqual(request.postDataJSON(), { publication_id: first.id })
      tokens.delete(first.id)
      revoked++
      response = { revoked: true }
    } else throw new Error('Unexpected API request: ' + url.pathname)
    await route.fulfill({ json: response })
  })
  await page.clock.install({ time: new Date('2026-12-25T10:00:00Z') })
  await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: /Кубок Водный/ }).click()
  await page.getByRole('tab', { name: 'Мой старт' }).click()
  assert.equal(await page.getByRole('button', { name: /Из файла LENEX/ }).getAttribute('aria-pressed'), 'true')
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  const download = page.getByRole('link', { name: /Скачать SwimTab Sync.*для Windows/ })
  await download.waitFor()
  assert.equal(await download.getAttribute('href'),
    'https://github.com/lordcod/file-share-traefik/releases/download/swimtab-sync-v0.2.3/SwimTab-Sync.exe')
  assert.equal(await page.getByText('URL синхронизации', { exact: true }).isVisible(), false)
  const name = page.getByLabel('Название соревнования в Meet Manager', { exact: true })
  await page.getByText('Настройки подключения', { exact: true }).click()
  await name.fill('Название из Meet Manager')
  await page.getByRole('button', { name: /Из файла LENEX/ }).click()
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  await page.getByText('Настройки подключения', { exact: true }).click()
  assert.equal(await name.inputValue(), 'Название из Meet Manager')
  assert.equal(created, 0)
  assert.equal(connects, 0)
  await page.getByRole('button', { name: 'Открыть SwimTab Sync', exact: true }).click()
  await page.getByText('Запрос на открытие отправлен', { exact: true }).waitFor()
  assert.equal(connects, 1)
  assert.equal(created, 0)
  assert.equal(revoked, 0)
  assert.deepEqual(await page.evaluate(() => window.protocolLaunches), ['swimtab-sync://connect?ticket=' + tickets[0]])
  const fallback = page.getByRole('link', { name: 'Открыть уже запущенный SwimTab Sync в браузере' })
  assert.equal(await fallback.getAttribute('href'), 'http://127.0.0.1:18765/#connect=' + tickets[0])
  assert.equal(await page.getByRole('link', { name: 'Повторить открытие программы' }).getAttribute('href'), 'swimtab-sync://connect?ticket=' + tickets[0])
  await page.getByText('Live Info не подключён', { exact: true }).waitFor()
  assert.equal(await page.getByText('Страница ещё не опубликована', { exact: true }).isVisible(), true)
  await page.clock.runFor(181000)
  await fallback.waitFor({ state: 'detached' })
  await page.getByRole('button', { name: 'Открыть SwimTab Sync', exact: true }).click()
  await fallback.waitFor()
  assert.equal(connects, 2)
  assert.equal(await fallback.getAttribute('href'), 'http://127.0.0.1:18765/#connect=' + tickets[1])
  await page.getByRole('button', { name: 'Создать ключ', exact: true }).click()
  await page.getByText('Ключ создан · ждём первую передачу').waitFor()
  const token = page.getByLabel('Ключ — показывается только сейчас')
  assert.equal(await token.inputValue(), 'test-token-1')
  await page.getByRole('button', { name: 'Скопировать ключ', exact: true }).click()
  await page.getByRole('button', { name: 'Ключ скопирован', exact: true }).waitFor()
  assert.equal(await page.evaluate(() => window.copiedToken), 'test-token-1')
  assert.equal(await fallback.count(), 0)
  await page.getByRole('button', { name: 'Открыть SwimTab Sync', exact: true }).click()
  await fallback.waitFor()
  assert.equal(connects, 3)
  assert.equal(created, 1, 'Preparing connect must not rotate existing key')
  assert.equal(revoked, 0)
  assert.equal(await token.inputValue(), 'test-token-1')
  assert.equal((await fallback.getAttribute('href')).includes('test-token-1'), false)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.dismiss()), page.getByRole('button', { name: 'Заменить ключ', exact: true }).click()])
  assert.equal(created, 1)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.accept()), page.getByRole('button', { name: 'Заменить ключ', exact: true }).click()])
  await page.waitForFunction(() => document.getElementById('maker-live-token')?.value === 'test-token-2')
  await page.getByRole('button', { name: /Кубок Зимний/ }).click()
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  await page.getByText('Live Info не подключён', { exact: true }).waitFor()
  await page.getByText('Настройки подключения', { exact: true }).click()
  assert.equal(await name.inputValue(), second.title)
  assert.equal(await token.count(), 0)
  assert.equal(await fallback.count(), 0)
  await page.getByRole('button', { name: /Кубок Водный/ }).click()
  await page.getByText('Ключ создан · ждём первую передачу').waitFor()
  assert.equal(await page.getByRole('button', { name: /Непрерывно Live Info/ }).getAttribute('aria-pressed'), 'true')
  await page.getByRole('button', { name: 'Открыть SwimTab Sync', exact: true }).waitFor()
  assert.equal(await page.getByRole('button', { name: 'Заменить ключ' }).isVisible(), false)
  await page.getByText('Настройки подключения', { exact: true }).click()
  assert.equal(await name.inputValue(), 'Название из Meet Manager')
  assert.equal(await token.count(), 0)
  bound = true
  published = true
  lastSeen = new Date(await page.evaluate(() => Date.now())).toISOString()
  await page.getByRole('button', { name: 'Обновить состояние' }).click()
  await page.getByText('Недавно получен сигнал агента', { exact: true }).waitFor()
  await page.getByText('Последний сигнал:', { exact: false }).waitFor()
  await page.getByText('Страница опубликована', { exact: true }).waitFor()
  await page.clock.runFor(130000)
  await page.getByText('Давно не было сигнала агента', { exact: true }).waitFor()
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.dismiss()), page.getByRole('button', { name: 'Отключить Live Info', exact: true }).click()])
  assert.equal(revoked, 0)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.accept()), page.getByRole('button', { name: 'Отключить Live Info', exact: true }).click()])
  await page.getByText('Live Info не подключён', { exact: true }).waitFor()
  await page.getByText('Страница опубликована', { exact: true }).waitFor()
  assert.ok(await page.locator('.athlete-maker').evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'Narrow panel must not overflow')
  assert.equal(created, 2)
  assert.equal(revoked, 1)
  assert.equal(connects, 3)
  assert.deepEqual(issues, [])
  console.log('Panel: one-time connect launch + local fragment fallback, expiry, no rotation or fake success, manual key lifecycle, publication isolation, contact status, narrow layout')
} finally {
  await browser.close()
}
