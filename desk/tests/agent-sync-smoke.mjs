/**
 * SwimTab Sync local UI scenario smoke. Standalone mocked localhost server,
 * no access to the real agent, Live Info, panel tokens or production APIs.
 * Run from desk: node tests/agent-sync-smoke.mjs
 */
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { readFileSync, mkdirSync, existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { chromium } from 'playwright'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const html = readFileSync(resolve(root, 'syncagent/agent_ui.html'), 'utf8').replaceAll('__CSRF__', 'mock-test-csrf')
const baseline = {
  Source: 'http://127.0.0.1:3001',
  Meet: { Name: 'Мандариновый заплыв', City: 'Мытищи', Dates: ['2026-12-27'], Number: '' },
  Catalog: [{ ID: '2026/TEST/01', Title: 'Мандариновый заплыв', Year: 2026, SessionDates: ['2026-12-27'] },
    ...Array.from({ length: 12 }, (_, i) => ({ ID: `2026/DEMO/${i + 1}`, Title: `Другой турнир ${i + 1}`, Year: 2026 }))],
  Matches: ['2026/TEST/01'], Selected: '2026/TEST/01', Phase: 'failed',
  Message: 'Синхронизация остановлена. Сервер отклонил данные HTTP 422.',
  ErrorCode: 422, SourceVerified: true, SourceReady: true, RunMeet: 'Мандариновый заплыв',
  RunPublication: 'Мандариновый заплыв',
  LastSuccess: '2026-12-25T20:28:26+03:00', LastContact: '2026-12-25T20:28:26+03:00',
  Revision: 'abc', Sent: 3, SavedPublication: '', RememberAvailable: true,
  StartupAvailable: true, ResumeEnabled: false, StartupEnabled: false, ConfigError: '',
}
let state = { ...baseline }
let offline = false
let exitRequests = 0
let stopRequests = 0
let exitCsrf = ''
let posts = []
let allowStart = false
const ticket = 't'.repeat(43)
const server = createServer(async (req, res) => {
  const headers = { 'Cache-Control': 'no-store', 'Content-Type': 'application/json; charset=utf-8' }
  if (req.url === '/' && req.method === 'GET') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
    res.end(html)
    return
  }
  if (req.url === '/state' && req.method === 'GET') {
    res.writeHead(offline ? 503 : 200, headers)
    res.end(offline ? '{}' : JSON.stringify(state))
    return
  }
  if (req.method === 'POST') {
    let raw = ''
    for await (const chunk of req) raw += chunk
    const body = JSON.parse(raw)
    posts.push({ path: req.url, body, csrf: req.headers['x-csrf-token'] })
    if (req.url === '/connect/preview') {
      if (['starting', 'running', 'retry', 'stopping'].includes(state.Phase)) {
        res.writeHead(400, headers)
        res.end(JSON.stringify({ error: 'Сначала остановите синхронизацию.' }))
        return
      }
      state = { ...state, PendingPublication: '2026/TEST/01', PendingName: 'Мандариновый заплыв', PendingReplace: true, PendingMatches: state.SourceVerified }
      res.writeHead(200, headers)
      res.end(JSON.stringify(state))
      return
    }
    if (req.url === '/connect/cancel') {
      state = { ...state, PendingPublication: '', PendingName: '', PendingReplace: false, PendingMatches: false }
      res.writeHead(200, headers)
      res.end(JSON.stringify(state))
      return
    }
    if (req.url === '/detect') {
      state = { ...state, Phase: 'ready', Message: 'Соревнование проверено.', SourceVerified: true, SourceReady: true, PendingMatches: !!state.PendingPublication }
      res.writeHead(200, headers)
      res.end(JSON.stringify(state))
      return
    }
  }
  if (req.url === '/start' && req.method === 'POST') {
    if (allowStart) {
      state = { ...state, Phase: 'starting', Message: 'Получаем первый снимок Live Info...', PendingPublication: '', PendingName: '', PendingReplace: false, PendingMatches: false }
      res.writeHead(200, headers)
      res.end(JSON.stringify(state))
      return
    }
    res.writeHead(400, headers)
    res.end(JSON.stringify({ error: 'Ключ не принят, повторите ввод.' }))
    return
  }
  if (req.url === '/stop' && req.method === 'POST') {
    stopRequests++
    state = { ...state, Phase: 'stopped', Message: 'Синхронизация остановлена.', ResumeEnabled: false }
    res.writeHead(200, headers)
    res.end(JSON.stringify(state))
    return
  }
  if (req.url === '/exit' && req.method === 'POST') {
    exitRequests++
    exitCsrf = req.headers['x-csrf-token']
    res.writeHead(200, headers)
    res.end('{"ok":true}')
    return
  }
  res.writeHead(404, headers)
  res.end('{}')
})

