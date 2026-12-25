<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { IconArrowUpRight, IconCircleCheck, IconFileUpload, IconInfoCircle, IconBroadcast } from '@tabler/icons-vue'
import { api, errorText } from '../api'
import { publishTimeText, type Competition } from '../catalog'

const props = defineProps<{ publication: Competition; demo: boolean }>()
type Summary = {
  name: string
  city: string
  dates: string
  athletes: number
  races: number
  events: number
  results: number
  result_records: number
  relay_starts: number
  heat_times: number
  warnings: string[]
}
type Preview = { summary: Summary; publication_name: string; review_id: string }
type Published = { published: boolean; url: string; summary: Summary }
type Source = 'lenex' | 'live-info'
type Status = {
  published: boolean
  url: string
  source: Source | null
  updated_at: string | null
  revision: string | null
  live_connected: boolean
  live_expected_name: string | null
  live_bound?: boolean
  live_last_seen_at?: string | null
}
type LiveToken = { token: string; publication_id: string; expected_name: string }

const fileInput = ref<HTMLInputElement | null>(null)
const chosenFile = ref<File | null>(null)
const reviewId = ref('')
const publicationName = ref('')
const summary = ref<Summary | null>(null)
const busy = ref(false)
const fileError = ref('')
const apiError = ref('')
const saved = ref(false)
const existing = ref(false)
const loadingStatus = ref(false)
const source = ref<Source>('lenex')
const status = ref<Status | null>(null)
const expectedName = ref(props.publication.title)
const liveToken = ref('')
const tokenCopied = ref(false)
const liveBusy = ref(false)
const liveError = ref('')
const syncUrl = 'https://panel.swimtab.ru/api/athletes/live/sync'
const controlsBusy = computed(() => busy.value || liveBusy.value || loadingStatus.value)
let generation = 0
let statusTimer: ReturnType<typeof setInterval> | undefined
let statusPolling = false
type FilePicker = (options: { multiple: boolean; types: { description: string; accept: Record<string, string[]> }[] }) => Promise<FileSystemFileHandle[]>
const filePicker = (window as Window & { showOpenFilePicker?: FilePicker }).showOpenFilePicker
const fileHandle = shallowRef<FileSystemFileHandle | null>(null)
const watchingFile = ref(false)
const watchMessage = ref('')
let watchTimer: ReturnType<typeof setInterval> | undefined
let publishedSignature = ''
let observedSignature = ''
let polling = false
const signature = (file: File) => `${file.size}:${file.lastModified}`

function stopWatching(message = ''): void {
  if (watchTimer !== undefined) clearInterval(watchTimer)
  watchTimer = undefined
  watchingFile.value = false
  observedSignature = ''
  watchMessage.value = message
}

const validPreview = computed(() => Boolean(summary.value && reviewId.value))
const pageUrl = computed(() => 'https://swimtab.ru/' + props.publication.id.split('/').map(encodeURIComponent).join('/') + '/athletes.html')

function reset(): void {
  generation++
  stopWatching()
  fileHandle.value = null
  publishedSignature = ''
  chosenFile.value = null
  reviewId.value = ''
  publicationName.value = ''
  summary.value = null
  fileError.value = ''
  apiError.value = ''
  saved.value = false
  existing.value = false
  busy.value = false
  loadingStatus.value = false
  source.value = 'lenex'
  status.value = null
  expectedName.value = props.publication.title
  liveToken.value = ''
  tokenCopied.value = false
  liveBusy.value = false
  liveError.value = ''
  if (fileInput.value) fileInput.value.value = ''
}

async function loadStatus(restoreName = false): Promise<void> {
  if (props.demo) return
  const sequence = generation
  loadingStatus.value = true
  try {
    const result = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(props.publication.id))
    if (sequence === generation) {
      status.value = result
      existing.value = result.published
      if (restoreName) expectedName.value = result.live_expected_name ?? props.publication.title
      if (result.live_connected === false) liveToken.value = ''
    }
  } catch (error) {
    if (sequence === generation) {
      status.value = null
      if (source.value === 'live-info') liveError.value = errorText(error)
      else apiError.value = errorText(error)
    }
  } finally {
    if (sequence === generation) loadingStatus.value = false
  }
}

