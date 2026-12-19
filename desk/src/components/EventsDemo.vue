<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, demoMode, errorText, readList, type AuditEntry } from '../api'
import {
  IconArrowRight, IconChevronDown, IconCircleCheck, IconCircleX,
  IconClock, IconFileUpload, IconHistory, IconInfoCircle,
  IconLock, IconRefresh, IconSearch, IconShieldCheck,
} from '@tabler/icons-vue'

type Category = 'upload' | 'permissions' | 'catalog' | 'auth' | 'other'
type Filter = 'all' | 'deny' | Exclude<Category, 'other'>
type Status = 'ok' | 'denied' | 'pending'
interface EventRecord {
  id: string
  day: string
  time: string
  millis: number
  title: string
  actor: string
  category: Category
  status: Status
  location: string
  details: string
  ftp: boolean
  transfer: boolean
  publication: string
}
interface EventRow extends EventRecord { members: EventRecord[] }

const filters: { value: Filter; title: string }[] = [
  { value: 'all', title: 'Все' },
  { value: 'upload', title: 'FTP' },
  { value: 'deny', title: 'Отказы' },
  { value: 'permissions', title: 'Права' },
  { value: 'catalog', title: 'Каталог' },
  { value: 'auth', title: 'Входы' },
]
const labels: Record<string, string> = {
  login: 'Вход в панель', logout: 'Выход из панели',
  'user.create': 'Создан пользователь', 'user.update': 'Изменена учётная запись',
  'user.delete': 'Удалён пользователь', 'user.password_reset': 'Изменён пароль',
  'rule.create': 'Добавлено правило', 'rule.update': 'Изменено правило', 'rule.delete': 'Удалено правило',
  'root.provision': 'Создан основной администратор', 'root.sync': 'Обновлён основной администратор', 'root.migrate': 'Обновлены учётные записи',
  create: 'Создание файла', replace: 'Замена файла', mkdir: 'Создание папки',
  delete: 'Удаление', rename: 'Перемещение', stor: 'Загрузка файла',
  appe: 'Дополнение файла', stou: 'Загрузка файла', mkd: 'Создание папки',
  rmd: 'Удаление папки', dele: 'Удаление файла', rnfr: 'Переименование', rnto: 'Перемещение',
  rename_from: 'Переименование', chmod: 'Изменение прав файла',
  cwd: 'Открытие папки', list: 'Просмотр папки', read: 'Чтение файла',
  retr: 'Чтение файла', mlsd: 'Просмотр папки', nlst: 'Просмотр папки', mfmt: 'Изменение времени файла',
  'catalog.update': 'Обновление каталога', 'catalog.publish': 'Публикация каталога',
}
const reasonLabels: Record<string, string> = {
  'acl denied': 'Нет разрешения на эту операцию.',
  'rule denied': 'Нет разрешения на эту операцию.',
  'source rename denied': 'Нет разрешения на перемещение исходного файла.',
  'mfmt denied': 'Нет разрешения на изменение времени файла.',
  'chmod disabled': 'Изменение прав файла недоступно.',
  'stou disabled; use stor': 'Этот способ загрузки недоступен.',
  'invalid credentials': 'Неверный логин или пароль.',
  'tls required': 'Требуется защищённое FTP-соединение (FTPS).',
  'command rejected': 'Сервер отклонил операцию.',
  'filesystem error': 'Ошибка файловой системы.',
  'parent directory unavailable': 'Родительская папка недоступна.',
  'transfer setup failed': 'Не удалось начать передачу файла.',
  'transfer interrupted': 'Передача файла прервана.',
  'legacy transfer interrupted': 'Передача файла прервана.',
  'legacy connection closed': 'Соединение закрыто до завершения передачи.',
  'connection closed': 'Соединение закрыто до завершения передачи.',
  'transfer aborted': 'Передача файла отменена.',
  'publication failed': 'Не удалось сохранить файл.',
  'passive connection timed out': 'Истекло время ожидания соединения.',
  'active connection failed': 'Не удалось установить соединение.',
}
const routineOperations = new Set(['cwd', 'list', 'read', 'retr', 'mlsd', 'nlst', 'rename_from', 'rnfr'])
const transferOperations = new Set(['create', 'replace', 'stor', 'appe', 'stou'])
const ftpOperations = new Set([...routineOperations, ...transferOperations, 'mkdir', 'delete', 'rename', 'chmod', 'mkd', 'rmd', 'dele', 'rnto', 'mfmt'])

