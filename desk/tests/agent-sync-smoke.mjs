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
  Catalog: [{ ID: '2026/TEST/01', Title: 'Мандариновый заплыв', Year: 2026, SessionDates: ['2026-12-27'] }],
  Matches: ['2026/TEST/01'], Selected: '2026/TEST/01', Phase: 'failed',
  Message: 'Синхронизация остановлена. Сервер отклонил данные HTTP 422.',
  ErrorCode: 422, SourceVerified: true, RunMeet: 'Мандариновый заплыв',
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
  if (req.url === '/start' && req.method === 'POST') {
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
    const sourceBox = await page.getByText('1. Источник').boundingBox()
    assert(statusBox && sourceBox && statusBox.y < sourceBox.y, 'status must be visible before technical setup')
    assert.equal(await page.locator('#statusCard #exit').isVisible(), true)
    assert.equal(await page.locator('#statusCard #exit').isEnabled(), true)
    await page.screenshot({ path: `${dir}/agent-sync-${label}-failed.png`, fullPage: true })

    // A rejected local start must not silently erase the operator's key.
    await page.locator('#token').fill('x'.repeat(43))
    assert.equal(await page.locator('#start').isEnabled(), true)
    await page.locator('#start').click()
    await page.locator('#error').getByText(/Ключ не принят/).waitFor()
    assert.equal(await page.locator('#token').inputValue(), 'x'.repeat(43))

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
  }
  console.log('PASS: status / stop / exit confirmation / CSRF / one-shot shutdown / network recovery at 390px and desktop')
} finally {
  if (browser) await browser.close()
  await new Promise((resolveClose) => server.close(resolveClose))
}