async function refreshLiveStatus(): Promise<void> {
  if (props.demo || source.value !== 'live-info' || controlsBusy.value || statusPolling || document.hidden) return
  const sequence = generation
  statusPolling = true
  try {
    const result = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(props.publication.id))
    if (sequence !== generation || source.value !== 'live-info' || controlsBusy.value) return
    status.value = result
    existing.value = result.published
    if (!result.live_connected) liveToken.value = ''
  } catch {
    // Do not discard the current form or one-time token on a transient outage.
  } finally { statusPolling = false }
}

watch(() => props.publication.id, () => { reset(); void loadStatus(true) }, { flush: 'sync' })
onMounted(() => {
  void loadStatus(true)
  statusTimer = setInterval(() => { void refreshLiveStatus() }, 15000)
})
onUnmounted(() => { generation++; stopWatching(); if (statusTimer !== undefined) clearInterval(statusTimer) })

function chooseSource(next: Source): void {
  if (controlsBusy.value || source.value === next) return
  stopWatching()
  liveToken.value = ''
  tokenCopied.value = false
  source.value = next
  if (next === 'live-info') void loadStatus(true)
}

async function createLiveToken(): Promise<void> {
  if (props.demo || controlsBusy.value || !expectedName.value.trim()) return
  const sequence = generation
  const publicationId = props.publication.id
  liveBusy.value = true
  liveError.value = ''
  liveToken.value = ''
  tokenCopied.value = false
  try {
    const result = await api<LiveToken>('/athletes/live/token', 'POST', {
      publication_id: publicationId, expected_name: expectedName.value.trim(),
    })
    if (sequence !== generation || props.publication.id !== publicationId) return
    if (result.publication_id !== publicationId || !result.token) throw new Error('Сервер вернул неожиданные данные подключения.')
    expectedName.value = result.expected_name
    liveToken.value = result.token
    await loadStatus()
  } catch (error) {
    if (sequence === generation) {
      liveError.value = errorText(error)
      status.value = null
    }
  } finally {
    if (sequence === generation) liveBusy.value = false
  }
}

async function revokeLiveToken(): Promise<void> {
  if (props.demo || controlsBusy.value) return
  const sequence = generation
  liveBusy.value = true
  liveError.value = ''
  liveToken.value = ''
  tokenCopied.value = false
  try {
    const result = await api<{ revoked: boolean }>('/athletes/live/revoke', 'POST', { publication_id: props.publication.id })
    if (sequence !== generation) return
    if (!result.revoked) throw new Error('Сервер не подтвердил отключение.')
    await loadStatus()
  } catch (error) {
    if (sequence === generation) {
      liveError.value = errorText(error)
      status.value = null
    }
  } finally {
    if (sequence === generation) liveBusy.value = false
  }
}

async function copyToken(): Promise<void> {
  const sequence = generation
  const token = liveToken.value
  try {
    await navigator.clipboard.writeText(token)
    if (sequence === generation && liveToken.value === token) tokenCopied.value = true
  } catch {
    if (sequence === generation) liveError.value = 'Не удалось скопировать автоматически. Выделите токен и скопируйте вручную.'
  }
}

function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const value = typeof reader.result === 'string' ? reader.result : ''
      const marker = value.indexOf(',')
      marker < 0 ? reject(new Error('Не удалось прочитать файл.')) : resolve(value.slice(marker + 1))
    }
    reader.onerror = () => reject(new Error('Не удалось прочитать файл.'))
    reader.readAsDataURL(file)
  })
}

async function selectFile(event: Event): Promise<void> {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  target.value = ''
  await checkFile(file)
}

async function selectWatchedFile(): Promise<void> {
  if (!filePicker || controlsBusy.value || props.demo) return
  const sequence = generation
  try {
    const [handle] = await filePicker.call(window, {
      multiple: false,
      types: [{ description: 'LENEX', accept: { 'application/xml': ['.lef', '.lxf', '.xml'] } }],
    })
    if (handle) {
      const file = await handle.getFile()
      if (sequence === generation && source.value === 'lenex') await checkFile(file, handle)
    }
  } catch (error) {
    if (sequence === generation && !(error instanceof DOMException && error.name === 'AbortError')) fileError.value = errorText(error)
  }
}