// All server timestamps are UTC. Present them in one timezone so the day
// heading and time remain consistent across computers at competitions.
const clockOptions = { timeZone: 'Europe/Moscow' }
const dayFormat = new Intl.DateTimeFormat('sv-SE', { ...clockOptions, year: 'numeric', month: '2-digit', day: '2-digit' })
const timeFormat = new Intl.DateTimeFormat('ru-RU', { ...clockOptions, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })
const headingFormat = new Intl.DateTimeFormat('ru-RU', { ...clockOptions, day: 'numeric', month: 'long', year: 'numeric' })

function readableDetail(entry: AuditEntry, status: Status): string {
  const raw = (entry.detail || entry.reason || (typeof entry.details === 'string' ? entry.details : '')).trim()
  if (!raw) return status === 'denied' ? 'Операция не выполнена. Сервер не указал причину.' : ''
  const reason = reasonLabels[raw.toLowerCase()]
  if (reason) return reason
  let match = /^User (.+) (created|updated|deleted)$/.exec(raw)
  if (match) return 'Учётная запись: ' + match[1]
  match = /^Password reset for (.+)$/.exec(raw)
  if (match) return 'Учётная запись: ' + match[1]
  match = /^Rule (\d+) for (.+)$/.exec(raw)
  if (match) return 'Правило №' + match[1] + ' · ' + match[2]
  match = /^Rule (\d+) (updated|deleted)$/.exec(raw)
  if (match) return 'Правило №' + match[1]
  // Successful transfer/maintenance details do not add information to a row.
  if (/^(legacy transfer complete|legacy unique upload|MFMT|Environment administrator provisioned|Environment administrator synchronized|Previous generated administrator disabled)$/i.test(raw)) return ''
  // Don't echo opaque server diagnostics/JSON or repeat an English label.
  return status === 'denied' ? 'Операция не выполнена. Подробная причина не распознана.' : ''
}
function mapEvent(entry: AuditEntry): EventRecord | null {
  const op = (entry.operation || entry.action || '').toLowerCase()
  const source = (entry.source || '').toLowerCase()
  const status: Status = entry.allowed === false || entry.status === 'denied' || entry.status === 'error'
    ? 'denied' : entry.allowed === true || entry.status === 'ok' ? 'ok' : 'pending'
  const ftp = source === 'ftp' || (!source && ftpOperations.has(op))
  if (ftp && status === 'ok' && routineOperations.has(op)) return null
  const auth = op === 'login' || op === 'logout'
  const category: Category = auth ? 'auth' : source === 'catalog' ? 'catalog' : ftp ? 'upload' : /^(user\.|rule\.|root\.)/.test(op) ? 'permissions' : 'other'
  const metadataOnly = op === 'mfmt' || /^mfmt(?: denied)?$/i.test(entry.detail || '')
  const title = auth && ftp && (op === 'login' || op === 'logout')
    ? (op === 'login' ? 'Вход по FTP' : 'Выход из FTP')
    : metadataOnly ? 'Изменение времени файла' : labels[op] || (category === 'catalog' ? 'Событие каталога' : ftp ? 'Операция FTP' : 'Событие панели')
  const millis = Date.parse(entry.timestamp || entry.created_at || '')
  const date = Number.isFinite(millis) ? new Date(millis) : null
  const path = entry.path || ''
  const target = entry.target_path || ''
  const publication = /^\/[0-9]{4}\/[^/]+\/[^/]+\//.exec(path)?.[0] || ''
  return {
    id: String(entry.id), day: date ? dayFormat.format(date) : '', time: date ? timeFormat.format(date) : '—', millis,
    title, actor: entry.username || entry.actor || 'Система', category, status, ftp,
    location: [path === '/' && auth ? '' : path, target].filter(Boolean).join(' → '),
    details: readableDetail(entry, status), transfer: ftp && !metadataOnly && transferOperations.has(op), publication,
  }
}
function sample(id: number, time: string, title: string, actor: string, category: Category, status: Status, location: string, details = ''): EventRecord {
  return { id: 'evt-' + id, day: '2026-12-18', time, millis: Date.parse('2026-12-18T' + time + '+03:00'), title, actor, category, status, location, details, ftp: category === 'upload', transfer: false, publication: '' }
}
const examples = [
  sample(1, '18:42:11', 'Обновление каталога', 'Сборщик каталога', 'catalog', 'ok', '/2026/GNP/03/index.html'),
  sample(2, '18:41:39', 'Загрузка файлов', 'Публикатор ГНП', 'upload', 'ok', '/2026/GNP/03/', 'Пример публикации Splash.'),
  sample(3, '18:38:04', 'Замена файла', 'Публикатор ГНП', 'upload', 'denied', '/2026/ART/02/index.html', 'Нет разрешения на эту операцию.'),
  sample(4, '18:12:55', 'Изменено правило', 'Администратор', 'permissions', 'ok', '/2026/GNP/'),
  sample(5, '16:52:18', 'Загрузка файлов', 'Секретарь SwimArt', 'upload', 'ok', '/2026/ART/02/'),
  sample(6, '15:14:32', 'Ожидается полный HTML', 'Сборщик каталога', 'catalog', 'pending', '/2026/DZE/01/index.html'),
  sample(7, '14:07:03', 'Удаление файла', 'Секретарь Катюши', 'upload', 'denied', '/2026/KAT/01/index.html', 'Нет разрешения на эту операцию.'),
]
const mode = ref<'examples' | 'empty' | 'live'>(demoMode ? 'examples' : 'live')
const liveEvents = ref<EventRecord[]>([])
const loading = ref(!demoMode)
const olderLoading = ref(false)
const hasOlder = ref(false)
const error = ref('')
const errorKind = ref<'refresh' | 'older'>('refresh')
const pageSize = 100
// Cursor follows the raw API page, including invisible technical records.
const cursor = ref<string | null>(null)
const category = ref<Filter>('all')
const search = ref('')
const openId = ref<string | null>(null)
const eventList = computed(() => demoMode ? examples : liveEvents.value)
const filtered = computed(() => {
  const q = search.value.trim().toLocaleLowerCase('ru')
  return eventList.value.filter(e => (category.value === 'all'
    || (category.value === 'deny' ? e.status === 'denied' : category.value === 'upload' ? e.ftp : category.value === e.category))
    && (!q || [e.actor, e.title, e.location, e.details, statusLabel(e.status)].join(' ').toLocaleLowerCase('ru').includes(q)))
})
const days = computed(() => {
  const groups: { day: string; label: string; count: number; rows: EventRow[] }[] = []
  for (const e of filtered.value) {
    let group = groups.at(-1)
    if (!group || group.day !== e.day) {
      group = { day: e.day, label: e.day ? headingFormat.format(new Date(e.millis)) : 'Дата не указана', count: 0, rows: [] }
      groups.push(group)
    }
    group.count++
    const last = group.rows.at(-1)
    // Only adjacent successful transfers by the same actor within the same
    // competition and a bounded minute. This is a visual group, not a session
    // or deduplication: every original event remains available in its details.
    if (last && last.transfer && e.transfer && last.status === 'ok' && e.status === 'ok'
        && e.actor === last.actor && e.publication && e.publication === last.publication
        && last.millis >= e.millis && last.millis - e.millis <= 60000) {
      last.members.push(e)
      last.title = 'Операции с файлами · ' + last.members.length
      last.location = e.publication
    } else {
      group.rows.push({ ...e, members: [e] })
    }
  }
  return groups
})
function addPage(records: AuditEntry[], reset: boolean) {
  const previous = reset ? null : cursor.value
  const next = records.length ? String(records[records.length - 1]!.id) : null
  const known = new Set(reset ? [] : liveEvents.value.map(e => e.id))
  const incoming: EventRecord[] = []
  for (const entry of records) {
    if (known.has(String(entry.id))) continue
    known.add(String(entry.id))
    const event = mapEvent(entry)
    if (event) incoming.push(event)
  }
  liveEvents.value = reset ? incoming : [...liveEvents.value, ...incoming]
  cursor.value = next
  hasOlder.value = records.length === pageSize && next !== previous
}
async function load(): Promise<void> {
  if (demoMode || olderLoading.value) return
  loading.value = true; error.value = ''; errorKind.value = 'refresh'
  try {
    addPage(readList<AuditEntry>(await api('/audit?limit=' + pageSize), 'audit'), true)
    openId.value = null
  } catch (e) { error.value = errorText(e) }
  finally { loading.value = false }
}
async function loadOlder(): Promise<void> {
  if (demoMode || olderLoading.value || loading.value || !cursor.value || !hasOlder.value) return
  olderLoading.value = true; error.value = ''; errorKind.value = 'older'
  try {
    addPage(readList<AuditEntry>(await api('/audit?limit=' + pageSize + '&before_id=' + encodeURIComponent(cursor.value)), 'audit'), false)
  } catch (e) { error.value = errorText(e) }
  finally { olderLoading.value = false }
}
onMounted(load)
function categoryIcon(type: Category) {
  if (type === 'upload') return IconFileUpload
  if (type === 'auth') return IconLock
  if (type === 'permissions') return IconShieldCheck
  if (type === 'catalog') return IconRefresh
  return IconHistory
}
function statusLabel(status: Status): string {
  return status === 'ok' ? 'Выполнено' : status === 'denied' ? 'Отказ' : 'Ожидание'
}
function expandable(item: EventRow) { return item.members.length > 1 || !!item.details }
function toggle(item: EventRow) {
  if (expandable(item)) openId.value = openId.value === item.id ? null : item.id
}
</script>

