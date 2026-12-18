<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, demoMode, errorText, readList, type AuditEntry } from '../api'
import {
  IconArrowRight, IconChevronDown, IconCircleCheck, IconCircleX,
  IconClock, IconFileUpload, IconHistory, IconInfoCircle,
  IconLock, IconRefresh, IconSearch, IconShieldCheck,
} from '@tabler/icons-vue'

type Category = 'upload' | 'deny' | 'permissions' | 'catalog' | 'auth'
type Status = 'ok' | 'denied' | 'pending'
interface DemoEvent {
  id: string
  time: string
  title: string
  actor: string
  category: Category
  status: Status
  location: string
  details: string
  source?: string
}

const examples: DemoEvent[] = [
  { id: 'evt-01', time: '18:42:11', title: 'Публикация обновлена', actor: 'Сборщик каталога', category: 'catalog', status: 'ok', location: '/2026/GNP/03/index.html', details: 'Новый полный index.html обнаружен после FTP-загрузки и добавлен в каталог. Время в HTML и время обработки на сервере могут отличаться.' },
  { id: 'evt-02', time: '18:41:39', title: 'Передано 14 файлов', actor: 'Публикатор ГНП', category: 'upload', status: 'ok', location: '/2026/GNP/03/', details: 'Пример одной выгрузки Splash. Вместо 14 отдельных строк FTP показывается одна группа. После открытия реального аудита здесь будут точные операции STOR и размеры файлов.' },
  { id: 'evt-03', time: '18:38:04', title: 'Запись запрещена', actor: 'Публикатор ГНП', category: 'deny', status: 'denied', location: '/2026/ART/02/index.html', details: 'Демонстрационная попытка заменить чужую публикацию. Проверка полного пути не нашла подходящего разрешающего правила.' },
  { id: 'evt-04', time: '18:12:55', title: 'Изменены права на серию', actor: 'Администратор', category: 'permissions', status: 'ok', location: '/2026/GNP/*', details: 'Пример изменения политики: пользователю разрешили создание и замену файлов, но запретили удаление и перемещение.' },
  { id: 'evt-05', time: '16:52:18', title: 'Передано 6 файлов', actor: 'Секретарь SwimArt', category: 'upload', status: 'ok', location: '/2026/ART/02/', details: 'Загрузка файлов через FTP завершилась успешно. Факт передачи не гарантирует, что каталог уже обработал HTML.' },
  { id: 'evt-06', time: '15:14:32', title: 'Ожидается полный HTML', actor: 'Сборщик каталога', category: 'catalog', status: 'pending', location: '/2026/DZE/01/index.html', details: 'Пример промежуточного состояния: исходный HTML ещё обновляется или не прошёл проверки целостности. В реальной системе это состояние потребуется дополнительно подтверждать.' },
  { id: 'evt-07', time: '14:07:03', title: 'Удаление отклонено', actor: 'Секретарь Катюши', category: 'deny', status: 'denied', location: '/2026/KAT/01/index.html', details: 'Для пользователя разрешена публикация новых файлов и замена, но не удаление опубликованных результатов.' },
]

const filters: { value: 'all' | Category; title: string }[] = [
  { value: 'all', title: 'Все' },
  { value: 'upload', title: 'FTP' },
  { value: 'deny', title: 'Отказы' },
  { value: 'permissions', title: 'Права' },
  { value: 'catalog', title: 'Каталог' },
  { value: 'auth', title: 'Входы' },
]
const mode = ref<'examples' | 'empty' | 'live'>(demoMode ? 'examples' : 'live')
const liveEvents = ref<DemoEvent[]>([])
const loading = ref(!demoMode)
const error = ref('')
const olderLoading = ref(false)
const hasOlder = ref(false)
const pageSize = 100
const category = ref<'all' | Category>('all')
const search = ref('')
const openId = ref<string | null>(demoMode ? 'evt-02' : null)
const eventList = computed(() => demoMode ? examples : liveEvents.value)
const filtered = computed(() => {
  const q = search.value.trim().toLocaleLowerCase('ru')
  return eventList.value.filter((e) => (category.value === 'all' || category.value === e.category || (category.value === 'deny' && e.status === 'denied'))
    && (!q || `${e.actor} ${e.title} ${e.location} ${e.details}`.toLocaleLowerCase('ru').includes(q)))
})