await new Promise((resolveListen) => server.listen(0, '127.0.0.1', resolveListen))
const url = `http://127.0.0.1:${server.address().port}/`
let browser
try {
  const chrome = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  const edge = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'
  const installed = [chrome, edge].find(existsSync)
  browser = await chromium.launch({ headless: true, ...(installed && { executablePath: installed }) })
  const dir = resolve(root, 'desk/.review')
  mkdirSync(dir, { recursive: true })
  for (const [label, viewport] of [
    ['desktop', { width: 1280, height: 900 }],
    ['mobile', { width: 390, height: 844 }],
  ]) {
    state = { ...baseline }
    offline = false
    exitRequests = 0
    stopRequests = 0
    exitCsrf = ''
    posts = []
    allowStart = false
    const page = await browser.newPage({ viewport })
    await page.goto(url)
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Остановлена с ошибкой')
    const phase = page.locator('#phase')
    assert.equal(await phase.getAttribute('data-state'), 'failed')
    assert.match(await page.locator('#message').innerText(), /422/)
    assert.match(await page.locator('#success').innerText(), /история/)
    assert.match(await page.locator('#runContext').innerText(), /Мандариновый заплыв/)
    assert.equal(await page.locator('#stop').isDisabled(), true)
    const statusBox = await page.locator('#statusCard').boundingBox()
    const targetBox = await page.getByText('Куда публиковать', { exact: true }).boundingBox()
    assert(statusBox && targetBox && statusBox.y < targetBox.y, 'status must be visible before publication selection')
    assert.equal(await page.locator('#statusCard #meetName').innerText(), baseline.Meet.Name)
    assert.equal(await page.locator('#source').isVisible(), false)
    assert.equal(await page.locator('#token').isVisible(), false)
    assert.equal(await page.locator('#remember, #resume, select').count(), 0)
    assert.equal(posts.length, 0, 'page load does not initiate a request to change state')
    assert.equal(await page.locator('#publication button').count(), 0, 'single exact match is shown only in the summary')
    assert.equal(await page.locator('#selectedTitle').innerText(), baseline.Meet.Name)
    assert.equal(await page.locator('#search').isVisible(), false)
    const summaryBox = await page.locator('#selectedPublication').boundingBox()
    const startBox = await page.locator('#start').boundingBox()
    assert(summaryBox && startBox && summaryBox.y < startBox.y, 'target must appear before Start')
    await page.getByRole('button', { name: 'Выбрать другое соревнование' }).click()
    assert.equal(await page.locator('#publication button').count(), 8)
    await page.getByRole('button', { name: 'Показать ещё' }).click()
    assert.equal(await page.locator('#publication button').count(), 13)
    await page.getByRole('textbox', { name: 'Поиск по каталогу' }).fill('DEMO/12')
    await page.getByRole('button', { name: /Другой турнир 12/ }).click()
    assert.equal(await page.locator('#selectedId').innerText(), '2026/DEMO/12')
    await page.getByRole('textbox', { name: 'Поиск по каталогу' }).fill('Мандариновый')
    await page.getByRole('button', { name: /Мандариновый заплыв/ }).click()
    assert.equal(posts.length, 0, 'search and selection are local-only')
    assert.equal(await page.locator('#statusCard #exit').isVisible(), true)
    assert.equal(await page.locator('#statusCard #exit').isEnabled(), true)
    await page.screenshot({ path: `${dir}/agent-sync-${label}-failed.png`, fullPage: true })

    // A rejected local start must not silently erase the operator's key.
    await page.getByText('Дополнительные настройки', { exact: true }).click()
    await page.locator('#token').fill('x'.repeat(43))
    assert.equal(await page.locator('#start').isEnabled(), true)
    await page.locator('#start').click()
    await page.locator('#error').getByText(/Ключ не принят/).waitFor()
    assert.equal(await page.locator('#token').inputValue(), 'x'.repeat(43))
    assert.deepEqual(posts.at(-1), { path: '/start', body: { PublicationID: '2026/TEST/01', Token: 'x'.repeat(43), Remember: true, Resume: true, ConfirmReplace: false }, csrf: 'mock-test-csrf' })

    state = { ...baseline, Phase: 'starting', ErrorCode: 0, Message: 'Получаем первый снимок Live Info...', LastContact: '' }
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Подключение', null, { timeout: 5000 })
    assert.match(await page.locator('#success').innerText(), /история/)
    state = { ...state, Phase: 'running', Message: 'Данные переданы. Ожидаем обновления.', LastContact: new Date().toISOString() }
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Синхронизируется', null, { timeout: 5000 })
    assert.match(await page.locator('#contact').innerText(), /подтверждение связи/)
    offline = true
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Статус неизвестен', null, { timeout: 5000 })
    assert.equal(await page.locator('#start').isDisabled(), true)
    offline = false
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Синхронизируется', null, { timeout: 5000 })

    await page.evaluate(value => { location.hash = 'connect=' + value }, ticket)
    await page.locator('#error').getByText(/Сначала остановите синхронизацию/).waitFor()
    assert.equal(new URL(page.url()).hash, '')
    assert.match(await page.locator('#error').innerText(), /Откройте подключение из панели/)
    assert.equal(stopRequests, 0, 'opening a ticket must not stop an active run')
    assert.equal(await page.locator('#pending').isVisible(), false)

    // Stop only suspends publishing; the local management page stays connected.
    await page.getByRole('button', { name: 'Остановить синхронизацию' }).click()
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Остановлена', null, { timeout: 5000 })
    assert.equal(stopRequests, 1)
    assert.equal(exitRequests, 0)
    assert.equal(await page.getByRole('button', { name: 'Завершить приложение' }).count(), 1)

    // Both future-start switches are disclosed, but neither is changed on exit.
    state = { ...state, Phase: 'ready', Message: 'Ожидает запуска.', ResumeEnabled: true, StartupEnabled: true }
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Ожидает запуска', null, { timeout: 5000 })
    await page.locator('#exit').click()
    const dialog = page.getByRole('dialog', { name: 'Завершить SwimTab Sync?' })
    await dialog.waitFor()
    assert.match(await page.locator('#exitDetails').innerText(), /Автовозобновление включено/)
    assert.match(await page.locator('#exitDetails').innerText(), /Автозапуск Windows включён/)
    const modalBox = await dialog.boundingBox()
    assert(modalBox && modalBox.x >= 0 && modalBox.x + modalBox.width <= viewport.width + 1)
    await dialog.getByRole('button', { name: 'Остаться' }).click()
    assert.equal(exitRequests, 0, 'cancel must not terminate the app')
    await page.locator('#exit').click()
    await page.keyboard.press('Escape')
    assert.equal(await dialog.isVisible(), false, 'Escape must dismiss the dialog')
    assert.equal(exitRequests, 0)
    await page.locator('#exit').click()
    await dialog.getByRole('button', { name: 'Завершить приложение' }).click()
    await page.waitForFunction(() => document.getElementById('phase')?.textContent === 'Агент закрыт')
    assert.equal(exitRequests, 1)
    assert.equal(exitCsrf, 'mock-test-csrf')
    assert.match(await page.locator('#message').innerText(), /Приложение завершено/)
    assert.equal(await page.locator('#exit').isDisabled(), true)
    assert.equal(await page.locator('#stop').isDisabled(), true)
    await page.waitForTimeout(1700)
    assert.equal(exitRequests, 1, 'completion must not issue a second exit')
    assert.equal(await phase.getAttribute('data-state'), 'exited')
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), true)
    await page.screenshot({ path: `${dir}/agent-sync-${label}-exited.png`, fullPage: true })
    await page.close()

    // Opening a ticket only previews it; blocked / mismatched source cannot start.
    state = { ...baseline, Phase: 'blocked', SourceReady: false, SourceVerified: true, Message: 'Данные Live Info противоречат друг другу.' }
    posts = []
    allowStart = true
    const connect = await browser.newPage({ viewport })
    await connect.goto(url + '#connect=' + ticket)
    await connect.locator('#pending').waitFor()
    assert.equal(new URL(connect.url()).hash, '')
    assert.equal(await connect.locator('body').innerText().then(s => s.includes(ticket)), false)
    assert.deepEqual(posts, [{ path: '/connect/preview', body: { Ticket: ticket }, csrf: 'mock-test-csrf' }])
    assert.equal(await connect.locator('#phase').innerText(), 'Данные не готовы')
    assert.equal(await connect.locator('#start').isDisabled(), true)
    assert.equal(await connect.locator('#detect').isVisible(), true)
    state = { ...state, Phase: 'ready', SourceReady: true, PendingMatches: false }
    await connect.locator('#pendingWarning').getByText(/Открыто другое соревнование/).waitFor()
    assert.equal(await connect.locator('#start').isDisabled(), true)
    await connect.getByRole('button', { name: 'Проверить снова' }).click()
    await connect.waitForFunction(() => !document.getElementById('start').disabled)
    assert.equal(posts.filter(p => p.path === '/start').length, 0)
    assert.equal(await connect.locator('#pendingName').innerText(), 'Мандариновый заплыв · 2026/TEST/01')
    await connect.locator('#start').click()
    const replace = connect.getByRole('dialog', { name: 'Заменить существующее подключение?' })
    await replace.waitFor()
    assert.equal(posts.filter(p => p.path === '/start').length, 0)
    await replace.getByRole('button', { name: 'Отмена' }).click()
    assert.equal(posts.filter(p => p.path === '/start').length, 0)
    await connect.locator('#start').click()
    await replace.getByRole('button', { name: 'Заменить и запустить' }).click()
    await connect.waitForFunction(() => document.getElementById('phase').textContent === 'Подключение')
    assert.deepEqual(posts.at(-1), { path: '/start', body: { PublicationID: '2026/TEST/01', Token: '', Remember: true, Resume: true, ConfirmReplace: true }, csrf: 'mock-test-csrf' })
    assert.equal(await connect.locator('#pending').isVisible(), false)
    assert.equal(await connect.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), true)
    await connect.close()

    // Invalid fragment is removed and not sent. Cancelling preview never starts.
    state = { ...baseline, Phase: 'ready', RememberAvailable: false }
    posts = []
    const cancel = await browser.newPage({ viewport })
    await cancel.goto(url + '#connect=invalid')
    await cancel.locator('#error').getByText(/недействительна/).waitFor()
    assert.equal(new URL(cancel.url()).hash, '')
    assert.equal(posts.length, 0)
    await cancel.evaluate(value => { location.hash = 'connect=' + value }, ticket)
    await cancel.locator('#pending').waitFor()
    await cancel.getByRole('button', { name: 'Отменить подключение' }).click()
    await cancel.locator('#pending').waitFor({ state: 'hidden' })
    assert.deepEqual(posts.map(p => p.path), ['/connect/preview', '/connect/cancel'])
    assert.equal(await cancel.locator('#catalogSearch').isVisible(), true)
    await cancel.close()
  }
  console.log('PASS: status / catalog search / manual key / ticket preview and cancellation / blocked and mismatched source / explicit replace / stop / exit / CSRF / network recovery at 390px and desktop')
} finally {
  if (browser) await browser.close()
  await new Promise((resolveClose) => server.close(resolveClose))
}
