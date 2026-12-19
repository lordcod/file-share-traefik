import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { existsSync } from 'node:fs'

const port = process.env.PANEL_PORT || '4177'
const fallbackChrome = process.platform === 'win32' ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' : '/usr/bin/google-chrome'
const executablePath = process.env.CHROME_PATH || (existsSync(fallbackChrome) ? fallbackChrome : undefined)
const browser = await chromium.launch({ headless: true, executablePath })
const permissions = { create: true, replace: true, mkdir: false, delete: false, rename: false }
const admin = { id: 1, username: 'admin', display_name: 'Администратор', role: 'admin', active: true, is_root: true }
const publisher = { id: 2, username: 'publisher', display_name: 'Секретарь', role: 'ftp', active: true }
const competitions = [
  { id: '2026/GNP/03', year: 2026, series: 'GNP', code: '03', title: 'Первенство ГНП', url: '/2026/GNP/03/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2027/KIS/01', year: 2027, series: 'KIS', code: '01', title: 'Кисловодск', url: '/2027/KIS/01/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
]
let users = [admin, publisher]
let rules = [{ id: 1, user_id: 2, scope_prefix: '/2026/GNP', pattern: '^/2026/GNP/[^/]+/.*$', effect: 'allow', permissions }]
let authenticated = false
let failCatalog = false
let audit = [{ id: 1, username: 'publisher', operation: 'replace', allowed: false, detail: 'Rule denied', source: 'ftp', created_at: '2026-12-18T16:30:00Z', path: '/2026/GNP/03/index.html' }]
const errors = []
const requests = []
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 } })
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/api/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.slice(4)
    const method = request.method()
    const body = request.postData() ? request.postDataJSON() : undefined
    // Test CSRF on every authenticated write without recording passwords.
    requests.push({ path, method })
    const reply = (json, status = 200) => route.fulfill({ json, status })
    if (path === '/auth/login') {
      if (body.username !== 'admin' || body.password !== 'test-login') return reply({ detail: 'Invalid credentials' }, 401)
      authenticated = true
      return reply({ user: admin, csrf_token: 'test-csrf-token' })
    }
    if (!authenticated) return reply({ detail: 'Authentication required' }, 401)
    if (method !== 'GET' && request.headers()['x-csrf-token'] !== 'test-csrf-token') return reply({ detail: 'Invalid CSRF token' }, 403)
    if (path === '/auth/me') return reply({ user: admin, csrf_token: 'test-csrf-token' })
    if (path === '/auth/logout') { authenticated = false; return reply({ ok: true }) }
    if (path === '/publications') return failCatalog ? reply({ detail: 'Catalog unavailable' }, 503) : reply({ schemaVersion: 1, generatedAt: '2026-12-18', competitions })
    if (path === '/files') {
      const directory = url.searchParams.get('path')
      return reply({ path: directory, files: directory.endsWith('/protocols') ? [{ name: 'result.html', path: directory + '/result.html', type: 'file', size: 20 }] : [{ name: 'protocols', path: directory + '/protocols', type: 'directory', size: null }, { name: 'index.html', path: directory + '/index.html', type: 'file', size: 128 }] })
    }
    if (path === '/users' && method === 'GET') return reply(users)
    if (path === '/users' && method === 'POST') {
      assert.equal(body.password.length >= 16, true)
      const user = { id: 3, username: body.username, display_name: body.display_name, role: body.role, active: body.active }
      users.push(user); return reply(user, 201)
    }
    if (path === '/users/3' && method === 'PATCH') { users = users.map(u => u.id === 3 ? { ...u, ...body } : u); return reply(users.find(u => u.id === 3)) }
    if (path === '/users/3/reset-password' && method === 'POST') { assert.equal(body.password.length >= 16, true); return reply({ ok: true }) }
    if (path === '/rules' && method === 'GET') return reply(rules)
    if (path === '/rules' && method === 'POST') {
      assert.equal(body.scope_prefix, '/')
      assert.equal(body.pattern, '^/[0-9]{4}/[^/]+/[^/]+/.*$')
      assert.equal(body.user_id, 3)
      const rule = { ...body, id: 2 }
      rules.push(rule); return reply(rule, 201)
    }
    if (/^\/rules\/\d+$/.test(path) && method === 'PATCH') {
      assert.equal('user_id' in body, false)
      const id = Number(path.split('/').pop())
      rules = rules.map(r => r.id === id ? { ...r, ...body } : r); return reply(rules.find(r => r.id === id))
    }
    if (path === '/rules/2' && method === 'DELETE') { rules = rules.filter(r => r.id !== 2); return reply({ ok: true }) }
    if (path === '/audit') return reply(audit)
    return reply({ detail: 'Unexpected endpoint ' + path }, 404)
  })
  await page.goto(`http://127.0.0.1:${port}/#access`)
  await page.getByRole('heading', { name: 'Вход в панель' }).waitFor()
  assert.equal(await page.locator('.permissions-table').count(), 0)
  await page.getByLabel('Логин', { exact: true }).fill('admin')
  await page.getByLabel('Пароль', { exact: true }).fill('bad')
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.getByRole('alert').waitFor()
  await page.getByLabel('Пароль', { exact: true }).fill('test-login')
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.getByRole('heading', { name: 'Матрица операций' }).waitFor()
  await page.getByRole('button', { name: /Администратор admin/ }).waitFor()
  assert.equal(await page.getByRole('button', { name: /Администратор admin/ }).isDisabled(), true)
  const mainAdminPermission = page.getByRole('button', { name: /Администратор: Заменять существующие файлы/ })
  assert.equal(await mainAdminPermission.isDisabled(), true)
  assert.equal(await mainAdminPermission.getAttribute('aria-pressed'), 'true')
  const toggle = page.getByRole('button', { name: /Секретарь: Заменять существующие файлы/ })
  await toggle.waitFor()
  assert.equal(await toggle.getAttribute('aria-pressed'), 'true')
  await toggle.click()
  await page.getByText('Правило сохранено', { exact: true }).waitFor()
  assert.equal(await toggle.getAttribute('aria-pressed'), 'false')
  assert.equal(await page.locator('.below-matrix').count(), 0)
  await page.getByRole('button', { name: 'Пользователь', exact: true }).click()
  assert.equal(await page.getByLabel('Роль', { exact: true }).count(), 0)
  await page.getByLabel('Имя пользователя').fill('Новый секретарь')
  await page.getByLabel('Логин', { exact: true }).fill('new-secretary')
  await page.getByLabel(/Пароль \(от 16/).fill('test-only-password-123')
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  await page.getByRole('button', { name: /Новый секретарь new-secretary/ }).waitFor()
  assert.equal(await page.getByRole('button', { name: 'Добавить доступ' }).count(), 0)
  await page.getByRole('button', { name: /Новый секретарь: Добавлять новые файлы/ }).click()
  await page.getByLabel('Год', { exact: true }).selectOption('*')
  await page.getByLabel('Серия', { exact: true }).selectOption('KIS')
  assert.equal(await page.getByLabel('Соревнование', { exact: true }).locator('option[value="01"]').count(), 1)
  await page.getByLabel('Серия', { exact: true }).selectOption('*')
  assert.equal(await page.getByLabel('Соревнование', { exact: true }).inputValue(), '')
  await page.getByLabel('Соревнование', { exact: true }).selectOption('*')
  await page.getByLabel('Добавлять новые файлы', { exact: true }).check()
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  await page.getByRole('button', { name: 'Все годы / Все серии', exact: true }).waitFor()
  await page.getByRole('button', { name: 'Все годы / Все серии', exact: true }).click()
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  await page.getByText('Изменения сохранены', { exact: true }).waitFor()
  await page.getByRole('button', { name: 'Сменить пароль: Новый секретарь', exact: true }).click()
  await page.getByLabel(/Новый пароль для/).fill('test-only-password-456')
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click()
  await page.getByText('Изменения сохранены', { exact: true }).waitFor()
  await page.getByRole('button', { name: 'Все годы / Все серии', exact: true }).click()
  await page.getByRole('button', { name: 'Удалить правило', exact: true }).click()
  await page.getByRole('button', { name: 'Удалить правило', exact: true }).click()
  await page.getByText('Изменения сохранены', { exact: true }).waitFor()
  assert.equal(rules.length, 1)
  await page.getByRole('button', { name: /Публикации/ }).click()
  await page.getByRole('button', { name: /Первенство ГНП/ }).waitFor()
  await page.getByRole('button', { name: 'protocols' }).click()
  await page.locator('.file-entry').filter({ hasText: 'result.html' }).waitFor()
  await page.getByRole('button', { name: '← Назад' }).click()
  await page.getByRole('button', { name: 'protocols' }).waitFor()
  failCatalog = true
  await page.getByRole('button', { name: 'Обновить', exact: true }).click()
  await page.getByText(/Не удалось обновить каталог/).waitFor()
  assert.equal(await page.locator('.publication-row').count(), 2)
  await page.getByRole('button', { name: /События/ }).click()
  await page.locator('.event-item').waitFor()
  assert.equal(await page.locator('.event-item').count(), 1)
  assert.equal(await page.getByText('Демонстрационные записи.').count(), 0)
  audit = []
  await page.getByRole('button', { name: 'Обновить', exact: true }).click()
  await page.getByRole('heading', { name: 'Пока нет событий' }).waitFor()
  await page.getByRole('button', { name: 'Выйти' }).click()
  await page.getByRole('heading', { name: 'Вход в панель' }).waitFor()
  await page.reload()
  await page.getByRole('heading', { name: 'Вход в панель' }).waitFor()
  assert.equal(await page.locator('.event-item').count(), 0)
  assert.ok(requests.some(r => r.path === '/rules/1' && r.method === 'PATCH'))
  assert.ok(requests.some(r => r.path === '/auth/logout' && r.method === 'POST'))
  assert.deepEqual(errors, [])
  console.log('Live smoke: auth, CSRF, users, rule CRUD, wildcards, files, catalog error, audit and logout passed')
} finally { await browser.close() }