async function checkFile(file: File | null, handle: FileSystemFileHandle | null = null): Promise<void> {
  if (source.value !== 'lenex' || controlsBusy.value || props.demo) return
  stopWatching()
  fileHandle.value = handle
  publishedSignature = ''
  const sequence = ++generation
  chosenFile.value = file
  reviewId.value = ''
  publicationName.value = ''
  summary.value = null
  apiError.value = ''
  fileError.value = ''
  saved.value = false
  if (!file) return
  if (!/\.(lef|lxf|xml)$/i.test(file.name)) {
    fileError.value = 'Нужен файл LENEX (.lef, .lxf или .xml).'
    return
  }
  if (!file.size || file.size > 15 * 1024 * 1024) {
    fileError.value = 'Размер файла — от 1 байта до 15 МБ.'
    return
  }
  if (props.demo) {
    fileError.value = 'В демонстрационном режиме загрузка LENEX недоступна.'
    return
  }
  busy.value = true
  try {
    const encoded = await readAsBase64(file)
    if (generation !== sequence) return
    const publicationId = props.publication.id
    const result = await api<Preview>('/athletes/check', 'POST', {
      publication_id: publicationId, filename: file.name, content_base64: encoded,
    })
    if (generation !== sequence || props.publication.id !== publicationId) return
    reviewId.value = result.review_id
    publicationName.value = result.publication_name
    summary.value = result.summary
  } catch (error) {
    if (generation === sequence) fileError.value = errorText(error)
  } finally {
    if (generation === sequence) busy.value = false
  }
}

async function publish(): Promise<void> {
  if (controlsBusy.value || !validPreview.value || !chosenFile.value || props.demo) return
  const sequence = generation
  const publicationId = props.publication.id
  busy.value = true
  apiError.value = ''
  saved.value = false
  try {
    const response = await api<Published>('/athletes/publish', 'POST', {
      publication_id: publicationId, review_id: reviewId.value,
    })
    if (sequence !== generation || props.publication.id !== publicationId) return
    existing.value = response.published
    saved.value = true
    publishedSignature = signature(chosenFile.value)
    liveToken.value = ''
    await loadStatus()
  } catch (error) {
    if (sequence === generation) apiError.value = errorText(error)
  } finally {
    if (sequence === generation) busy.value = false
  }
}

function toggleWatching(): void {
  if (watchingFile.value) {
    stopWatching('Автообновление остановлено.')
    return
  }
  if (!fileHandle.value || !saved.value || !publishedSignature || busy.value) return
  watchingFile.value = true
  watchMessage.value = 'Следим за файлом, пока открыта карточка соревнования.'
  watchTimer = setInterval(() => { void pollFile() }, 10000)
}

async function pollFile(): Promise<void> {
  const handle = fileHandle.value
  if (!watchingFile.value || !handle || busy.value || polling) return
  const sequence = generation
  const publicationId = props.publication.id
  const current = () => sequence === generation && props.publication.id === publicationId
    && fileHandle.value === handle && watchingFile.value
  polling = true
  try {
    const file = await handle.getFile()
    if (!current()) return
    const nextSignature = signature(file)
    if (nextSignature === publishedSignature) { observedSignature = ''; return }
    // Let an export settle across two polls before ingesting it.
    if (nextSignature !== observedSignature) { observedSignature = nextSignature; return }
    if (!file.size || file.size > 15 * 1024 * 1024) throw new Error('Недопустимый размер обновлённого файла.')
    busy.value = true
    const encoded = await readAsBase64(file)
    if (!current()) return
    const result = await api<Preview>('/athletes/check', 'POST', {
      publication_id: publicationId, filename: file.name, content_base64: encoded,
    })
    if (!current()) return
    const normalized = (name: string) => name.trim().replace(/\s+/g, ' ').toLocaleLowerCase('ru')
    if (!summary.value || normalized(result.summary.name) !== normalized(summary.value.name)) {
      throw new Error('Название соревнования в файле изменилось. Нужна ручная проверка.')
    }
    if (signature(await handle.getFile()) !== nextSignature || !current()) return
    const published = await api<Published>('/athletes/publish', 'POST', {
      publication_id: publicationId, review_id: result.review_id,
    })
    if (!current()) return
    chosenFile.value = file
    summary.value = published.summary
    reviewId.value = result.review_id
    publicationName.value = result.publication_name
    existing.value = published.published
    saved.value = published.published
    publishedSignature = nextSignature
    observedSignature = ''
    watchMessage.value = 'Страница автоматически обновлена. Продолжаем следить за файлом.'
    liveToken.value = ''
    await loadStatus()
  } catch (error) {
    if (current()) stopWatching('Автообновление остановлено: ' + errorText(error))
  } finally {
    polling = false
    if (sequence === generation) busy.value = false
  }
}
</script>