<template>
  <section class="events-workspace" aria-label="Журнал публикаций">
    <div v-if="demoMode" class="events-mode">
      <div class="events-annotation"><IconInfoCircle :size="17" /> <span v-if="mode === 'examples'"><strong>Демонстрационные записи.</strong> Сценарии вымышлены и не отражают реальные действия на сервере.</span><span v-else>Пример пустого журнала.</span></div>
      <div class="mode-switch"><button type="button" :aria-pressed="mode === 'examples'" :class="{ active: mode === 'examples' }" @click="mode = 'examples'">Примеры</button><button type="button" :aria-pressed="mode === 'empty'" :class="{ active: mode === 'empty' }" @click="mode = 'empty'">Когда пусто</button></div>
    </div>
    <div v-else class="events-mode">
      <div class="events-annotation"><IconHistory :size="17" /> Журнал серверных операций · время МСК</div>
      <button type="button" class="quiet-tool" :disabled="loading || olderLoading" @click="load"><IconRefresh :size="16" /> Обновить</button>
    </div>

    <div v-if="loading && !liveEvents.length" class="state-blank" role="status"><IconRefresh :size="21" class="loading-spin" /> Загрузка журнала…</div>
    <div v-else-if="error && !liveEvents.length && !hasOlder" class="events-actual-empty"><p role="alert">{{ error }}</p><button class="secondary-button" type="button" @click="load">Повторить</button></div>
    <div v-else-if="mode === 'examples' || (mode === 'live' && (liveEvents.length || hasOlder))" class="events-log">
      <div class="events-toolbar">
        <div class="events-types"><button v-for="filter in filters" :key="filter.value" type="button" :aria-pressed="category === filter.value" :class="{ active: category === filter.value }" @click="category = filter.value; openId = null">{{ filter.title }}</button></div>
        <label class="events-search"><IconSearch :size="17" /><span class="sr-only">Искать события по имени, пути или описанию</span><input v-model="search" type="search" placeholder="Поиск по событиям…" @input="openId = null" /></label>
      </div>
      <div v-if="!filtered.length" class="events-no-results">
        <IconSearch :size="24" /><p>{{ hasOlder ? 'В загруженных записях ничего не найдено.' : 'По заданным условиям записей нет.' }}</p>
        <button v-if="category !== 'all' || search" type="button" @click="category = 'all'; search = ''; openId = null">Сбросить фильтры</button>
      </div>
      <template v-for="group in days" :key="group.day">
        <div class="events-day"><span role="heading" aria-level="2">{{ group.label }}</span><span>Событий: {{ group.count }}</span></div>
        <div v-for="item in group.rows" :key="item.id" class="event-item" :class="{ expanded: openId === item.id }">
          <component :is="expandable(item) ? 'button' : 'div'" class="event-row" :type="expandable(item) ? 'button' : undefined"
            :aria-expanded="expandable(item) ? openId === item.id : undefined"
            :class="{ 'event-static': !expandable(item) }" @click="toggle(item)">
            <span class="event-time">{{ item.time }}</span>
            <span class="event-symbol" :class="'event-symbol-' + (item.status === 'denied' ? 'deny' : item.category)" aria-hidden="true"><component :is="item.status === 'denied' ? IconLock : categoryIcon(item.category)" :size="17" :stroke="1.7" /></span>
            <span class="event-main"><strong>{{ item.title }}</strong><small>{{ item.actor }}<template v-if="item.location"><span class="event-path-separator"> · </span><code>{{ item.location }}</code></template></small></span>
            <span class="event-state" :class="'event-state-' + item.status"><IconCircleCheck v-if="item.status === 'ok'" :size="15" /><IconCircleX v-else-if="item.status === 'denied'" :size="15" /><IconClock v-else :size="15" />{{ statusLabel(item.status) }}</span>
            <IconChevronDown v-if="expandable(item)" class="event-expand-icon" :size="16" :stroke="1.7" />
          </component>
          <div v-if="openId === item.id && expandable(item)" class="event-details">
            <ul v-if="item.members.length > 1" class="event-members" aria-label="Операции с файлами">
              <li v-for="member in item.members" :key="member.id"><time>{{ member.time }}</time><span>{{ member.title }}</span><code>{{ member.location }}</code></li>
            </ul>
            <p v-else>{{ item.details }}</p>
          </div>
        </div>
      </template>
      <div v-if="demoMode" class="events-list-footer">Пример журнала.</div>
      <div v-else class="audit-pagination">
        <span role="status">Загружено событий: {{ liveEvents.length }}{{ hasOlder ? ' · поиск по загруженным записям' : '' }}</span>
        <button v-if="hasOlder" type="button" class="secondary-button" :disabled="olderLoading || loading" @click="loadOlder">{{ olderLoading ? 'Загрузка…' : 'Загрузить ещё' }}</button>
        <span v-if="error" role="alert" class="form-error">{{ error }} <button type="button" class="quiet-link" @click="errorKind === 'older' ? loadOlder() : load()">Повторить</button></span>
      </div>
    </div>
    <div v-else class="events-actual-empty"><div class="events-empty-symbol"><IconHistory :size="36" :stroke="1.45" /></div><h2>Пока нет событий</h2><p>Здесь появятся публикации, отказы и изменения доступов.</p><button v-if="demoMode" type="button" class="secondary-button" @click="mode = 'examples'">Посмотреть пример журнала <IconArrowRight :size="16" /></button></div>
  </section>
