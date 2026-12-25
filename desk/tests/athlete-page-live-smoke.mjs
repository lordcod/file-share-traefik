/* Browser smoke for the public page's sibling athletes.json live revisions. */
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const desk = fileURLToPath(new URL('../', import.meta.url))
const html = await readFile(join(desk, '.review', 'athletes-production.html'), 'utf8')
const match = html.match(/<script type="application\/json" id="swimtab-data">([^<]+)<\/script>/)
assert.ok(match, 'Rendered athlete fixture must embed a snapshot')
const initial = JSON.parse(match[1])
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' : undefined)

let snapshot = structuredClone(initial)
let revision = 'r1'
let source = 'lenex'
let requests = 0
let revalidations = 0
let failing = false
const app = createServer((request, response) => {
  const path = new URL(request.url, 'http://localhost').pathname
  if (path === '/athletes.html') {
    response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
    response.end(html)
  } else if (path === '/athletes.json') {
    requests++
    if (failing) {
      response.writeHead(503)
      response.end()
      return
    }
    const etag = '"' + revision + '"'
    if (request.headers['if-none-match'] === etag) {
      revalidations++
      response.writeHead(304, { ETag: etag, 'Cache-Control': 'no-cache' })
      response.end()
      return
    }
    response.writeHead(200, {
      'Content-Type': 'application/json',
      'Cache-Control': 'no-cache',
      ETag: etag,
    })
    response.end(JSON.stringify({
      revision, updatedAt: '2026-12-25T12:00:00Z', source, snapshot,
    }))
  } else {
    response.writeHead(404)
    response.end()
  }
})
await new Promise(resolve => app.listen(0, '127.0.0.1', resolve))
const browser = await chromium.launch({ headless: true, ...(chrome ? { executablePath: chrome } : {}) })
const page = await browser.newPage()
const issues = []
try {
  page.on('pageerror', err => issues.push(err.message))
  await page.clock.install()
  await page.goto('http://127.0.0.1:' + app.address().port + '/athletes.html', {
    waitUntil: 'domcontentloaded',
  })
  await page.getByText('Данные обновлены:', { exact: false }).waitFor()
  assert.ok(requests > 0, 'Initial JSON request should run')

  await page.locator('#search').fill('Соко')
  await page.locator('.suggestion').click()
  const athleteId = new URL(page.url()).searchParams.get('athlete')
  assert.ok(athleteId)
  await page.locator('#tab-program').click()
  assert.equal(await page.locator('#program-view').isVisible(), true)
  assert.equal(await page.locator('.program-row').count(), initial.events.length)
  assert.equal(await page.locator('.program-heat').count(), 0, 'Heat details must be lazy')
  assert.equal(await page.getByText('Зачёты', { exact: true }).count(), 0, 'Empty standings hidden')
  assert.equal(await page.getByText('Рекорды', { exact: true }).count(), 0, 'Empty records hidden')
  const firstEvent = page.locator('.program-toggle').first()
  await firstEvent.click()
  assert.equal(await firstEvent.getAttribute('aria-expanded'), 'true')
  assert.ok(await page.locator('.program-heat').count() >= 1)

  snapshot = structuredClone(initial)
  snapshot.meet.name = 'Кубок обновлённый'
  snapshot.meet.city = 'Томск'
  snapshot.meet.date = '26.12.2026'
  snapshot.meet.pool = '50 метров'
  const athlete = snapshot.athletes.find(value => value.id === athleteId)
  const firstStart = snapshot.starts.find(start => start.athleteIds.includes(athleteId))
  firstStart.result = '00:45.12'
  firstStart.points = '500'
  firstStart.splits = { '50 м': '00:23.00', '100 м': '00:45.12' }
  firstStart.official = true
  snapshot.events.find(event => event.id === firstStart.eventId).status = 5
  snapshot.events.find(event => event.id === firstStart.eventId).official = true
  snapshot.heats.find(heat => heat.id === firstStart.heatId).status = 5
  const relayEvent = snapshot.events.find(event => event.id !== firstStart.eventId)
  snapshot.starts.push({
    eventId: relayEvent.id, athleteIds: snapshot.athletes.map(value => value.id),
    heatId: null, lane: 2, result: null, recordedTime: '01:49.01',
    status: 'DSQ', places: [], team: 'Первый состав', resultId: 'relay-test',
    relay: true, points: '225', official: false, splits: { '50 м': '00:26.05' },
  })
  snapshot.standings = [
    { name: 'Общий зачёт', category: '2014', kind: 'points',
      rows: [{ name: 'Команда', place: 1, points: 15, medals: null }] },
    { name: 'Медальный зачёт', category: 'Все', kind: 'medals',
      rows: [{ name: 'Команда', place: 1, points: null, medals: [2, 1, 0] }] },
  ]
  snapshot.records = [{
    name: '50 м вольный стиль', athlete: 'Иванова Мария',
    club: 'Команда', result: '00:22.10', date: '25.12.2026', meet: 'Кубок Водный',
  }]
  snapshot.athletes.push({
    id: 'a-added', first: 'Мария', last: 'Иванова',
    clubId: athlete.clubId, year: 2013,
  })
  revision = 'r2'
  source = 'live-info'
  await page.clock.runFor(5200)
  await page.getByRole('heading', { name: 'Кубок обновлённый' }).waitFor()
  assert.equal(await page.locator('#search').inputValue(), 'Соколова Арина')
  assert.equal(new URL(page.url()).searchParams.get('athlete'), athleteId)
  assert.equal(await page.locator('#program-view').isVisible(), true, 'Selected tab must stay open')
  assert.equal(await firstEvent.getAttribute('aria-expanded'), 'true', 'Expanded event preserved on refresh')
  assert.match(await page.locator('.program-details').first().innerText(), /00:45.12/)
  assert.match(await page.locator('.program-details').first().innerText(), /Очки: 500/)
  assert.match(await page.locator('.program-details').first().innerText(), /Официальные/)
  assert.match(await page.locator('.program-details').first().innerText(), /Официально/)
  await page.locator('.program-splits summary').first().click()
  assert.match(await page.locator('.program-splits').first().innerText(), /00:23.00/)
  const secondEvent = page.locator('.program-toggle').nth(1)
  await secondEvent.click()
  const secondDetails = page.locator('.program-details').nth(1)
  assert.match(await secondDetails.innerText(), /Первый состав/)
  assert.match(await secondDetails.innerText(), /Состав:/)
  assert.match(await secondDetails.innerText(), /ДИСКВАЛИФИКАЦИЯ/)
  assert.match(await secondDetails.innerText(), /Зафиксированное время: 01:49.01/)
  assert.match(await secondDetails.innerText(), /Очки: 225/)
  assert.match(await secondDetails.innerText(), /Неофициально/)
  await page.locator('.program-extra-toggle').first().click()
  assert.match(await page.locator('.program-table').first().innerText(), /15/)
  await page.locator('.program-extra-toggle').nth(1).click()
  assert.match(await page.locator('.program-table').nth(1).innerText(), /2 \/ 1 \/ 0/)
  await page.locator('.program-extra-toggle').nth(2).click()
  assert.match(await page.locator('.program-records').innerText(), /Иванова Мария/)
  await page.setViewportSize({ width: 375, height: 812 })
  const widths = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth])
  assert.ok(widths[0] <= widths[1] + 1, 'Expanded program overflows mobile: ' + widths)
  assert.equal(await page.locator('#meet-intro-city').innerText(), 'Томск')
  assert.equal(await page.locator('#meet-intro-date').innerText(), '26.12.2026')
  assert.equal(await page.locator('#meet-panel-pool').innerText(), '50 метров')
  assert.equal(await page.locator('.search-count').innerText(), String(initial.athletes.length + 1) + ' участников')
  assert.match(await page.locator('#data-status').innerText(), /Данные обновлены: 25\.12\.2026/)
  await page.locator('#tab-athlete').click()
  assert.match((await page.locator('.race-result').allInnerTexts()).join(' '), /00:45.12/)
  await page.locator('#search').fill('Иванова')
  assert.ok(await page.locator('.suggestion').count() >= 1, 'Search must use refreshed index')

  const before = requests
  await page.clock.runFor(10500)
  await new Promise(resolve => setTimeout(resolve, 100))
  assert.ok(requests > before, 'Next revision check should happen; before=' + before + ', after=' + requests)
  assert.ok(revalidations > 0, 'Browser should revalidate its cached ETag')
  assert.equal(await page.locator('#search').inputValue(), 'Иванова')

  failing = true
  await page.clock.runFor(5200)
  assert.equal(await page.locator('#meet-intro-name').innerText(), 'Кубок обновлённый',
    'Server failure must retain the last good revision')

  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' })
  })
  const beforeHidden = requests
  await page.clock.runFor(5200)
  assert.equal(requests, beforeHidden, 'Hidden page should skip polling')
  failing = false
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
    document.dispatchEvent(new Event('visibilitychange'))
  })
  assert.match(await page.locator('#data-status').textContent(), /Данные обновлены: 25\.12\.2026/)
  assert.ok(requests > beforeHidden, 'Returning to tab should check immediately')
  assert.deepEqual(issues, [])
  console.log('Public athlete live data: refreshed UI, preserved selection, cached ETag, outage, hidden tab')
} finally {
  await page.close()
  await browser.close()
  await new Promise((resolve, reject) => app.close(error => error ? reject(error) : resolve()))
}
