/* Panel integration: browser-controlled automatic update, mocked authorized API. */
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const port = process.env.PANEL_PORT || '4177'
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : undefined)
const browser = await chromium.launch({ headless: true, ...(chrome ? { executablePath: chrome } : {}) })
const page = await browser.newPage({ viewport: { width: 420, height: 900 } })
const issues = []
const publication = {
  id: '2026/GNP/01', year: 2026, series: 'GNP', code: '01', title: 'Кубок Водный',
  url: '/2026/GNP/01/index.html', sessionDates: ['2026-12-25'], sourceUpdatedAtLocal: null,
}
let checks = 0, publications = 0
let source = null, connected = false
const summary = () => ({
  name: checks === 4 ? 'Другие соревнования' : publication.title, city: 'Казань',
  dates: '25.12.2026', athletes: 2, races: checks, events: 2,
  results: 0, result_records: 0, relay_starts: 0, heat_times: 1, warnings: [],
})
try {
  page.on('pageerror', error => issues.push(error.message))
  await page.addInitScript(() => {
    window.testExport = new File(['version 2'], 'test.lef', { lastModified: 2 })
    window.showOpenFilePicker = async () => [{ getFile: async () => window.testExport }]
  })
  await page.route('**/api/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    let response
    if (path === '/api/auth/me') response = { user: { id: 'test', username: 'test', role: 'admin' }, csrf_token: 'test-csrf' }
    else if (path === '/api/publications') response = { competitions: [publication] }
    else if (path === '/api/files') response = { files: [{ name: 'index.html', path: publication.url }] }
    else if (path === '/api/athletes/status') response = { published: publications > 0, url: publication.url.replace('index.html', 'athletes.html'), source, updated_at: publications ? '2026-12-25T10:00:00Z' : null, live_connected: connected }
    else if (path === '/api/athletes/check') {
      const body = request.postDataJSON()
      assert.equal(body.publication_id, publication.id)
      assert.equal(Buffer.from(body.content_base64, 'base64').toString(), `version ${checks + 1}`)
      checks++
      response = { summary: summary(), publication_name: publication.title, review_id: 'review-' + checks }
    } else if (path === '/api/athletes/publish') {
      const body = request.postDataJSON()
      assert.deepEqual(body, { publication_id: publication.id, review_id: 'review-' + checks })
      publications++
      source = 'lenex'
      response = { published: true, summary: summary(), url: publication.url.replace('index.html', 'athletes.html') }
    } else throw new Error('Unexpected API request: ' + path)
    await route.fulfill({ json: response })
  })
  await page.clock.install()
  await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('tab', { name: 'Мой старт' }).click()
  await page.getByText('Страница ещё не опубликована').waitFor()
  assert.equal(await page.getByRole('button', { name: 'Системные параметры' }).count(), 0)
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  assert.equal(await page.getByRole('link', { name: 'Открыть SwimTab Sync' }).getAttribute('href'),
    'http://127.0.0.1:18765/')
  const download = page.getByRole('link', { name: /Скачать SwimTab Sync/ })
  const version = (await download.innerText()).match(/\d+\.\d+\.\d+/)[0]
  assert.equal(await download.getAttribute('href'),
    `https://github.com/lordcod/file-share-traefik/releases/download/swimtab-sync-v${version}/SwimTab-Sync-Setup-${version}.exe`)
  await page.getByRole('button', { name: /Из файла LENEX/ }).click()
  assert.equal(await page.getByRole('button', { name: 'Опубликовать страницу' }).count(), 0)
  await page.getByLabel('Выбрать файл LENEX').setInputFiles({ name: 'first.lef', mimeType: 'application/xml', buffer: Buffer.from('version 1') })
  await page.getByText('25.12.2026 · Казань').waitFor()
  assert.equal(publications, 0, 'Choosing file only previews')
  await page.getByRole('button', { name: 'Опубликовать страницу' }).click()
  await page.getByText('Данные успешно опубликованы.').waitFor()
  await page.getByText('Текущий источник:').waitFor()
  assert.equal(publications, 1)
  assert.equal(await page.getByRole('link', { name: 'Открыть', exact: true }).count(), 1)
  // An existing Sync connection must survive LENEX updates.
  connected = true
  await page.getByRole('button', { name: 'Обновить состояние' }).click()
  await page.getByText('Автообновление файла (по желанию)', { exact: true }).click()
  await page.getByRole('button', { name: 'Выбрать файл для автообновления' }).click()
  await page.getByText('25.12.2026 · Казань').waitFor()
  await Promise.all([
    page.waitForEvent('dialog').then(dialog => {
      assert.match(dialog.message(), /SwimTab Sync продолжает работать/)
      return dialog.accept()
    }),
    page.getByRole('button', { name: 'Обновить страницу', exact: true }).click(),
  ])
  await page.getByRole('button', { name: 'Включить автообновление' }).click()
  assert.equal(checks, 2)
  assert.equal(publications, 2)
  page.once('dialog', dialog => dialog.dismiss())
  await page.getByRole('button', { name: /Непрерывно Live Info/ }).click()
  assert.equal(await page.getByRole('button', { name: /Из файла LENEX/ }).getAttribute('aria-pressed'), 'true')
  await page.clock.runFor(21000)
  assert.equal(checks, 2, 'Unchanged export must not be reuploaded')
  await page.evaluate(() => { window.testExport = new File(['version 3'], 'test.lef', { lastModified: 3 }) })
  await page.clock.runFor(21000)
  await page.getByText('Страница автоматически обновлена. Продолжаем следить за файлом.').waitFor()
  assert.equal(publications, 3)
  assert.equal(connected, true, 'LENEX must preserve the connection')
  // Only a real change of published source stops the watcher automatically.
  source = 'live-info'
  await page.clock.runFor(16000)
  await page.getByText('Автообновление остановлено: источник публикации изменился.').waitFor()
  source = 'lenex'
  await page.getByRole('button', { name: 'Обновить состояние' }).click()
  await page.getByRole('button', { name: 'Включить автообновление' }).click()
  await page.evaluate(() => { window.testExport = new File(['version 4'], 'test.lef', { lastModified: 4 }) })
  await page.clock.runFor(21000)
  await page.getByText(/Автообновление остановлено: Название соревнования/).waitFor()
  assert.equal(checks, 4)
  assert.equal(publications, 3, 'Changed competition must never be published')
  assert.ok(await page.locator('.athlete-maker').evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'Narrow panel must not overflow')
  assert.deepEqual(issues, [])
  console.log('Panel: LENEX preserves connection, watched file updates with Sync connected, actual Live Info source stops watcher, changed competition rejected, narrow layout')
} finally {
  await browser.close()
}
