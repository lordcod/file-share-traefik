<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  IconArrowRight as ArrowRight,
  IconArrowUpRight as ArrowUpRight,
  IconCircleCheck as CheckCircle2,
  IconChevronDown as ChevronDown,
  IconChevronRight as ChevronRight,
  IconClock as Clock3,
  IconCopy as Copy,
  IconInfoCircle as Info,
  IconRefresh as RefreshCcw,
  IconSearch as Search,
  IconShieldCheck as ShieldCheck,
  IconSwimming,
  IconKey,
  IconHistory,
  IconLogout,
  IconFolder,
  IconFile,
  IconSettings,
} from '@tabler/icons-vue'
import {
  TabsContent,
  TabsList,
  TabsRoot,
  TabsTrigger,
} from 'reka-ui'
import AccessMatrix from './components/AccessMatrix.vue'
import LiveAccessMatrix from './components/LiveAccessMatrix.vue'
import EventsDemo from './components/EventsDemo.vue'
import AthleteGenerator from './components/AthleteGenerator.vue'
import SystemSettings from './components/SystemSettings.vue'
import { api, ApiError, demoMode, errorText, onUnauthorized, readList, setCsrf, type FileEntry, type Session, type User } from './api'
import {
  CATALOG_URL,
  isCompetition,
  sampleCompetitions,
  sourceTimeText,
  publishTimeText,
  type Competition,
} from './catalog'

type Screen = 'publications' | 'access' | 'events' | 'settings'

function screenFromHash(): Screen {
  const hash = window.location.hash.slice(1)
  return hash === 'access' || hash === 'events' || hash === 'settings' ? hash : 'publications'
}

const screen = ref<Screen>(screenFromHash())
const competitions = ref<Competition[]>([])
const loading = ref(true)
const isSample = ref(false)
const catalogError = ref('')
const search = ref('')
const yearFilter = ref('all')
const seriesFilter = ref('all')
const selectedId = ref<string | null>(null)
const copying = ref('')
const user = ref<User | null>(null)
const authLoading = ref(!demoMode)
const authBusy = ref(false)
const authError = ref('')
const username = ref('')
const password = ref('')
const canManage = computed(() => demoMode || user.value?.role === 'admin')
const canSettings = computed(() => !demoMode && user.value?.role === 'admin')
const authenticated = computed(() => demoMode || !!user.value)
const files = ref<FileEntry[]>([])
const filePath = ref('')
const filesLoading = ref(false)
const filesError = ref('')
let filesRequest: AbortController | null = null

let fetchController: AbortController | null = null

const years = computed(() => [...new Set(competitions.value.map((c) => String(c.year)))].sort().reverse())
const allSeries = computed(() => [...new Set(competitions.value.filter((c) => yearFilter.value === 'all' || String(c.year) === yearFilter.value).map((c) => c.series))].sort())

const displayed = computed(() => {
  const query = search.value.toLocaleLowerCase('ru').trim()
  return competitions.value.filter((c) =>
    (yearFilter.value === 'all' || String(c.year) === yearFilter.value)
    && (seriesFilter.value === 'all' || c.series === seriesFilter.value)
    && (!query || `${c.title} ${c.id} ${c.series}`.toLocaleLowerCase('ru').includes(query)),
  ).sort((a, b) => {
    // Audit sequence is authoritative when multiple FTP changes share a second.
    // Unknown historic changes are last, never ordered by meet/session dates.
    const aId = a.last_change_id ?? -1
    const bId = b.last_change_id ?? -1
    if (aId !== bId) return bId - aId
    return a.title.localeCompare(b.title, 'ru') || a.id.localeCompare(b.id)
  })
})

const selected = computed(() => competitions.value.find((c) => c.id === selectedId.value) ?? null)

watch(displayed, (items) => {
  if (!items.some((c) => c.id === selectedId.value)) selectedId.value = items[0]?.id ?? null
})

