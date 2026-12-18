import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from 'node:net'
import { chromium } from 'playwright'

const root = fileURLToPath(new URL('../..', import.meta.url))
const python = process.env.PANEL_TEST_PYTHON || (process.platform === 'win32' && existsSync(join(root, '.qa-venv/Scripts/python.exe')) ? join(root, '.qa-venv/Scripts/python.exe') : 'python')
const fixture = await mkdtemp(join(tmpdir(), 'swimtab-desk-qa-'))
const socket = createServer()
await new Promise((resolveListen, reject) => socket.once('error', reject).listen(0, '127.0.0.1', resolveListen))
const port = socket.address().port
await new Promise(resolveClose => socket.close(resolveClose))
const origin = 'http://127.0.0.1:' + port
const adminPassword = 'fixture-admin-password-only'
const accountPassword = 'fixture-publisher-password-only'
const child = spawn(python, [join(root, 'desk/tests/real-api-fixture.py'), fixture, String(port)], {
  cwd: root, env: { ...process.env, FTP_USER: 'qa-local-admin', FTP_PASSWORD: adminPassword, PANEL_DATABASE: join(fixture, 'state.sqlite3'), PANEL_TRUST_PROXY: '0' },
  stdio: ['ignore', 'ignore', 'pipe'],
})
let serverError = ''
child.stderr.on('data', chunk => { serverError += chunk.toString() })
let spawnError
child.on('error', error => { spawnError = error })
let browser
try {
  const deadline = Date.now() + 20000
  let ready = false
  while (Date.now() < deadline) {
    if (spawnError || child.exitCode !== null) throw new Error('Local test server failed to start: ' + (spawnError || serverError))
    try { if ((await fetch(origin + '/api/health')).ok) { ready = true; break } } catch {}
    await new Promise(resolveWait => setTimeout(resolveWait, 200))
  }
  assert.ok(ready, 'Local test backend did not become ready')
  const fallback = process.platform === 'win32' ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' : '/usr/bin/google-chrome'
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH || (existsSync(fallback) ? fallback : undefined) })
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  page.setDefaultTimeout(10000)
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  let userPosts = 0
  page.on('request', request => { if (new URL(request.url()).pathname === '/api/users' && request.method() === 'POST') userPosts++ })
  const button = name => page.getByRole('button', { name, exact: true })
  const select = name => page.getByLabel(name, { exact: true })
  const save = () => button('Сохранить').click()
  await page.goto(origin + '/#access')
  await page.getByRole('heading', { name: 'Вход в панель' }).waitFor()
  await select('Логин').fill('qa-local-admin')
  await select('Пароль').fill(adminPassword)
  await button('Войти').click()
  await page.getByText('qa-local-admin · основной FTP').waitFor()
  assert.equal(await page.locator('.permissions-table tbody tr').count(), 1)
  const rootPerm = page.getByRole('button', { name: /Administrator: Добавлять новые файлы/ })
  assert.equal(await rootPerm.isDisabled(), true)
  await button('Добавить доступ').click()
  await page.getByRole('heading', { name: 'Новый пользователь' }).waitFor()
  await select('Имя пользователя').fill('   ')
  await select('Логин').fill('секретарь')
  await page.getByLabel(/Пароль \(от 16/).fill(accountPassword)
  await save()
  await page.getByRole('alert').filter({ hasText: 'Имя:' }).waitFor()
  await select('Имя пользователя').fill('Секретарь')
  await save()
  await page.getByRole('alert').filter({ hasText: 'Логин:' }).waitFor()
  assert.equal(userPosts, 0)
  await select('Логин').fill('qa.publisher')
  await save()
  await page.getByRole('alert').filter({ hasText: 'Логин:' }).waitFor()
  assert.equal(userPosts, 0)
  await select('Логин').fill('qa-publisher')
  await page.getByLabel(/Пароль \(от 16/).fill('short')
  await save()
  await page.getByRole('alert').filter({ hasText: '16 до 256' }).waitFor()
  assert.equal(userPosts, 0)
  await button('Сгенерировать пароль').click()
  assert.equal((await page.getByLabel(/Пароль \(от 16/).inputValue()).length, 48)
  await page.getByLabel(/Пароль \(от 16/).fill(accountPassword)
  await save()
  await page.getByRole('button', { name: /Секретарь qa-publisher/ }).waitFor()
  assert.equal(userPosts, 1)
  // Duplicate: real backend rejects 409 and preserves form.
  await button('Пользователь').click()
  await select('Имя пользователя').fill('Дубликат')
  await select('Логин').fill('qa-publisher')
  await page.getByLabel(/Пароль \(от 16/).fill(accountPassword)
  await save()
  await page.getByRole('alert').filter({ hasText: 'уже существует' }).waitFor()
  assert.equal(await select('Имя пользователя').inputValue(), 'Дубликат')
  await button('Закрыть').click()
  // Actual API validation response, without any production credentials.
  const session = await (await page.request.get(origin + '/api/auth/me')).json()
  const csrf = { 'X-CSRF-Token': session.csrf_token, Origin: origin }
  const invalid = await page.request.post(origin + '/api/users', { headers: csrf, data: { username: 'bad.login', display_name: 'Invalid', role: 'ftp', password: accountPassword, active: true } })
  assert.equal(invalid.status(), 422)
  const invalidJson = await invalid.json()
  assert.ok(invalidJson.errors.some(e => e.field === 'username'), 'Backend should return safe field-level errors')
  assert.ok(!JSON.stringify(invalidJson).includes(accountPassword))
  // From selected publication, new rule must use that exact scope.
  await button('Публикации').click()
  await page.getByRole('button', { name: /Первенство ГНП/ }).click()
  await page.getByRole('tab', { name: 'Доступ' }).click()
  await button('Открыть редактор прав').click()
  await button('Добавить доступ').click()
  assert.equal(await select('Год').inputValue(), '2026')
  assert.equal(await select('Серия').inputValue(), 'GNP')
  assert.equal(await select('Соревнование').inputValue(), '03')
  await page.getByLabel('Добавлять новые файлы', { exact: true }).check()
  await save()
  await button('2026 / GNP / 03').waitFor()
  let actualRules = await (await page.request.get(origin + '/api/rules')).json()
  assert.equal(actualRules[0].pattern, '^/2026/GNP/03/.*$')
  const check = async path => (await (await page.request.post(origin + '/api/access/check', { headers: csrf, data: { username: 'qa-publisher', operation: 'create', path } })).json()).allowed
  assert.equal(await check('/2026/GNP/03/index.html'), true)
  assert.equal(await check('/2026/GNP/04/index.html'), false)
  // Existing rule edits use the same picker and cannot broaden unexpectedly.
  await button('2026 / GNP / 03').click()
  assert.equal(await select('Соревнование').inputValue(), '03')
  await select('Действие правила').selectOption('deny')
  await save()
  const denied = page.getByRole('button', { name: /Секретарь: Добавлять новые файлы — явный запрет/ })
  await denied.waitFor()
  assert.match(await denied.getAttribute('class'), /permission-deny/)
  assert.equal(await check('/2026/GNP/03/index.html'), false)
  // Global navigation clears focused competition.
  await button('Публикации').click()
  await button('Доступы').click()
  await button('Добавить доступ').click()
  assert.equal(await select('Год').inputValue(), '*')
  assert.equal(await select('Серия').inputValue(), '*')
  await select('Серия').selectOption('KIS')
  assert.equal(await select('Соревнование').locator('option[value="01"]').count(), 1)
  await select('Серия').selectOption('*')
  assert.equal(await select('Соревнование').isDisabled(), true)
  await page.getByLabel('Добавлять новые файлы', { exact: true }).check()
  await save()
  await button('Все годы / Все серии').waitFor()
  actualRules = await (await page.request.get(origin + '/api/rules')).json()
  assert.equal(actualRules.length, 2)
  assert.equal(await check('/2027/KIS/01/index.html'), true)
  assert.equal(await check('/2026/GNP/03/index.html'), false)
  // Disabled FTP users show no effective green rights.
  await page.getByRole('button', { name: /Секретарь qa-publisher/ }).first().click()
  await page.getByLabel('Учётная запись активна').uncheck()
  await save()
  await page.getByText(/qa-publisher.*отключён/).first().waitFor()
  assert.equal(await page.locator('.permissions-table tbody tr').filter({ hasText: 'qa-publisher' }).locator('.permission-on').count(), 0)
  assert.equal(await check('/2027/KIS/01/index.html'), false)
  // Password reset, role conflict, and confirmed user delete.
  await page.getByRole('button', { name: /Секретарь qa-publisher/ }).first().click()
  await select('Роль').selectOption('viewer')
  const conflictResponse = page.waitForResponse(response => /\/api\/users\/\d+$/.test(new URL(response.url()).pathname) && response.request().method() === 'PATCH')
  await save()
  const conflict = await conflictResponse
  const conflictBody = await conflict.json()
  assert.equal(conflict.status(), 409, 'Role conflict response: ' + JSON.stringify(conflictBody))
  await page.getByRole('alert').waitFor()
  assert.match(await page.getByRole('alert').innerText(), /удалите правила (?:доступа )?FTP/i, 'Server detail: ' + JSON.stringify(conflictBody))
  await button('Сменить пароль').click()
  await page.getByLabel(/Новый пароль для/).fill('fixture-reset-password-only')
  await save()
  await page.getByText('Изменения сохранены', { exact: true }).waitFor()
  await page.getByRole('button', { name: /Секретарь qa-publisher/ }).first().click()
  await button('Удалить пользователя').click()
  await page.getByRole('heading', { name: 'Удалить пользователя' }).waitFor()
  await button('Удалить пользователя').click()
  await page.getByText('Изменения сохранены', { exact: true }).waitFor()
  assert.equal((await (await page.request.get(origin + '/api/users')).json()).length, 1)
  assert.equal((await (await page.request.get(origin + '/api/rules')).json()).length, 0)
  // File refresh, broken subfolder recovery and encoded public link.
  await button('Публикации').click()
  await page.getByRole('button', { name: /Первенство ГНП/ }).click()
  await page.getByRole('tab', { name: 'Сведения' }).click()
  await button('protocols').click()
  const file = page.getByRole('link', { name: 'result #1.html' })
  await file.waitFor()
  assert.match(await file.getAttribute('href'), /\/2026\/GNP\/03\/protocols\/result%20%231\.html$/)
  await rm(join(fixture, 'public/2026/GNP/03/protocols'), { recursive: true })
  await button('Обновить').click()
  await page.getByRole('alert').filter({ hasText: 'Папка не найдена' }).waitFor()
  await button('← Назад').click()
  await page.getByRole('link', { name: 'index.html' }).waitFor()
  await writeFile(join(fixture, 'public/2026/GNP/03/new.html'), 'fixture')
  await button('Обновить').click()
  await page.getByRole('link', { name: 'new.html' }).waitFor()
  // Live audit includes old events via cursor and hides synthetic entries.
  await button('События').click()
  await button('Загрузить ещё').waitFor()
  assert.equal(await page.locator('.event-item').count(), 100)
  await button('Загрузить ещё').click()
  await page.getByText(/Загружено 1[1-9]\d событий/).waitFor()
  assert.equal(await page.getByText('smokeftps_fixture').count(), 0)
  await button('FTP').click()
  assert.ok(await page.locator('.event-item').count() >= 110)
  await button('Отказы').click()
  assert.ok(await page.locator('.event-state-denied').count() >= 55)
  await page.setViewportSize({ width: 390, height: 844 })
  await button('Доступы').click()
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1))
  await button('Выйти').click()
  await page.getByRole('heading', { name: 'Вход в панель' }).waitFor()
  assert.equal((await page.request.get(origin + '/api/users')).status(), 401)
  assert.deepEqual(errors, [])
  console.log('Real backend browser regression: root-only onboarding, validation/409/422, ACL, scoped edits, disabled user, delete, files, audit pagination, mobile, logout: PASS')
} finally {
  await browser?.close()
  if (child.exitCode === null) {
    child.kill()
    await new Promise(resolveExit => child.once('exit', resolveExit))
  }
  await rm(fixture, { recursive: true, force: true, maxRetries: 3 })
}
