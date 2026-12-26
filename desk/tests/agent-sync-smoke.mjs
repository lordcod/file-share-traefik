// Exercise the actual Sync UI against a local, in-memory FTP session.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { chromium } from 'playwright'

const html = readFileSync(new URL('../../syncagent/agent_ui.html', import.meta.url), 'utf8')
  .replaceAll('__CSRF__', 'local-test')
const version = readFileSync(new URL('../../syncagent/VERSION', import.meta.url), 'utf8').trim()
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || undefined })
try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 844 } })
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const dates = ['2026-12-27']
    const catalog = ['Кубок', 'Первенство'].map((Title, i) => ({
      ID: '2026/TEST/0' + (i + 1), Title, SessionDates: dates,
    }))
    const first = catalog[0].ID
    const state = { Phase: 'idle', Source: 'http://127.0.0.1:3001', Username: '' }
    const posts = []
    await page.route('**/*', async route => {
      const req = route.request()
      const path = new URL(req.url()).pathname
      if (path === '/') return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html })
      if (path === '/favicon.ico') return route.fulfill({ status: 204 })
      if (path === '/updates/status') return route.fulfill({ json: { Version: version, Installed: true } })
      if (path === '/state') return route.fulfill({ json: state })
      assert.equal(req.method(), 'POST')
      assert.equal(req.headers()['x-csrf-token'], 'local-test')
      const body = req.postDataJSON()
      posts.push(path)
      switch (path) {
        case '/login':
          assert.deepEqual(body, { Username: 'demo', Password: 'local-only' })
          Object.assign(state, { Username: body.Username, Phase: 'ready', SourceReady: true,
            SourceVerified: true, Meet: { Name: 'Кубок', Dates: dates }, Fingerprint: 'demo',
            Catalog: catalog, Matches: [first], Selected: first })
          break
        case '/target':
          state.Manual = body.Manual
          state.Selected = body.Manual ? body.PublicationID : first
          break
        case '/start':
          assert.equal(body.PublicationID, first)
          state.Phase = 'running'
          break
        case '/stop': state.Phase = 'stopped'; break
        case '/exit': return route.fulfill({ json: { ok: true } })
        default: throw new Error('Unexpected request ' + path)
      }
      await route.fulfill({ json: state })
    })
    await page.goto('http://127.0.0.1:18765/')
    const el = id => page.locator('#' + id)
    await el('user').fill('demo')
    await el('password').fill('local-only')
    await el('signin').click()
    await el('manual').click()
    assert.equal(await el('password').inputValue(), '')
    await el('pick').selectOption(catalog[1].ID)
    await page.locator('#publication', { hasText: 'Первенство' }).waitFor()
    assert.match(await el('automaticMatch').innerText(), /Кубок/)
    await el('auto').click()
    await el('pick').waitFor({ state: 'hidden' })
    await el('action').click()
    await page.getByRole('button', { name: 'Остановить', exact: true }).waitFor()
    assert.equal(await el('manual').isDisabled(), true)
    await el('action').click()
    await page.getByText('Синхронизация остановлена', { exact: true }).waitFor()
    await el('settings').click()
    await page.getByText('Запуск и обновления', { exact: true }).click()
    await el('autoUpdateHint').waitFor()
    assert.equal(await el('autoUpdate').count(), 0)
    page.once('dialog', dialog => dialog.accept())
    await el('exit').click()
    await page.getByText('Sync завершил работу', { exact: true }).waitFor()
    assert.deepEqual(posts, ['/login', '/target', '/target', '/target', '/start', '/stop', '/exit'])
    assert.deepEqual(errors, [])
    await page.close()
  }
} finally {
  await browser.close()
}