watch(yearFilter, () => { seriesFilter.value = 'all' })

async function loadCatalog(): Promise<void> {
  fetchController?.abort()
  const controller = new AbortController()
  fetchController = controller
  loading.value = true
  catalogError.value = ''
  try {
    const data = demoMode ? sampleCompetitions : readList<Competition>(await api('/publications', 'GET', undefined, controller.signal), 'competitions')
    if (controller.signal.aborted) return
    if (!data.every(isCompetition)) throw new Error('Неизвестный формат каталога')
    competitions.value = data
    isSample.value = demoMode
    // Refresh the currently selected directory even if the selected competition
    // did not change; the FTP contents may have changed since the last listing.
    if (selectedId.value && data.some(c => c.id === selectedId.value)) {
      void loadFiles(filePath.value || '/' + selectedId.value)
    }
  } catch (error) {
    if (controller.signal.aborted) return
    catalogError.value = error instanceof Error ? error.message : 'Не удалось прочитать каталог'
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

function onHashChange(): void {
  const target = screenFromHash()
  if (target !== 'access') focusedPublication.value = null
  screen.value = (target === 'access' && !canManage.value) || (target === 'settings' && !canSettings.value) ? 'publications' : target
}

function clearSession(): void {
  fetchController?.abort()
  filesRequest?.abort()
  user.value = null
  setCsrf('')
  competitions.value = []
  files.value = []
  selectedId.value = null
  search.value = ''
  yearFilter.value = 'all'
  seriesFilter.value = 'all'
  filePath.value = ''
  filesLoading.value = false
  filesError.value = ''
  focusedPublication.value = null
  copying.value = ''
  password.value = ''
}

function acceptSession(session: Session): void {
  if (!session.user?.username) throw new Error('Не удалось получить данные учётной записи')
  setCsrf(session.csrf_token || '')
  user.value = session.user
  onHashChange()
  void loadCatalog()
}

async function restoreSession(): Promise<void> {
  authLoading.value = true
  authError.value = ''
  try { acceptSession(await api<Session>('/auth/me')) }
  catch (error) { if (!(error instanceof ApiError && error.status === 401)) authError.value = errorText(error) }
  finally { authLoading.value = false }
}

async function login(): Promise<void> {
  if (authBusy.value) return
  authBusy.value = true
  authError.value = ''
  try {
    const session = await api<Session>('/auth/login', 'POST', { username: username.value.trim(), password: password.value })
    acceptSession(session.user ? session : await api<Session>('/auth/me'))
  } catch (error) { authError.value = errorText(error) }
  finally { password.value = ''; authBusy.value = false }
}

async function logout(): Promise<void> {
  if (authBusy.value) return
  authBusy.value = true
  authError.value = ''
  try { await api('/auth/logout', 'POST'); clearSession() }
  catch (error) { if (error instanceof ApiError && error.status === 401) clearSession(); else authError.value = errorText(error) }
  finally { authBusy.value = false }
}

async function loadFiles(path: string): Promise<void> {
  filesRequest?.abort()
  files.value = []
  filePath.value = path
  filesError.value = ''
  filesLoading.value = false
  if (demoMode || !authenticated.value || !path) return
  const controller = new AbortController()
  filesRequest = controller
  filesLoading.value = true
  try {
    const data = readList<FileEntry>(await api('/files?path=' + encodeURIComponent(path), 'GET', undefined, controller.signal), 'files')
    if (!controller.signal.aborted) files.value = data
  } catch (error) { if (!controller.signal.aborted) filesError.value = errorText(error) }
  finally { if (!controller.signal.aborted) filesLoading.value = false }
}
watch(selectedId, (id) => { void loadFiles(id ? '/' + id : '') })
function directory(entry: FileEntry): boolean { return entry.is_dir === true || entry.type === 'directory' || entry.type === 'dir' }
function upDirectory(): void {
  const parent = filePath.value.replace(/\/$/, '').split('/').slice(0, -1).join('/')
  if (selected.value && parent.startsWith('/' + selected.value.id)) void loadFiles(parent)
}

onMounted(() => {
  window.addEventListener('hashchange', onHashChange)
  onUnauthorized(() => { clearSession(); authError.value = 'Сессия истекла. Войдите снова.' })
  if (demoMode) void loadCatalog()
  else void restoreSession()
})
onUnmounted(() => {
  window.removeEventListener('hashchange', onHashChange)
  fetchController?.abort()
  filesRequest?.abort()
})

async function copyText(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value)
    copying.value = 'Путь скопирован'
  } catch {
    copying.value = 'Не удалось скопировать: выделите путь вручную'
  }
}