</template>

<style scoped>
.event-row { grid-template-columns: 74px 30px minmax(0, 1fr) 100px 16px; gap: 12px; padding: 10px 20px; min-height: 57px; }
.event-row.event-static { cursor: default; }
.event-row.event-static:hover { background: white; }
.event-symbol { width: 28px; height: 28px; border-radius: 6px; }
.event-main { gap: 3px; }
.event-time { font-variant-numeric: tabular-nums; white-space: nowrap; }
.event-details { padding: 10px 20px 12px 148px; }
.event-details p { margin: 0; }
.event-members { list-style: none; padding: 0; margin: 0; }
.event-members li { display: grid; grid-template-columns: 64px 108px minmax(0, 1fr); align-items: baseline; gap: 8px; padding: 5px 0; font-size: 11px; color: var(--ink-muted); }
.event-members time { font-variant-numeric: tabular-nums; }
.event-members code { min-width: 0; overflow-wrap: anywhere; }
.events-day { height: 34px; }
.event-item + .events-day { border-top: 1px solid var(--rule); }
@media (max-width: 760px) {
  .event-row { grid-template-columns: 28px minmax(0, 1fr) auto 16px; gap: 5px 8px; padding: 10px 12px; }
  .event-symbol { grid-column: 1; grid-row: 1 / 3; }
  .event-main { grid-column: 2 / 4; grid-row: 1; }
  .event-time { grid-column: 2; grid-row: 2; }
  .event-state { grid-column: 3; grid-row: 2; }
  .event-expand-icon { grid-column: 4; grid-row: 1 / 3; }
  .event-details { padding: 10px 12px 12px 48px; }
  .event-members li { grid-template-columns: 64px minmax(0, 1fr); gap: 4px 8px; }
  .event-members code { grid-column: 1 / -1; }
}
</style>
