/* Browser smoke for the real Jinja2-built standalone athletes.html. */
import assert from 'node:assert/strict'
import { access, mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { chromium } from 'playwright'

const root = fileURLToPath(new URL('../', import.meta.url))
const folder = join(root, '.review')
const file = join(folder, 'athletes-production.html')
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  : undefined)

await mkdir(folder, { recursive: true })
await access(file)
const browser = await chromium.launch({ headless: true, ...(chrome ? { executablePath: chrome } : {}) })
const issues = []

try {
  for (const [label, width, height] of [
    ['desktop', 1440, 1000], ['phone', 390, 844], ['small-phone', 375, 812],
  ]) {
    const page = await browser.newPage({ viewport: { width, height } })
    page.on('pageerror', err => issues.push(`${label}: ${err.message}`))
    await page.goto(pathToFileURL(file).href, { waitUntil: 'domcontentloaded' })
    assert.equal(await page.getByRole('heading', { name: 'Кубок Водный' }).count(), 1)
    assert.equal(await page.getByText('Когда плывёт мой спортсмен?', {exact:true}).count(), 1)
    assert.equal(await page.getByRole('contentinfo').getByRole('link',{name:'SwimTab — главная'}).count(),1)
    assert.ok(await page.getByRole('contentinfo').evaluate(el => el.getBoundingClientRect().bottom >= innerHeight - 1), 'Footer belongs at the bottom of short pages')
    assert.equal(await page.getByRole('heading', { name: 'Найти спортсмена' }).count(), 0)
    assert.equal(await page.locator('.profile-card').count(), 0, 'No arbitrary athlete should be preselected')
    assert.equal(await page.getByText('Выберите спортсмена в поиске — здесь появятся его старты.').count(), 1)
    assert.equal(await page.locator('.meet-panel,.intro,.notice').count(), 0, 'Redundant blocks removed')
    const search = page.getByRole('combobox', { name: 'Найти спортсмена' })
    const searchRect = await search.boundingBox()
    assert.ok(searchRect.y < (width <= 560 ? 250 : 270),
      `${label}: search should be immediately accessible (y=${searchRect.y})`)
    assert.equal(await search.getAttribute('type'), 'text', 'Only one clear-search control should exist')
    await page.getByRole('button', {name:'Посмотреть все дистанции'}).click()
    assert.equal(await page.getByRole('tab', {name:'Все дистанции'}).getAttribute('aria-selected'), 'true')
    assert.equal(await page.locator('.program-row').count(), 2)
    await page.getByRole('tab', {name:'Старты спортсмена'}).click()
    await page.screenshot({path:join(folder, `athletes-ux-after-${label}-initial.png`), fullPage:true})
    await search.fill('Соко')
    assert.equal(await page.getByRole('option', {name:/Соколова Арина/}).count(), 1)
    await search.press('ArrowDown')
    assert.match(await search.getAttribute('aria-activedescendant'), /search-option-/)
    await search.press('Enter')
    assert.equal(await page.getByRole('heading', { name: 'Соколова Арина' }).count(), 1)
    assert.match(await page.getByRole('status', {name:'Выбранный спортсмен'}).textContent(), /Соколова Арина/)
    assert.equal(await page.locator('.next-time strong').innerText(), '09:16')
    assert.match(await page.locator('.next-time').innerText(), /Время заплыва/)
    assert.match(await page.locator('.next-meta').innerText(), /Заплыв 3/)
    assert.match(await page.locator('.next-meta').innerText(), /Дорожка 4/)
    assert.equal(await page.locator('.race').count(), 0, 'Highlighted first start must not be duplicated')
    assert.match(page.url(), /athlete=a-/)
    await page.screenshot({path:join(folder, `athletes-ux-after-${label}-next.png`), fullPage:true})
    await page.getByRole('button',{name:/Открыть заплыв в программе/}).click()
    assert.equal(await page.getByRole('tab', {name:'Все дистанции'}).getAttribute('aria-selected'), 'true')
    assert.equal(await page.locator('.program-row').count(), 2)
    assert.equal(await page.getByRole('button',{name:/50 м вольный стиль/}).getAttribute('aria-expanded'), 'true')
    assert.match(await page.locator('.program-heat').first().innerText(), /Заплыв 3/)
    assert.match(await page.locator('.program-heat').first().innerText(), /Соколова Арина/)
    assert.equal(await page.locator('.program-heat').first().evaluate(el => document.activeElement === el), true, 'Jump focuses the actual heat')
    const programTab = page.getByRole('tab', {name:'Все дистанции'})
    await programTab.focus()
    await programTab.press('ArrowLeft')
    assert.equal(await page.getByRole('tab',{name:'Старты спортсмена'}).getAttribute('aria-selected'), 'true')
    assert.match(await page.getByRole('heading', {name:/Все старты спортсмена/}).innerText(), /1/)
    await page.getByRole('button', {name:'Посмотреть все дистанции'}).click()
    assert.equal(await page.getByRole('tab', {name:'Все дистанции'}).getAttribute('aria-selected'), 'true')
    await page.getByRole('tab', {name:'Старты спортсмена'}).click()
    await page.getByRole('tab',{name:'Старты спортсмена'}).press('ArrowRight')
    assert.equal(await programTab.getAttribute('aria-selected'), 'true')
    await page.screenshot({path:join(folder, `athletes-ux-after-${label}-program.png`), fullPage:true})
    await page.getByRole('button',{name:/Соколова Арина/}).click()
    assert.equal(await page.getByRole('heading',{name:'Соколова Арина'}).count(),1)
    assert.equal(await page.getByRole('tab',{name:'Старты спортсмена'}).getAttribute('aria-selected'), 'true')
    await page.getByRole('button', {name:'Другой спортсмен'}).click()
    assert.equal(await search.evaluate(el=>document.activeElement===el), true, 'Change focuses search')
    await search.fill('Иван')
    await page.getByRole('option', {name:/Иванов Павел/}).click()
    assert.equal(await page.locator('.next-start').count(), 0)
    assert.equal(await page.getByRole('heading',{name:'Иванов Павел'}).count(),1)
    assert.match(await page.locator('.race-result').innerText(), /НЕ ЯВИЛСЯ/)
    assert.match(await page.locator('.race-clock').innerText(), /с 09:00/)
    assert.match(await page.locator('.race-clock').innerText(), /Начало сессии · не время заплыва/)
    await search.fill('НЕСУЩЕСТВУЮЩИЙ-СПОРТСМЕН')
    assert.equal(await page.getByRole('option').count(), 0)
    assert.match(await page.getByRole('status', {name:'Результаты поиска'}).innerText(), /Совпадений нет/)
    assert.equal(await page.getByRole('heading',{name:'Иванов Павел'}).count(), 1, 'No match must not silently change selected athlete')
    await page.getByRole('button',{name:'Очистить поиск'}).click()
    assert.equal(await search.inputValue(), '')
    const scrollWidths = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth])
    assert.ok(scrollWidths[0] <= scrollWidths[1] + 1, `${label} horizontal overflow ${scrollWidths}`)
    await page.screenshot({ path: join(folder, `athletes-ux-after-${label}-profile.png`), fullPage: true })

    const deepLink = page.url()
    await page.goto(deepLink, { waitUntil: 'domcontentloaded' })
    assert.equal(await page.getByRole('heading', { name: 'Иванов Павел' }).count(), 1)
    await page.close()
  }
  const large = await browser.newPage({ viewport: { width: 390, height: 844 } })
  large.on('pageerror', err => issues.push(`large: ${err.message}`))
  await large.goto(pathToFileURL(join(folder, 'athletes-large.html')).href, { waitUntil: 'domcontentloaded' })
  const latency = await large.evaluate(() => {
    const search = document.querySelector('#search')
    const times = []
    for (const query of ['т', 'те', 'тестовый', '09999', 'вода 2013', 'несуществующий']) {
      const start = performance.now()
      search.value = query
      search.dispatchEvent(new Event('input'))
      times.push(performance.now() - start)
    }
    return Math.max(...times)
  })
  assert.ok(latency < 500, `Maximum query handler latency: ${latency}ms`)
  await large.locator('#search').fill('09999')
  assert.equal(await large.locator('.suggestion').count(), 1)
  await large.locator('.suggestion').click()
  assert.equal(await large.locator('.race').count(), 7)
  assert.equal(await large.locator('.next-start').count(), 1, 'First of 8 starts remains visible only once')
  assert.equal(await large.locator('.start-card-body').count(), 8, 'Featured and regular starts share the same structure')
  assert.equal(await large.locator('.start-clock').count(), 8)
  assert.equal(await large.locator('.start-program-link').count(), 8)
  const cardLayout = await large.locator('.start-card-body').evaluateAll(cards => cards.map(card => {
    const body = card.getBoundingClientRect()
    const description = card.querySelector('.start-description').getBoundingClientRect()
    const clock = card.querySelector('.start-clock').getBoundingClientRect()
    const outcome = card.querySelector('.start-outcome').getBoundingClientRect()
    return description.right <= clock.left && clock.right <= body.right && outcome.bottom <= body.bottom + 1
  }))
  assert.ok(cardLayout.every(Boolean), 'Mobile cards should have aligned non-overlapping description, clock and outcome')
  await large.locator('#search').fill('вода 2013')
  assert.equal(await large.locator('.suggestion').count(), 15)
  assert.match(await large.getByRole('status', {name:'Результаты поиска'}).innerText(), /9985|10000/)
  console.log(`Large fixture: 10,000 athletes, 80,000 starts, max query handler ${latency.toFixed(1)} ms`)
  await large.close()
  assert.deepEqual(issues, [], `Browser exceptions: ${issues.join('; ')}`)
  console.log('Production athletes.html browser checks passed: 1440, 390, 375px')
} finally {
  await browser.close()
}