function navigateTo(target: Screen, preserveFocus = false): void {
  if ((target === 'access' && !canManage.value) || (target === 'settings' && !canSettings.value)) return
  if (!preserveFocus) focusedPublication.value = null
  screen.value = target
  window.location.hash = target === 'publications' ? '' : target
  window.scrollTo({ top: 0, behavior: 'auto' })
}

function publicationUrl(publication: Competition): string {
  try {
    const url = new URL(publication.url, CATALOG_URL)
    if (['https:', 'http:'].includes(url.protocol)) return url.href
  } catch { /* use the canonical path below */ }
  return publicFileUrl('/' + publication.id + '/index.html') || '#'
}

function publicFileUrl(path: string): string | null {
  const root = selected.value ? '/' + selected.value.id + '/' : ''
  if (!root || !path.startsWith(root)) return null
  const segments = path.slice(1).split('/')
  if (segments.some(s => !s || s === '.' || s === '..' || s.startsWith('.') || /[\\\x00-\x1f]/.test(s))) return null
  try {
    const base = new URL(CATALOG_URL)
    if (!['https:', 'http:'].includes(base.protocol)) return null
    return new URL('/' + segments.map(encodeURIComponent).join('/'), base.origin).href
  } catch { return null }
}

// The FTP server remains unchanged. The selected publication is only used
// to prefill the demo access matrix and its path-checking example.
const focusedPublication = ref<Competition | null>(null)

function selectPublication(publication: Competition): void {
  selectedId.value = publication.id
}

function goToAccessForSelected(): void {
  focusedPublication.value = selected.value
  navigateTo('access', true)
}
</script>