<template>
  <div class="athlete-maker">
    <div class="maker-intro">
      <h3>Настроить «Мой старт»</h3>
      <p>Поиск спортсменов, расписание заплывов и результаты рядом с протоколами.</p>
      <div v-if="existing" class="maker-current"><IconCircleCheck :size="16" aria-hidden="true" /> Страница опубликована. <a :href="pageUrl" target="_blank" rel="noopener noreferrer">Открыть <IconArrowUpRight :size="14" /></a></div>
      <p v-else-if="loadingStatus" class="maker-muted">Проверяем наличие страницы…</p>
      <p v-if="status?.source" class="maker-muted">Источник страницы: {{ status.source === 'lenex' ? 'LENEX' : 'Live Info' }}<span v-if="publishTimeText(status.updated_at)"> · {{ publishTimeText(status.updated_at) }}</span></p>
    </div>

    <div class="maker-source" role="group" aria-label="Способ публикации">
      <button type="button" :aria-pressed="source === 'lenex'" :disabled="controlsBusy" @click="chooseSource('lenex')">
        <IconFileUpload :size="19" :stroke="1.7" aria-hidden="true" />
        <span><strong>LENEX</strong><small>Из файла</small></span>
      </button>
      <button type="button" :aria-pressed="source === 'live-info'" :disabled="controlsBusy" @click="chooseSource('live-info')">
        <IconBroadcast :size="19" :stroke="1.7" aria-hidden="true" />
        <span><strong>Live Info</strong><small>Из Meet Manager</small></span>
      </button>
    </div>

    <template v-if="source === 'lenex'">
    <section class="maker-step" aria-labelledby="maker-file-heading">
      <div class="maker-step-header"><span class="maker-number">1</span><div><h4 id="maker-file-heading">Файл соревнования</h4><p>Экспорт LENEX из Splash Meet Manager.</p></div></div>
      <label class="maker-upload" for="athletes-lenex-file">
        <IconFileUpload :size="22" :stroke="1.7" aria-hidden="true" />
        <span>{{ chosenFile?.name || 'Выбрать файл LENEX' }}</span>
        <input id="athletes-lenex-file" ref="fileInput" type="file" accept=".lef,.lxf,.xml" :disabled="controlsBusy || demo" :aria-describedby="fileError ? 'maker-file-error' : 'maker-file-helper'" @change="selectFile" />
      </label>
      <small id="maker-file-helper" class="maker-hint">.lef, .lxf, .xml · до 15 МБ</small>
      <button v-if="filePicker && !demo" type="button" class="maker-watch-button" :disabled="controlsBusy" @click="selectWatchedFile">Выбрать файл для автообновления</button>
      <p v-if="busy && !summary" class="maker-muted" role="status">Читаем и проверяем файл…</p>
      <p v-if="fileError" id="maker-file-error" class="maker-error" role="alert">{{ fileError }}</p>
    </section>

    <section class="maker-step" aria-labelledby="maker-check-heading">
      <div class="maker-step-header"><span class="maker-number">2</span><div><h4 id="maker-check-heading">Проверка</h4><p>Данные из выбранного файла.</p></div></div>
      <p v-if="!summary" class="maker-empty">Выберите LENEX, чтобы проверить состав участников и программу.</p>
      <template v-else>
        <p class="maker-meet">{{ summary.name }}<small>{{ summary.dates }} · {{ summary.city }}</small></p>
        <p v-if="publicationName && publicationName.trim() !== summary.name.trim()" class="maker-hint">Выбранная публикация: {{ publicationName }}. Сверьте название соревнования перед публикацией.</p>
        <div class="maker-stats"><div><strong>{{ summary.athletes }}</strong><span>спортсменов</span></div><div><strong>{{ summary.races }}</strong><span>стартов</span></div><div><strong>{{ summary.events }}</strong><span>дистанций</span></div></div>
        <p class="maker-results">{{ summary.result_records }} записей результатов · {{ summary.heat_times }} стартов с точным временем заплыва<span v-if="summary.relay_starts"> · {{ summary.relay_starts }} эстафет</span></p>
        <ul v-if="summary.warnings.length" class="maker-warnings"><li v-for="warning in summary.warnings" :key="warning"><IconInfoCircle :size="15" aria-hidden="true" /> {{ warning }}</li></ul>
      </template>
    </section>

    <section class="maker-step maker-last" aria-labelledby="maker-publish-heading">
      <div class="maker-step-header"><span class="maker-number">3</span><div><h4 id="maker-publish-heading">Публикация</h4><p>Страница появится рядом с index.html.</p></div></div>
      <div class="maker-address"><span>АДРЕС СТРАНИЦЫ</span><code>/{{ publication.id }}/athletes.html</code></div>
      <p v-if="status?.live_connected" class="maker-hint">Публикация из LENEX отключит действующий токен Live Info.</p>
      <button type="button" class="primary-button maker-publish" :disabled="!validPreview || controlsBusy || demo" @click="publish">{{ busy && summary ? 'Публикуем…' : existing ? 'Обновить страницу' : 'Опубликовать страницу' }}</button>
      <p v-if="apiError" class="maker-error" role="alert">{{ apiError }}</p>
      <div v-if="saved" class="maker-success" role="status"><IconCircleCheck :size="17" aria-hidden="true" /> <div><strong>Страница опубликована</strong><a :href="pageUrl" target="_blank" rel="noopener noreferrer">Открыть «Мой старт» <IconArrowUpRight :size="14" /></a></div></div>
      <button v-if="fileHandle && saved" type="button" class="maker-watch-button" :disabled="busy" @click="toggleWatching">{{ watchingFile ? 'Остановить автообновление' : 'Включить автообновление' }}</button>
      <p v-if="watchMessage" class="maker-muted" role="status">{{ watchMessage }}</p>
    </section>
    </template>

    <template v-else>
      <section class="maker-step" aria-labelledby="maker-live-heading">
        <div class="maker-step-header"><span class="maker-number">1</span><div><h4 id="maker-live-heading">Соревнование в Meet Manager</h4><p>Укажите точное название, которое видит Live Info.</p></div></div>
        <label class="maker-field" for="maker-live-name">Название соревнования</label>
        <input id="maker-live-name" v-model="expectedName" class="maker-text-input" :disabled="controlsBusy || demo" autocomplete="off" />
        <p class="maker-hint">Сервер проверяет соответствие соревнования по названию, датам и идентификатору источника, если он доступен. При смене турнира обновление остановится.</p>
        <p v-if="status?.live_expected_name && status.live_expected_name !== expectedName" class="maker-hint">Текущий токен настроен на: {{ status.live_expected_name }}. Создайте новый токен, чтобы применить изменение.</p>
      </section>
      <section class="maker-step" aria-labelledby="maker-token-heading">
        <div class="maker-step-header"><span class="maker-number">2</span><div><h4 id="maker-token-heading">Подключение</h4><p>Создайте токен для отправки данных из Live Info.</p></div></div>
        <p v-if="status?.live_connected && status.live_last_seen_at" class="maker-muted">Последний сигнал агента: {{ publishTimeText(status.live_last_seen_at) }}. <span v-if="status.live_bound">Привязка подтверждена.</span></p>
        <p v-else-if="status?.live_connected === true" class="maker-muted">Токен настроен. Это не подтверждает, что агент сейчас запущен.</p>
        <p v-else-if="status?.live_connected === false" class="maker-muted">Токен не настроен.</p>
        <p v-else-if="!demo" class="maker-muted">Состояние подключения пока неизвестно.</p>
        <p class="maker-hint">При создании нового токена предыдущий перестанет действовать.</p>
        <div class="maker-token-actions">
          <button type="button" class="primary-button maker-publish" :disabled="controlsBusy || demo || !expectedName.trim()" @click="createLiveToken">{{ liveBusy ? 'Выполняем…' : status?.live_connected ? 'Создать новый токен' : 'Создать токен' }}</button>
          <button v-if="status?.live_connected || liveToken || (!status && !demo)" type="button" class="maker-watch-button" :disabled="controlsBusy || demo" @click="revokeLiveToken">Отключить Live Info</button>
        </div>
        <div v-if="liveToken" class="maker-token">
          <label class="maker-field" for="maker-live-token">Токен — показывается только сейчас</label>
          <div class="maker-token-row">
            <input id="maker-live-token" class="maker-text-input" :value="liveToken" readonly autocomplete="off" spellcheck="false" />
            <button type="button" class="maker-copy" @click="copyToken">{{ tokenCopied ? 'Скопировано' : 'Копировать' }}</button>
          </div>
          <p class="maker-hint">Скопируйте токен в запущенный агент. После закрытия этой формы его нельзя будет посмотреть снова.</p>
        </div>
        <p v-if="liveError" class="maker-error" role="alert">{{ liveError }}</p>
        <p v-if="demo" class="maker-hint">В демонстрационном режиме подключение недоступно.</p>
      </section>
      <section class="maker-step maker-last" aria-labelledby="maker-sync-heading">
        <div class="maker-step-header"><span class="maker-number">3</span><div><h4 id="maker-sync-heading">Подключить агент</h4><p>Запустите SwimTab Sync на компьютере с Meet Manager и выберите найденное соревнование.</p></div></div>
        <div class="maker-agent-links" v-if="!demo">
          <a href="https://github.com/lordcod/file-share-traefik/releases/download/swimtab-sync-v0.2.0/SwimTab-Sync.exe" target="_blank" rel="noopener noreferrer">Скачать SwimTab Sync.exe <IconArrowUpRight :size="14" /></a>
          <a href="http://127.0.0.1:18765/" target="_blank" rel="noopener noreferrer">Открыть запущенный агент <IconArrowUpRight :size="14" /></a>
        </div>
        <div class="maker-address"><span>URL СИНХРОНИЗАЦИИ</span><code>{{ syncUrl }}</code></div>
        <div class="maker-address maker-config"><span>ID ПУБЛИКАЦИИ</span><code>{{ publication.id }}</code></div>
        <div class="maker-address maker-config"><span>АДРЕС СТРАНИЦЫ</span><code>/{{ publication.id }}/athletes.html</code></div>
        <p class="maker-muted">Страница обновляется после успешной передачи данных агентом. Сохранение подключения и запуск при входе в Windows настраиваются в самом агенте.</p>
        <button v-if="!demo" type="button" class="maker-watch-button" :disabled="controlsBusy" @click="loadStatus()">Обновить состояние</button>
      </section>
    </template>
  </div>
