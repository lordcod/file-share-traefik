/* Panel integration: Live Info token lifecycle against mocked authorized API. */
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const port = process.env.PANEL_PORT || '4177'
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : undefined)
const browser = await chromium.launch({ headless: true, ...(chrome ? { executablePath: chrome } : {}) })
const page = await browser.newPage()
const issues = []
const first = {
  id: '2026/GNP/01', year: 2026, series: 'GNP', code: '01', title: 'Кубок Водный',
  url: '/2026/GNP/01/index.html', sessionDates: ['2026-12-25'], sourceUpdatedAtLocal: null,
}
const second = { ...first, id: '2026/GNP/02', code: '02', title: 'Кубок Зимний', url: '/2026/GNP/02/index.html' }
const tokens = new Map()
let created = 0, revoked = 0
try {
  page.on('pageerror', error => issues.push(error.message))
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async value => { window.copiedToken = value } } })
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
      response = { published: false, url: '/' + id + '/athletes.html', source: null, updated_at: null, revision: null, live_connected: tokens.has(id), live_expected_name: tokens.get(id)?.expected_name ?? null }
    } else if (url.pathname === '/api/athletes/live/token') {
      assert.equal(request.method(), 'POST')
      const body = request.postDataJSON()
      assert.equal(body.publication_id, first.id)
      assert.equal(body.expected_name, 'Название из Meet Manager')
      response = { ...body, token: 'test-token-' + ++created }
      tokens.set(body.publication_id, response)
    } else if (url.pathname === '/api/athletes/live/revoke') {
      assert.equal(request.method(), 'POST')
      assert.deepEqual(request.postDataJSON(), { publication_id: first.id })
      tokens.delete(first.id)
      revoked++
      response = { revoked: true }
    } else throw new Error('Unexpected API request: ' + url.pathname)
    await route.fulfill({ json: response })
  })
  await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: /Кубок Водный/ }).click()
  await page.getByRole('tab', { name: 'Мой старт' }).click()
  assert.equal(await page.getByRole('button', { name: /LENEX Из файла/ }).getAttribute('aria-pressed'), 'true')
  await page.getByRole('button', { name: /Live Info Из Meet Manager/ }).click()
  const name = page.getByLabel('Название соревнования', { exact: true })
  await name.fill('Название из Meet Manager')
  await page.getByRole('button', { name: 'Создать токен', exact: true }).click()
  await page.getByText('Токен настроен. Это не подтверждает, что агент сейчас запущен.').waitFor()
  const token = page.getByLabel('Токен — показывается только сейчас')
  assert.equal(await token.inputValue(), 'test-token-1')
  await page.getByRole('button', { name: 'Копировать', exact: true }).click()
  await page.getByRole('button', { name: 'Скопировано', exact: true }).waitFor()
  assert.equal(await page.evaluate(() => window.copiedToken), 'test-token-1')
  await page.getByRole('button', { name: 'Создать новый токен', exact: true }).click()
  await page.waitForFunction(() => document.getElementById('maker-live-token')?.value === 'test-token-2')
  await page.getByRole('button', { name: /Кубок Зимний/ }).click()
  await page.getByRole('button', { name: /Live Info Из Meet Manager/ }).click()
  await page.getByText('Токен не настроен.', { exact: true }).waitFor()
  assert.equal(await name.inputValue(), second.title)
  assert.equal(await token.count(), 0)
  await page.getByRole('button', { name: /Кубок Водный/ }).click()
  await page.getByRole('button', { name: /Live Info Из Meet Manager/ }).click()
  await page.getByText('Токен настроен. Это не подтверждает, что агент сейчас запущен.').waitFor()
  assert.equal(await name.inputValue(), 'Название из Meet Manager')
  assert.equal(await token.count(), 0)
  await page.getByRole('button', { name: 'Отключить Live Info', exact: true }).click()
  await page.getByText('Токен не настроен.', { exact: true }).waitFor()
  assert.equal(created, 2)
  assert.equal(revoked, 1)
  assert.deepEqual(issues, [])
  console.log('Panel: equal sources, token creation, copy, rotation, publication isolation, revocation')
} finally {
  await browser.close()
}
