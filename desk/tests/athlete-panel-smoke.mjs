/* Panel integration: browser-controlled automatic update, mocked authorized API. */
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const port = process.env.PANEL_PORT || '4177'
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : undefined)
const browser = await chromium.launch({ headless: true, ...(chrome ? { executablePath: chrome } : {}) })
const page = await browser.newPage()
const issues = []
const publication = {
  id: '2026/GNP/01', year: 2026, series: 'GNP', code: '01', title: 'Кубок Водный',
  url: '/2026/GNP/01/index.html', sessionDates: ['2026-12-25'], sourceUpdatedAtLocal: null,
}
let checks = 0, publications = 0
const summary = () => ({
  name: checks === 3 ? 'Другие соревнования' : publication.title, city: 'Казань',
  dates: '25.12.2026', athletes: 2, races: checks, events: 2,
  results: 0, result_records: 0, relay_starts: 0, heat_times: 1, warnings: [],
})
try {
  page.on('pageerror', error => issues.push(error.message))
  await page.addInitScript(() => {
    window.testExport = new File(['version 1'], 'test.lef', { lastModified: 1 })
    window.showOpenFilePicker = async () => [{ getFile: async () => window.testExport }]
  })
  await page.route('**/api/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    let response
    if (path === '/api/auth/me') response = { user: { id: 'test', username: 'test', role: 'admin' }, csrf_token: 'test-csrf' }
    else if (path === '/api/publications') response = { competitions: [publication] }
    else if (path === '/api/files') response = { files: [{ name: 'index.html', path: publication.url }] }
    else if (path === '/api/athletes/status') response = { published: publications > 0, url: publication.url.replace('index.html', 'athletes.html') }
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
      response = { published: true, summary: summary(), url: publication.url.replace('index.html', 'athletes.html') }
    } else throw new Error('Unexpected API request: ' + path)
    await route.fulfill({ json: response })
  })
  await page.clock.install()
  await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('tab', { name: 'Мой старт' }).click()
  await page.getByRole('button', { name: 'Выбрать файл для автообновления' }).click()
  await page.getByText('25.12.2026 · Казань').waitFor()
  await page.getByRole('button', { name: 'Опубликовать страницу' }).click()
  await page.getByRole('button', { name: 'Включить автообновление' }).click()
  assert.equal(checks, 1)
  assert.equal(publications, 1)
  await page.clock.runFor(21000)
  assert.equal(checks, 1, 'Unchanged export must not be reuploaded')
  await page.evaluate(() => { window.testExport = new File(['version 2'], 'test.lef', { lastModified: 2 }) })
  await page.clock.runFor(21000)
  await page.getByText('Страница автоматически обновлена. Продолжаем следить за файлом.').waitFor()
  assert.equal(publications, 2)
  await page.evaluate(() => { window.testExport = new File(['version 3'], 'test.lef', { lastModified: 3 }) })
  await page.clock.runFor(21000)
  await page.getByText(/Автообновление остановлено: Название соревнования/).waitFor()
  assert.equal(checks, 3)
  assert.equal(publications, 2, 'Changed competition must never be published')
  assert.deepEqual(issues, [])
  console.log('Panel: single upload, reviewed publication, changed export, unchanged export, wrong competition rejected')
} finally {
  await browser.close()
}