</template>

<style scoped>
.athlete-maker{padding:21px 25px 26px;min-width:0}
.maker-intro{padding-bottom:18px}
.maker-intro h3{margin:0 0 7px;font-size:17px;font-weight:650;letter-spacing:-.02em;color:var(--ink)}
.maker-intro>p,.maker-step-header p{margin:0;color:#597488;font-size:12px;line-height:1.55}
.maker-current{margin-top:11px;color:#2c7059;font-size:12px;line-height:1.5;display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.maker-current a,.maker-success a{color:var(--accent);font-weight:650;display:inline-flex;align-items:center;gap:3px;text-decoration:none}
.maker-current a:hover,.maker-success a:hover{text-decoration:underline}
.maker-source{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;margin-bottom:16px}
.maker-source button{display:flex;align-items:center;gap:8px;min-width:0;text-align:left;padding:9px 10px;border:1px solid var(--rule);border-radius:6px;color:#597488;background:#fff;cursor:pointer;font:inherit}
.maker-source button[aria-pressed="true"]{color:var(--accent);border-color:#91bed9;background:var(--accent-soft)}
.maker-source button:disabled{cursor:default}
.maker-source button svg{flex:none}
.maker-source button span{display:grid;gap:3px;min-width:0}
.maker-source strong{font-size:12px;font-weight:650}
.maker-source small{font-size:10px;line-height:1.35}
.maker-step{border-top:1px solid var(--rule);padding:19px 0 21px}
.maker-last{padding-bottom:0}
.maker-step-header{display:flex;align-items:flex-start;gap:10px;margin-bottom:15px}
.maker-step-header h4{font-size:13px;font-weight:650;color:var(--ink);margin:2px 0 4px;line-height:1.35}
.maker-step-header p{font-size:11.5px}
.maker-number{width:24px;height:24px;flex:none;display:grid;place-items:center;background:var(--accent-soft);border:1px solid #d5e5ee;color:var(--accent);border-radius:5px;font-weight:700;font-size:12px}
.maker-upload{display:flex;flex-direction:column;justify-content:center;align-items:center;min-height:96px;gap:6px;border:1px dashed #91bed9;border-radius:7px;background:#f8fbfd;position:relative;color:var(--accent);cursor:pointer;padding:13px 10px;text-align:center}
.maker-upload:hover,.maker-upload:focus-within{border-color:var(--accent);background:#eff7fc}
.maker-upload:focus-within{outline:2px solid #2279b5;outline-offset:3px}
.maker-upload span{font-size:12px;font-weight:650;overflow-wrap:anywhere;max-width:100%}
.maker-upload input{opacity:0;position:absolute;inset:0;width:100%;height:100%;cursor:pointer}
.maker-hint{font-size:11px;color:#637c8f;display:block;margin-top:8px}
.maker-muted{font-size:12px;color:#597488;line-height:1.55;margin:9px 0 0}
.maker-error{font-size:12px;color:#a33f37;background:#fff2ef;border:1px solid #f2d8d1;padding:10px;border-radius:5px;line-height:1.5;margin:10px 0 0}
.maker-empty{background:#f8fafc;border:1px solid #e1e9ed;border-radius:6px;padding:12px;color:#62798d;font-size:12px;line-height:1.5;margin:0}
.maker-meet{font-size:12px;line-height:1.5;font-weight:650;margin:0 0 13px;color:var(--ink);overflow-wrap:anywhere}
.maker-meet small{display:block;color:#637c8f;font-size:11px;font-weight:400;margin-top:4px}
.maker-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border:1px solid #dee8ef;border-radius:6px;overflow:hidden}
.maker-stats>div{display:grid;place-items:center;align-content:center;gap:5px;text-align:center;padding:11px 2px;border-right:1px solid #dee8ef}
.maker-stats>div:last-child{border:0}
.maker-stats strong{font-size:21px;font-weight:700;color:var(--accent);font-variant-numeric:tabular-nums}
.maker-stats span{font-size:10px;color:#607b90;line-height:1.4}
.maker-results{font-size:11px;line-height:1.5;color:#597488;margin:11px 0 0}
.maker-warnings{padding:0;margin:13px 0 0;list-style:none;display:grid;gap:8px}
.maker-warnings li{font-size:11px;color:#956d30;display:flex;align-items:center;gap:6px;line-height:1.45}
.maker-warnings svg{flex:none}
.maker-address span{font-weight:700;letter-spacing:.05em;color:#6b889c;font-size:10px;display:block;margin-bottom:9px}
.maker-address code{display:block;padding:11px;background:#f5f8fa;border:1px solid #e1e9ee;color:#4e6d80;border-radius:6px;font:11px/1.5 var(--mono);overflow-wrap:anywhere}
.maker-config{margin-top:12px}
.maker-field{display:block;color:var(--ink);font-size:12px;font-weight:650;margin-bottom:7px}
.maker-text-input{box-sizing:border-box;width:100%;min-width:0;border:1px solid #d5e5ee;border-radius:6px;padding:10px;background:#fff;color:var(--ink);font:inherit;font-size:12px}
.maker-text-input:focus{outline:2px solid #2279b5;outline-offset:1px}
.maker-token{margin-top:15px}
.maker-token-row{display:flex;align-items:stretch;gap:6px}
.maker-token-row input{font-family:var(--mono)}
.maker-copy{border:1px solid #d5e5ee;border-radius:6px;padding:0 10px;color:var(--accent);background:#f8fbfd;font:inherit;font-size:12px;cursor:pointer}
.maker-publish{margin-top:12px;width:100%;min-height:44px}
.maker-watch-button{display:block;margin-top:8px;padding:4px 0;border:0;background:none;color:var(--accent);font:inherit;font-size:12px;text-align:left;cursor:pointer;text-decoration:underline}
.maker-watch-button:disabled{opacity:.55;cursor:default}
.maker-agent-links{display:grid;gap:8px;margin:0 0 14px}
.maker-agent-links a{display:inline-flex;align-items:center;gap:5px;color:var(--accent);font-size:12px;font-weight:650;text-decoration:none}
.maker-agent-links a:hover{text-decoration:underline}
.maker-success{display:flex;align-items:flex-start;gap:8px;margin-top:13px;padding:12px;background:#f0faf4;border:1px solid #cce4d6;color:#296850;border-radius:6px;font-size:12px}
.maker-success>div{display:grid;gap:7px}
@media(max-width:500px){.athlete-maker{padding:18px 17px 22px}}
</style>