<template>
  <div v-if="!authenticated" class="login-shell">
    <div class="login-card">
      <div class="brand-lockup"><img src="/swimtab-horizontal.svg" alt="SwimTab" /><span class="brand-divider"></span><span class="brand-product">PANEL</span></div>
      <div v-if="authLoading" class="state-blank"><RefreshCcw :size="21" class="loading-spin" /> Проверяем сессию…</div>
      <template v-else>
        <h1>Вход в панель</h1>
        <p class="lead">Для администратора — действующие логин и пароль FTP.</p>
        <form class="add-rule-form" @submit.prevent="login">
          <label class="field"><span>Логин</span><input v-model="username" autocomplete="username" required /></label>
          <label class="field"><span>Пароль</span><input v-model="password" type="password" autocomplete="current-password" required /></label>
          <p v-if="authError" class="form-error" role="alert">{{ authError }}</p>
          <button type="submit" class="primary-button form-submit" :disabled="authBusy">Войти <ArrowRight :size="16" /></button>
        </form>
      </template>
    </div>
  </div>
  <div v-else class="desk-shell">
    <header class="topbar">
      <div class="topbar-inner">
        <a class="brand-lockup" href="#" aria-label="SwimTab Panel — публикации" @click.prevent="navigateTo('publications')">
          <img src="/swimtab-horizontal.svg" alt="SwimTab" />
          <span class="brand-divider" aria-hidden="true"></span>
          <span class="brand-product">PANEL</span>
        </a>

        <nav class="primary-nav" aria-label="Главные разделы">
          <button type="button" :class="{ active: screen === 'publications' }" :aria-current="screen === 'publications' ? 'page' : undefined" @click="navigateTo('publications')"><IconSwimming :size="18" :stroke="1.7" /> Публикации</button>
          <button v-if="canManage" type="button" :class="{ active: screen === 'access' }" :aria-current="screen === 'access' ? 'page' : undefined" @click="navigateTo('access')"><IconKey :size="18" :stroke="1.7" /> Доступы</button>
          <button type="button" :class="{ active: screen === 'events' }" :aria-current="screen === 'events' ? 'page' : undefined" @click="navigateTo('events')"><IconHistory :size="18" :stroke="1.7" /> События</button>
          <button v-if="canSettings" type="button" :class="{ active: screen === 'settings' }" :aria-current="screen === 'settings' ? 'page' : undefined" @click="navigateTo('settings')"><IconSettings :size="18" :stroke="1.7" /> Системные параметры</button>
        </nav>

        <div class="topbar-end">
          <span v-if="demoMode" class="prototype-mark"><span class="mark-dot"></span>Демо</span>
          <template v-else><span class="prototype-mark account-label">{{ user?.display_name || user?.username }}</span><button type="button" class="quiet-tool" title="Выйти" aria-label="Выйти" :disabled="authBusy" @click="logout"><IconLogout :size="18" :stroke="1.7" /></button></template>
        </div>
      </div>
    </header>

    <div class="work-area">
      <p v-if="authError" class="form-error session-error" role="alert">{{ authError }}</p>
      <main v-if="screen === 'publications'" class="page-body" aria-labelledby="page-title">
        <div class="page-heading">
          <div>
            <h1 id="page-title">Соревнования <span class="title-count">{{ competitions.length }}</span></h1>
            <p class="lead">Публикации Splash Meet Manager</p>
          </div>
          <a class="quiet-link" href="https://swimtab.ru/" target="_blank" rel="noopener noreferrer">Открыть каталог <ArrowUpRight :size="15" /></a>
        </div>

        <div v-if="isSample || catalogError" class="source-note" role="status">
          <Info :size="17" />
          <span v-if="isSample">Демонстрационные публикации, не актуальные данные.</span>
          <span v-else>Не удалось обновить каталог: {{ catalogError }}. {{ competitions.length ? 'Отображается последняя загруженная версия.' : '' }}</span>
          <button type="button" @click="loadCatalog">Повторить</button>
        </div>

        <div class="publications-layout">
          <section class="publication-list" aria-label="Список соревнований">
            <div class="list-toolbar">
              <label class="search-field">
                <Search :size="18" aria-hidden="true" />
                <span class="sr-only">Поиск по названию соревнования, серии или пути</span>
                <input v-model="search" type="search" placeholder="Название, серия или путь…" />
              </label>
              <label class="filter-select">
                <span class="sr-only">Год соревнования</span>
                <select v-model="yearFilter" aria-label="Год соревнования">
                  <option value="all">Все годы</option>
                  <option v-for="year in years" :key="year" :value="year">{{ year }}</option>
                </select>
                <ChevronDown :size="16" aria-hidden="true" />
              </label>
              <label class="filter-select series-select">
                <span class="sr-only">Серия соревнований</span>
                <select v-model="seriesFilter" aria-label="Серия соревнований">
                  <option value="all">Все серии</option>
                  <option v-for="series in allSeries" :key="series" :value="series">{{ series }}</option>
                </select>
                <ChevronDown :size="16" aria-hidden="true" />
              </label>
            </div>

            <div class="list-caption">
              <span>{{ loading ? 'Загрузка каталога…' : `${displayed.length} из ${competitions.length} публикаций · последние изменения сверху` }}</span>
              <button type="button" class="refresh-button" :disabled="loading" @click="loadCatalog"><RefreshCcw :size="15" /> Обновить</button>
            </div>
            <div class="table-head" aria-hidden="true"><span>СОРЕВНОВАНИЕ</span><span>ПУТЬ</span><span></span></div>

            <div v-if="loading && !competitions.length" class="state-blank"><RefreshCcw :size="21" class="loading-spin" />Загружаем соревнования…</div>
            <div v-else-if="!displayed.length" class="state-blank"><Search :size="21" />По выбранным условиям ничего нет. Попробуйте убрать фильтры.</div>
            <div v-else class="publication-rows">
              <button
                v-for="publication in displayed"
                :key="publication.id"
                type="button"
                class="publication-row"
                :class="{ selected: selectedId === publication.id }"
                :aria-pressed="selectedId === publication.id"
                @click="selectPublication(publication)"
              >
                <span class="row-name">
                  <span class="series-marker">{{ publication.series }}</span>
                  <span class="publication-text"><strong>{{ publication.title }}</strong><small>{{ publishTimeText(publication.last_changed_at) ? `Обновлено на FTP: ${publishTimeText(publication.last_changed_at)}` : 'Нет данных о последнем изменении на FTP' }}</small></span>
                </span>
                <span class="row-path">{{ publication.year }}/{{ publication.series }}/{{ publication.code }}</span>
                <ChevronRight class="row-chevron" :size="16" />
              </button>
            </div>
          </section>

          <aside class="inspector" aria-label="Подробности публикации">
            <template v-if="selected">
              <div class="inspector-top">
                <div class="inspector-number">{{ selected.year }} <span>/</span> {{ selected.series }} <span>/</span> {{ selected.code }}</div>
                <h2>{{ selected.title }}</h2>
                <div class="catalog-indicator"><CheckCircle2 :size="15" /> {{ isSample ? 'Пример из каталога' : 'Есть в публичном каталоге' }}</div>
              </div>

              <TabsRoot class="inspector-tabs" default-value="details">
                <TabsList class="inspector-tab-list" aria-label="Сведения о публикации">
                  <TabsTrigger value="details">Сведения</TabsTrigger>
                  <TabsTrigger value="permissions">Доступ</TabsTrigger>
                  <TabsTrigger v-if="canManage" value="athletes">Мой старт</TabsTrigger>
                </TabsList>
                <TabsContent value="details" class="inspector-content">
                  <div class="detail-item">
                    <span class="detail-label">ПУБЛИЧНЫЙ АДРЕС</span>
                    <a class="detail-link" :href="publicationUrl(selected)" target="_blank" rel="noopener noreferrer">Открыть результат <ArrowUpRight :size="15" /></a>
                  </div>
                  <div class="detail-item">
                    <span class="detail-label">ПУТЬ ПУБЛИКАЦИИ</span>
                    <div class="path-copy"><code>/{{ selected.id }}/index.html</code><button type="button" aria-label="Скопировать путь" @click="copyText(`/${selected.id}/index.html`)"><Copy :size="15" /></button></div>
                  </div>
                  <div class="detail-item">
                    <span class="detail-label">ОБНОВЛЕНО В SPLASH HTML</span>
                    <div class="detail-value"><Clock3 :size="15" /> {{ sourceTimeText(selected.sourceUpdatedAtLocal) }}</div>
                  </div>
                  <div class="detail-item">
                    <span class="detail-label">ПОСЛЕДНЯЯ ЗАГРУЗКА ПО FTP</span>
                    <div class="detail-value">{{ selected.last_publisher ? `Пользователь: ${selected.last_publisher}` : 'Нет данных о загрузившем пользователе' }}</div>
                    <p v-if="publishTimeText(selected.last_published_at)" class="detail-footnote">{{ publishTimeText(selected.last_published_at) }}</p>
                  </div>
                  <div class="detail-item">
                    <span class="detail-label">ПОСЛЕДНЕЕ ИЗМЕНЕНИЕ НА FTP</span>
                    <div class="detail-value"><Clock3 :size="15" /> {{ publishTimeText(selected.last_changed_at) || 'Нет данных в журнале FTP' }}</div>
                    <p v-if="selected.last_changed_by" class="detail-footnote">Пользователь: {{ selected.last_changed_by }}</p>
                  </div>
                  <div class="detail-item last-item">
                    <span class="detail-label">ФАЙЛЫ В ПАПКЕ</span>
                    <button v-if="!demoMode && filePath && filePath !== '/' + selected.id" type="button" class="quiet-link" @click="upDirectory">← Назад</button>
                    <p v-if="demoMode" class="detail-empty">В демо файлы не загружаются.</p>
                    <p v-else-if="filesLoading" class="detail-empty">Загрузка файлов…</p>
                    <p v-else-if="filesError" class="form-error" role="alert">{{ filesError }} <button class="quiet-link" @click="loadFiles(filePath)">Повторить</button></p>
                    <template v-else>
                      <p v-if="!files.length" class="detail-empty">В папке нет файлов.</p>
                      <div v-for="file in files" :key="file.path" class="file-entry">
                        <button v-if="directory(file)" type="button" class="quiet-link" @click="loadFiles(file.path)"><IconFolder :size="15" /> {{ file.name }}</button>
                        <span v-else><IconFile :size="15" /> <a v-if="publicFileUrl(file.path)" :href="publicFileUrl(file.path)!" target="_blank" rel="noopener noreferrer" class="file-link">{{ file.name }}</a><template v-else>{{ file.name }}</template> <small v-if="file.size != null">{{ file.size }} Б</small></span>
                      </div>
                    </template>
                  </div>
                </TabsContent>
                <TabsContent value="permissions" class="inspector-content">
                  <div class="permission-empty"><ShieldCheck :size="25" /><strong>Кто может публиковать?</strong><p>{{ canManage ? 'Посмотрите правила для этой области в матрице операций.' : 'Настройка правил доступна администратору.' }}</p></div>
                  <button v-if="canManage" type="button" class="secondary-button full-width" @click="goToAccessForSelected">Открыть редактор прав <ArrowRight :size="16" /></button>
                </TabsContent>
                <TabsContent v-if="canManage" value="athletes" class="athletes-tab-content">
                  <AthleteGenerator :key="selected.id" :publication="selected" :demo="demoMode" />
                </TabsContent>
              </TabsRoot>
            </template>
            <div v-else class="state-blank inspector-empty">Выберите соревнование в списке слева.</div>
          </aside>
        </div>
      </main>

      <main v-else-if="screen === 'access'" class="page-body access-page" aria-labelledby="page-title">
        <div class="page-heading compact-heading">
          <div>
            <h1 id="page-title">Доступы</h1>
            <p class="lead">Кто может создавать, заменять и удалять файлы соревнований.</p>
          </div>
        </div>
        <AccessMatrix v-if="demoMode" :competitions="competitions" :focus-publication="focusedPublication" />
        <LiveAccessMatrix v-else :competitions="competitions" :focus-publication="focusedPublication" :current-user-id="user?.id" />
      </main>

      <main v-else-if="screen === 'settings' && canSettings" class="page-body" aria-labelledby="page-title">
        <div class="page-heading compact-heading">
          <div><h1 id="page-title">Системные параметры</h1><p class="lead">Общие настройки SwimTab Panel.</p></div>
        </div>
        <SystemSettings />
      </main>
      <main v-else class="page-body events-page" aria-labelledby="page-title">
        <div class="page-heading compact-heading">
          <div>
            <h1 id="page-title">События</h1>
            <p class="lead">История загрузок, отказов и изменения доступов.</p>
          </div>
        </div>
        <EventsDemo />
      </main>
    </div>

    <footer class="desk-footer"><div><span>SwimTab Panel <span v-if="demoMode" class="footer-dot">/ Демо</span></span><span v-if="copying" class="copy-feedback" role="status">{{ copying }}</span></div><span v-if="demoMode">Без доступа к FTP</span></footer>
  </div>
</template>