function mapEvent(entry: AuditEntry): DemoEvent {
  const operation = entry.operation || entry.action || 'Событие'
  const source = entry.source || ''
  const denied = entry.allowed === false || entry.status === 'denied' || entry.status === 'error'
  const category: Category = source === 'catalog' ? 'catalog' : source === 'ftp' || /^(STOR|MKD|RMD|DELE|RNFR|RNTO|create|replace|mkdir|delete|rename)$/i.test(operation) ? 'upload' : /^(login|logout|root\.)/.test(operation) ? 'auth' : 'permissions'
  const labels: Record<string, string> = {
    login: 'Вход в панель', logout: 'Выход из панели', 'user.create': 'Создан пользователь', 'user.update': 'Изменена учётная запись',
    'user.delete': 'Удалён пользователь', 'user.password_reset': 'Изменён пароль', 'rule.create': 'Добавлено правило', 'rule.update': 'Изменено правило', 'rule.delete': 'Удалено правило',
    'root.provision': 'Создан основной администратор', 'root.sync': 'Обновлён основной администратор', 'root.migrate': 'Обновлены учётные записи',
    create: 'Создание файла', replace: 'Замена файла', mkdir: 'Создание папки', delete: 'Удаление', rename: 'Переименование', STOR: 'Загрузка файла',
    MKD: 'Создание папки', RMD: 'Удаление папки', DELE: 'Удаление файла', RNFR: 'Переименование', RNTO: 'Перемещение',
  }
  const timestamp = entry.timestamp || entry.created_at || ''
  const date = new Date(timestamp)
  return {
    id: String(entry.id), time: Number.isNaN(date.getTime()) ? timestamp || '—' : date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }),
    title: labels[operation] || operation, actor: entry.username || entry.actor || 'Система', category, source,
    status: denied ? 'denied' : entry.allowed === true || entry.status === 'ok' ? 'ok' : 'pending',
    location: [entry.path, entry.target_path].filter(Boolean).join(' → ') || '—',
    details: entry.detail || entry.reason || (typeof entry.details === 'string' ? entry.details : entry.details ? JSON.stringify(entry.details) : 'Дополнительные сведения отсутствуют.'),
  }
}
async function load(): Promise<void> {
  if (demoMode || olderLoading.value) return
  loading.value = true; error.value = ''
  try {
    const records = readList<AuditEntry>(await api('/audit?limit=' + pageSize), 'audit')
    liveEvents.value = records.map(mapEvent)
    hasOlder.value = records.length === pageSize
  }
  catch (e) { error.value = errorText(e); liveEvents.value = [] }
  finally { loading.value = false }
}
async function loadOlder(): Promise<void> {
  const last = liveEvents.value.at(-1)
  if (demoMode || olderLoading.value || loading.value || !last || !hasOlder.value) return
  olderLoading.value = true; error.value = ''
  try {
    const records = readList<AuditEntry>(await api('/audit?limit=' + pageSize + '&before_id=' + encodeURIComponent(last.id)), 'audit')
    const known = new Set(liveEvents.value.map(e => e.id))
    liveEvents.value = [...liveEvents.value, ...records.map(mapEvent).filter(e => !known.has(e.id))]
    hasOlder.value = records.length === pageSize && records.some(e => !known.has(String(e.id)))
  } catch (e) { error.value = errorText(e) }
  finally { olderLoading.value = false }
}
onMounted(load)

function categoryIcon(type: Category) {
  if (type === 'upload') return IconFileUpload
  if (type === 'deny' || type === 'auth') return IconLock
  if (type === 'permissions') return IconShieldCheck
  return IconRefresh
}

function statusLabel(status: Status): string {
  return status === 'ok' ? 'Готово' : status === 'denied' ? 'Отказ' : 'Ожидание'
}
</script>

