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
let systemConfigured = false, systemCreated = 0, systemRevoked = 0
let role = 'admin'
try {
  page.on('pageerror', error => issues.push(error.message))
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async value => { window.copiedToken = value } } })
  })
  // Intercept the local agent navigation so the test never contacts a real agent.
  await page.context().route('http://127.0.0.1:18765/**', route =>
    route.fulfill({ contentType: 'text/html', body: '<title>Mock local agent</title>' }))
  const openAgent = async (ticketIndex) => {
    const [tab] = await Promise.all([
      page.context().waitForEvent('page'),
      page.getByRole('button', { name: 'Подключить старую версию Sync', exact: true }).click(),
    ])
    await tab.waitForURL('http://127.0.0.1:18765/#connect=*')
    assert.equal(tab.url(), 'http://127.0.0.1:18765/#connect=' + tickets[ticketIndex])
    assert.equal(await tab.evaluate(() => window.opener), null)
    await tab.close()
  }
  await page.route('**/api/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    let response
    if (url.pathname === '/api/auth/me') response = { user: { id: 'test', username: 'test', role }, csrf_token: 'test-csrf' }
    else if (url.pathname === '/api/publications') response = { competitions: [first, second] }
    else if (url.pathname === '/api/files') response = { files: [] }
    else if (url.pathname === '/api/athletes/live/system-key') {
      assert.equal(role, 'admin')
      if (request.method() === 'GET') response = { configured: systemConfigured }
      else {
        assert.equal(request.headers()['x-csrf-token'], 'test-csrf')
        if (request.method() === 'POST') {
          systemConfigured = true
          response = { configured: true, token: String(++systemCreated).padStart(43, 'S') }
        } else if (request.method() === 'DELETE') {
          systemConfigured = false
          systemRevoked++
          response = { configured: false }
        } else throw new Error('Unexpected system key method')
      }
    }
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
  await page.getByRole('button', { name: 'Системные параметры' }).click()
  await page.getByText('Общий ключ ещё не создан', { exact: true }).waitFor()
  const createSystem = page.getByRole('button', { name: 'Создать общий ключ' })
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.dismiss()), createSystem.click()])
  assert.equal(systemCreated, 0)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.accept()), createSystem.click()])
  const systemKey = page.getByLabel('Общий ключ — показывается только сейчас')
  await systemKey.waitFor()
  assert.equal(await systemKey.inputValue(), 'S'.repeat(42) + '1')
  await page.getByRole('button', { name: 'Скопировать общий ключ' }).click()
  await page.getByRole('button', { name: 'Ключ скопирован', exact: true }).waitFor()
  assert.equal(await page.evaluate(() => window.copiedToken), 'S'.repeat(42) + '1')
  assert.equal(await page.getByRole('link', { name: 'Открыть SwimTab Sync' }).getAttribute('href'), 'http://127.0.0.1:18765/')
  assert.equal(await page.getByRole('link', { name: 'Скачать установщик 0.2.6 для Windows' }).getAttribute('href'), 'https://github.com/lordcod/file-share-traefik/releases/download/swimtab-sync-v0.2.6/SwimTab-Sync-Setup.exe')
  await page.getByRole('button', { name: 'Публикации', exact: true }).click()
  await page.getByRole('button', { name: 'Системные параметры' }).click()
  await page.getByText('Общий ключ настроен', { exact: true }).waitFor()
  assert.equal(await systemKey.count(), 0, 'GET must not retrieve plaintext key')
  const replaceSystem = page.getByRole('button', { name: 'Заменить общий ключ' })
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.dismiss()), replaceSystem.click()])
  assert.equal(systemCreated, 1)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.accept()), replaceSystem.click()])
  await systemKey.waitFor()
  assert.equal(await systemKey.inputValue(), 'S'.repeat(42) + '2')
  const revokeSystem = page.getByRole('button', { name: 'Отозвать общий ключ' })
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.dismiss()), revokeSystem.click()])
  assert.equal(systemRevoked, 0)
  await page.getByRole('button', { name: 'Публикации', exact: true }).click()
  await page.getByRole('button', { name: /Кубок Водный/ }).click()
  await page.getByRole('tab', { name: 'Мой старт' }).click()
  assert.equal(await page.getByRole('button', { name: /Из файла LENEX/ }).getAttribute('aria-pressed'), 'true')
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  const [direct] = await Promise.all([page.context().waitForEvent('page'), page.getByRole('link', { name: 'Открыть SwimTab Sync', exact: true }).click()])
  await direct.waitForURL('http://127.0.0.1:18765/')
  assert.equal(await direct.evaluate(() => window.opener), null)
  await direct.close()
  assert.equal(connects, 0, 'common key path must not issue an event-specific ticket')
  const download = page.getByRole('link', { name: /Скачать SwimTab Sync.*для Windows/ })
  await download.waitFor()
  assert.equal(await download.getAttribute('href'),
    'https://github.com/lordcod/file-share-traefik/releases/download/swimtab-sync-v0.2.6/SwimTab-Sync-Setup.exe')
  assert.equal(await page.getByText('URL синхронизации', { exact: true }).isVisible(), false)
  const name = page.getByLabel('Название соревнования в Meet Manager', { exact: true })
  await page.getByText('Настройки подключения (старые версии)', { exact: true }).click()
  await name.fill('Название из Meet Manager')
  await page.getByRole('button', { name: /Из файла LENEX/ }).click()
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  await page.getByText('Настройки подключения (старые версии)', { exact: true }).click()
  assert.equal(await name.inputValue(), 'Название из Meet Manager')
  assert.equal(created, 0)
  assert.equal(connects, 0)
  await openAgent(0)
  assert.equal(connects, 1)
  assert.equal(created, 0)
  assert.equal(revoked, 0)
  assert.equal(await page.locator('a[href^="swimtab-sync:"], a[href*="#connect="]').count(), 0)
  assert.equal(await page.getByText('Запрос на открытие отправлен', { exact: true }).count(), 0)
  assert.equal(await page.getByText('Страница ещё не опубликована', { exact: true }).isVisible(), true)
  await page.clock.runFor(181000)
  await openAgent(1)
  assert.equal(connects, 2)
  await page.getByRole('button', { name: 'Создать ключ', exact: true }).click()
  const token = page.getByLabel('Ключ — показывается только сейчас')
  await token.waitFor()
  assert.equal(await token.inputValue(), 'test-token-1')
  await page.getByRole('button', { name: 'Скопировать ключ', exact: true }).click()
  await page.getByRole('button', { name: 'Ключ скопирован', exact: true }).waitFor()
  assert.equal(await page.evaluate(() => window.copiedToken), 'test-token-1')
  await openAgent(2)
  assert.equal(connects, 3)
  assert.equal(created, 1, 'Preparing connect must not rotate existing key')
  assert.equal(revoked, 0)
  assert.equal(await token.inputValue(), 'test-token-1')
  assert.equal(await page.locator('a[href*="test-token-1"], a[href*="#connect="]').count(), 0)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.dismiss()), page.getByRole('button', { name: 'Заменить ключ', exact: true }).click()])
  assert.equal(created, 1)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.accept()), page.getByRole('button', { name: 'Заменить ключ', exact: true }).click()])
  await page.waitForFunction(() => document.getElementById('maker-live-token')?.value === 'test-token-2')
  await page.getByRole('button', { name: /Кубок Зимний/ }).click()
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  await page.getByText('Страница ещё не опубликована', { exact: true }).waitFor()
  await page.getByText('Настройки подключения (старые версии)', { exact: true }).click()
  assert.equal(await name.inputValue(), second.title)
  assert.equal(await token.count(), 0)
  assert.equal(await page.locator('a[href*="#connect="]').count(), 0)
  await page.getByRole('button', { name: /Кубок Водный/ }).click()
  await page.getByText('Страница ещё не опубликована', { exact: true }).waitFor()
  assert.equal(await page.getByRole('button', { name: /Непрерывно Live Info/ }).getAttribute('aria-pressed'), 'true')
  await page.getByRole('link', { name: 'Открыть SwimTab Sync', exact: true }).waitFor()
  assert.equal(await page.getByRole('button', { name: 'Заменить ключ' }).isVisible(), false)
  await page.getByText('Настройки подключения (старые версии)', { exact: true }).click()
  assert.equal(await name.inputValue(), 'Название из Meet Manager')
  assert.equal(await token.count(), 0)
  bound = true
  published = true
  lastSeen = new Date(await page.evaluate(() => Date.now())).toISOString()
  await page.getByRole('button', { name: 'Обновить состояние' }).click()
  await page.getByText('Страница опубликована', { exact: true }).waitFor()
  const publicationStatus = page.getByRole('region', { name: 'Состояние публикации' })
  assert.match(await publicationStatus.innerText(), /Текущий источник: Live Info/)
  assert.match(await publicationStatus.innerText(), /Последнее обновление:/)
  assert.doesNotMatch(await publicationStatus.innerText(), /сигнал|ключ|агент/i)
  await page.clock.runFor(130000)
  assert.doesNotMatch(await publicationStatus.innerText(), /сигнал|ключ|агент/i)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.dismiss()), page.getByRole('button', { name: 'Отозвать ключ соревнования', exact: true }).click()])
  assert.equal(revoked, 0)
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.accept()), page.getByRole('button', { name: 'Отозвать ключ соревнования', exact: true }).click()])
  await page.getByRole('button', { name: 'Создать ключ', exact: true }).waitFor()
  await page.getByText('Страница опубликована', { exact: true }).waitFor()
  assert.ok(await page.locator('.athlete-maker').evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'Narrow panel must not overflow')
  assert.equal(created, 2)
  assert.equal(revoked, 1)
  assert.equal(connects, 3)
  await page.getByRole('button', { name: 'Системные параметры' }).click()
  await page.getByText('Общий ключ настроен', { exact: true }).waitFor()
  await Promise.all([page.waitForEvent('dialog').then(dialog => dialog.accept()), revokeSystem.click()])
  await page.getByText('Общий ключ ещё не создан', { exact: true }).waitFor()
  assert.equal(systemRevoked, 1)
  assert.equal(await systemKey.count(), 0)
  role = 'viewer'
  await page.goto(`http://127.0.0.1:${port}/?role-test=1#settings`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('heading', { name: /Соревнования/ }).waitFor()
  assert.equal(await page.getByRole('button', { name: 'Системные параметры' }).count(), 0)
  assert.equal(await page.getByRole('heading', { name: 'Общий ключ SwimTab Sync' }).count(), 0)
  assert.deepEqual(issues, [])
  console.log('Panel: admin-only system key lifecycle, direct local browser, legacy tickets and manual key, publication isolation, simplified status, narrow layout')
} finally {
  await browser.close()
}