<template>
  <section class="events-workspace" aria-label="Журнал публикаций">
    <div v-if="demoMode" class="events-mode"><div class="events-annotation"><IconInfoCircle :size="17" /> <span v-if="mode === 'examples'"><strong>Демонстрационные записи.</strong> Сценарии вымышлены и не отражают реальные действия на сервере.</span><span v-else>Показано пустое состояние, которое будет видно до появления первых событий.</span></div><div class="mode-switch"><button type="button" :aria-pressed="mode === 'examples'" :class="{ active: mode === 'examples' }" @click="mode = 'examples'">Примеры</button><button type="button" :aria-pressed="mode === 'empty'" :class="{ active: mode === 'empty' }" @click="mode = 'empty'">Когда пусто</button></div></div>
    <div v-else class="events-mode"><div class="events-annotation"><IconHistory :size="17" /> Журнал серверных операций</div><button type="button" class="quiet-tool" :disabled="loading || olderLoading" @click="load"><IconRefresh :size="16" /> Обновить</button></div>

    <div v-if="loading" class="state-blank"><IconRefresh :size="21" class="loading-spin" /> Загрузка журнала…</div>
    <div v-else-if="error && !liveEvents.length" class="events-actual-empty"><p role="alert">{{ error }}</p><button class="secondary-button" @click="load">Повторить</button></div>
    <div v-else-if="mode === 'examples' || (mode === 'live' && liveEvents.length)" class="events-log">
      <div class="events-toolbar"><div class="events-types"><button v-for="filter in filters" :key="filter.value" type="button" :aria-pressed="category === filter.value" :class="{ active: category === filter.value }" @click="category = filter.value">{{ filter.title }}</button></div><label class="events-search"><IconSearch :size="17" /><span class="sr-only">Искать события по имени, пути или описанию</span><input v-model="search" type="search" placeholder="Поиск по событиям…" /></label></div>
      <div class="events-day"><span>{{ demoMode ? '18 декабря 2026' : 'Последние события' }}</span><span>{{ filtered.length }} записей</span></div>
      <div v-if="!filtered.length" class="events-no-results"><IconSearch :size="24" /><p>По заданным условиям записей нет.</p><button type="button" @click="category = 'all'; search = ''">Сбросить фильтры</button></div>
      <div v-for="item in filtered" :key="item.id" class="event-item" :class="{ expanded: openId === item.id }">
        <button type="button" class="event-row" :aria-expanded="openId === item.id" @click="openId = openId === item.id ? null : item.id">
          <span class="event-time">{{ item.time }}</span>
          <span class="event-symbol" :class="`event-symbol-${item.status === 'denied' ? 'deny' : item.category}`"><component :is="categoryIcon(item.category)" :size="19" :stroke="1.7" /></span>
          <span class="event-main"><strong>{{ item.title }}</strong><small>{{ item.actor }} <span class="event-path-separator">/</span> <code>{{ item.location }}</code></small></span>
          <span class="event-state" :class="`event-state-${item.status}`"><IconCircleCheck v-if="item.status === 'ok'" :size="15" /><IconCircleX v-else-if="item.status === 'denied'" :size="15" /><IconClock v-else :size="15" />{{ statusLabel(item.status) }}</span>
          <IconChevronDown class="event-expand-icon" :size="16" :stroke="1.7" />
        </button>
        <div v-if="openId === item.id" class="event-details"><span>Подробности</span><p>{{ item.details }}</p><code>{{ item.location }}</code></div>
      </div>
      <div v-if="demoMode" class="events-list-footer">Пример того, как будут группироваться операции.</div>
      <div v-else class="audit-pagination"><span>Загружено {{ liveEvents.length }} событий{{ hasOlder ? ' · поиск по загруженным записям' : '' }}</span><button v-if="hasOlder" type="button" class="secondary-button" :disabled="olderLoading" @click="loadOlder">{{ olderLoading ? 'Загрузка…' : 'Загрузить ещё' }}</button><span v-if="error" role="alert" class="form-error">{{ error }}</span></div>
    </div>
    <div v-else class="events-actual-empty"><div class="events-empty-symbol"><IconHistory :size="36" :stroke="1.45" /></div><h2>Пока нет событий</h2><p>Когда секретари начнут публиковать результаты, здесь появятся загрузки, отказы и изменения доступов.</p><button v-if="demoMode" type="button" class="secondary-button" @click="mode = 'examples'">Посмотреть пример журнала <IconArrowRight :size="16" /></button></div>
  </section>
</template>
