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
type LiveConnect = { ticket: string; publication_id: string; expected_name: string; live_connected: boolean }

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
const connectTicket = ref('')
const connectError = ref('')
let connectTimer: ReturnType<typeof setTimeout> | undefined
const statusError = ref('')
const now = ref(Date.now())
const copiedDetail = ref('')
const syncUrl = 'https://panel.swimtab.ru/api/athletes/live/sync'
const controlsBusy = computed(() => busy.value || liveBusy.value || loadingStatus.value)
let generation = 0
let statusTimer: ReturnType<typeof setInterval> | undefined
let statusPolling = false
let statusRequest = 0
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
// Published GitHub Release asset: a stable, public HTTPS download without login.
const agentDownload = 'https://github.com/lordcod/file-share-traefik/releases/download/swimtab-sync-v0.2.3/SwimTab-Sync.exe'
const agentUrl = 'http://127.0.0.1:18765/'
const agentProtocolUrl = computed(() => connectTicket.value ? 'swimtab-sync://connect?ticket=' + encodeURIComponent(connectTicket.value) : '')
const agentFallbackUrl = computed(() => connectTicket.value ? agentUrl + '#connect=' + encodeURIComponent(connectTicket.value) : '')
const contactTime = computed(() => publishTimeText(status.value?.live_last_seen_at ?? null))
const liveState = computed(() => {
  const s = status.value
  if (!s || statusError.value) return 'Связь с агентом не проверена'
  if (!s.live_connected) return 'Live Info не подключён'
  if (!s.live_bound || !contactTime.value) return 'Ключ создан · ждём первую передачу'
  const age = now.value - Date.parse(s.live_last_seen_at!)
  return age >= 0 && age <= 120000 ? 'Недавно получен сигнал агента' : 'Давно не было сигнала агента'
})

function reset(): void {
  generation++
  clearConnectTicket()
  connectError.value = ''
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
  statusError.value = ''
  copiedDetail.value = ''
  if (fileInput.value) fileInput.value.value = ''
}

async function loadStatus(restoreName = false): Promise<void> {
  if (props.demo) return
  const sequence = generation
  const request = ++statusRequest
  loadingStatus.value = true
  try {
    const result = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(props.publication.id))
    if (sequence === generation && request === statusRequest) {
      status.value = result
      statusError.value = ''
      now.value = Date.now()
      existing.value = result.published
      if (restoreName) {
        expectedName.value = result.live_expected_name ?? props.publication.title
        source.value = result.live_connected || result.source === 'live-info' ? 'live-info' : 'lenex'
      }
      if (result.live_connected === false) liveToken.value = ''
    }
  } catch (error) {
    if (sequence === generation && request === statusRequest) {
      statusError.value = errorText(error)
    }
  } finally {
    if (sequence === generation && request === statusRequest) loadingStatus.value = false
  }
}

async function refreshLiveStatus(): Promise<void> {
  now.value = Date.now()
  if (props.demo || controlsBusy.value || statusPolling || document.hidden) return
  const sequence = generation
  const request = ++statusRequest
  statusPolling = true
  try {
    const result = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(props.publication.id))
    if (sequence !== generation || request !== statusRequest || controlsBusy.value) return
    status.value = result
    statusError.value = ''
    existing.value = result.published
    if (!result.live_connected) liveToken.value = ''
    if (watchingFile.value && (result.live_connected || result.source === 'live-info')) stopWatching('Автообновление остановлено: источник публикации изменился.')
  } catch {
    if (sequence === generation && request === statusRequest && !controlsBusy.value) statusError.value = 'Не удалось обновить состояние. Последние данные могут быть устаревшими.'
  } finally { statusPolling = false }
}

watch(() => props.publication.id, () => { reset(); void loadStatus(true) }, { flush: 'sync' })
onMounted(() => {
  void loadStatus(true)
  statusTimer = setInterval(() => { void refreshLiveStatus() }, 15000)
})
onUnmounted(() => { generation++; clearConnectTicket(); stopWatching(); if (statusTimer !== undefined) clearInterval(statusTimer) })

function clearConnectTicket(): void {
  if (connectTimer !== undefined) clearTimeout(connectTimer)
  connectTimer = undefined
  connectTicket.value = ''
}

async function openAgent(): Promise<void> {
  if (props.demo || controlsBusy.value || source.value !== 'live-info') return
  const sequence = generation
  const publicationId = props.publication.id
  liveBusy.value = true
  connectError.value = ''
  clearConnectTicket()
  try {
    const name = expectedName.value.trim()
    const result = await api<LiveConnect>('/athletes/live/connect', 'POST', {
      publication_id: publicationId,
      ...(name ? { expected_name: name } : {}),
    })
    if (sequence !== generation || props.publication.id !== publicationId || source.value !== 'live-info') return
    if (result.publication_id !== publicationId || !/^[A-Za-z0-9_-]{43}$/.test(result.ticket)) {
      throw new Error('Invalid connect response')
    }
    connectTicket.value = result.ticket
    connectTimer = setTimeout(clearConnectTicket, 180000)
    // Only the short-lived single-use ticket goes to the registered app.
    // No HTTP request to localhost is made from the panel.
    const link = document.createElement('a')
    link.href = agentProtocolUrl.value
    link.rel = 'noreferrer'
    document.body.append(link)
    try { link.click() } finally { link.remove() }
  } catch {
    if (sequence === generation) {
      connectError.value = 'Не удалось подготовить подключение. Повторите попытку или подключитесь вручную.'
    }
  } finally {
    if (sequence === generation) liveBusy.value = false
  }
}

function chooseSource(next: Source): void {
  if (controlsBusy.value || source.value === next) return
  if (watchingFile.value && !window.confirm('Переключение остановит автообновление файла. Продолжить?')) return
  clearConnectTicket()
  connectError.value = ''
  stopWatching()
  source.value = next
}

async function createLiveToken(): Promise<void> {
  if (props.demo || controlsBusy.value || !expectedName.value.trim() || !status.value || statusError.value) return
  const sequence = generation
  const publicationId = props.publication.id
  liveBusy.value = true
  liveError.value = ''
  try {
    const currentStatus = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(publicationId))
    if (sequence !== generation || props.publication.id !== publicationId) return
    status.value = currentStatus
    existing.value = currentStatus.published
    if (currentStatus.live_connected && !window.confirm('Заменить ключ? Старый ключ перестанет работать, агент нужно подключить заново.')) return
    clearConnectTicket()
    liveToken.value = ''
    tokenCopied.value = false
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
      statusError.value = 'Не удалось подтвердить состояние подключения. Обновите состояние.'
    }
  } finally {
    if (sequence === generation) liveBusy.value = false
  }
}

async function revokeLiveToken(): Promise<void> {
  if (props.demo || controlsBusy.value || !status.value?.live_connected || statusError.value) return
  if (!window.confirm('Отключить Live Info? Новые данные перестанут поступать, опубликованная страница останется доступной.')) return
  clearConnectTicket()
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
      statusError.value = 'Не удалось подтвердить отключение. Обновите состояние.'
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

async function copyDetail(label: string, value: string): Promise<void> {
  const sequence = generation
  try {
    await navigator.clipboard.writeText(value)
    if (sequence === generation) copiedDetail.value = label
  } catch {
    if (sequence === generation) copiedDetail.value = 'Не удалось скопировать. Выделите текст вручную.'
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
  try {
    const currentStatus = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(publicationId))
    if (sequence !== generation || props.publication.id !== publicationId) return
    status.value = currentStatus
    statusError.value = ''
    if (currentStatus.live_connected && !window.confirm('Публикация из файла отключит Live Info и его ключ. Перейти на файл?')) return
    saved.value = false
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
  if (!fileHandle.value || !saved.value || !publishedSignature || controlsBusy.value) return
  if (statusError.value || status.value?.live_connected || status.value?.source === 'live-info') {
    watchMessage.value = 'Сначала проверьте состояние публикации и выберите обновление из файла.'
    return
  }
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
    const currentStatus = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(publicationId))
    if (!current()) return
    if (currentStatus.live_connected || currentStatus.source === 'live-info') throw new Error('Включён Live Info. Выберите способ публикации вручную.')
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
      <h3>«Мой старт»</h3>
      <p>Личная страница спортсмена с заплывами и результатами.</p>
    </div>

    <section class="maker-status" aria-label="Состояние публикации">
      <div class="maker-status-top">
        <strong><IconCircleCheck v-if="existing" :size="17" aria-hidden="true" />{{ existing ? 'Страница опубликована' : loadingStatus ? 'Проверяем состояние…' : demo ? 'Демонстрация' : status ? 'Страница ещё не опубликована' : 'Состояние неизвестно' }}</strong>
        <a v-if="existing" :href="pageUrl" target="_blank" rel="noopener noreferrer">Открыть <IconArrowUpRight :size="14" /></a>
      </div>
      <p v-if="status?.source" class="maker-status-line">Текущий источник: <b>{{ status.source === 'lenex' ? 'Файл (LENEX)' : 'Live Info' }}</b></p>
      <p v-if="publishTimeText(status?.updated_at)" class="maker-status-line">Последнее обновление: {{ publishTimeText(status?.updated_at) }}</p>
      <div v-if="status?.live_connected || status?.source === 'live-info' || source === 'live-info'" class="maker-contact">
        <strong>{{ liveState }}</strong>
        <p v-if="contactTime">Последний сигнал: {{ contactTime }}. Это время связи с сервером, а не гарантия, что агент ещё запущен.</p>
        <p v-else-if="status?.live_connected">После запуска агента здесь появится время первой передачи.</p>
        <p v-else-if="status?.source === 'live-info'">Последние опубликованные данные остаются доступны.</p>
      </div>
      <p v-if="watchingFile" class="maker-status-line">Автообновление файла включено в этой вкладке.</p>
      <p v-if="statusError" class="maker-error" role="alert">{{ statusError }}</p>
      <button v-if="!demo" type="button" class="maker-watch-button maker-refresh" :disabled="controlsBusy" @click="loadStatus()">Обновить состояние</button>
    </section>

    <div class="maker-method-heading"><h4>Как обновлять страницу?</h4><p>Выбор способа сам по себе ничего не публикует.</p></div>
    <div class="maker-source" role="group" aria-label="Способ публикации">
      <button type="button" :aria-pressed="source === 'lenex'" :disabled="controlsBusy" @click="chooseSource('lenex')">
        <IconFileUpload :size="19" :stroke="1.7" aria-hidden="true" />
        <strong>Из файла</strong><small>LENEX из Meet Manager</small>
      </button>
      <button type="button" :aria-pressed="source === 'live-info'" :disabled="controlsBusy" @click="chooseSource('live-info')">
        <IconBroadcast :size="19" :stroke="1.7" aria-hidden="true" />
        <strong>Непрерывно</strong><small>Live Info из Meet Manager</small>
      </button>
    </div>
    <p v-if="demo" class="maker-muted">В демонстрации нельзя отправлять данные или создавать ключи.</p>

    <template v-if="source === 'lenex'">
      <section class="maker-step" aria-labelledby="maker-file-heading">
        <h4 id="maker-file-heading">{{ existing ? 'Загрузить новое состояние' : 'Выберите файл соревнования' }}</h4>
        <p class="maker-muted maker-compact">Экспортируйте LENEX из Meet Manager. Перед публикацией покажем, что найдено в файле.</p>
        <label class="maker-upload" for="athletes-lenex-file">
          <IconFileUpload :size="21" :stroke="1.7" aria-hidden="true" />
          <span>{{ chosenFile ? 'Выбрать другой файл' : 'Выбрать файл LENEX' }}</span>
          <input id="athletes-lenex-file" ref="fileInput" type="file" accept=".lef,.lxf,.xml" :disabled="controlsBusy || demo" :aria-describedby="fileError ? 'maker-file-error' : 'maker-file-helper'" @change="selectFile" />
        </label>
        <p v-if="chosenFile" class="maker-filename">{{ chosenFile.name }}</p>
        <small id="maker-file-helper" class="maker-hint">.lef, .lxf, .xml · до 15 МБ</small>
        <p v-if="busy && !summary" class="maker-muted" role="status">Читаем и проверяем файл…</p>
        <p v-if="fileError" id="maker-file-error" class="maker-error" role="alert">{{ fileError }}</p>
      </section>

      <section v-if="summary" class="maker-step maker-review" aria-labelledby="maker-check-heading">
        <h4 id="maker-check-heading">{{ saved ? 'Данные опубликованы' : 'Проверьте данные перед публикацией' }}</h4>
        <p class="maker-meet">{{ summary.name }}<small>{{ summary.dates }} · {{ summary.city }}</small></p>
        <p v-if="publicationName && publicationName.trim() !== summary.name.trim()" class="maker-error">Выбранная публикация: {{ publicationName }}. Сверьте название соревнования перед публикацией.</p>
        <div class="maker-stats"><div><strong>{{ summary.athletes }}</strong><span>спортсменов</span></div><div><strong>{{ summary.races }}</strong><span>стартов</span></div><div><strong>{{ summary.events }}</strong><span>дистанций</span></div></div>
        <p class="maker-results">{{ summary.result_records }} записей результатов · {{ summary.heat_times }} стартов с точным временем заплыва<span v-if="summary.relay_starts"> · {{ summary.relay_starts }} эстафет</span></p>
        <ul v-if="summary.warnings.length" class="maker-warnings"><li v-for="warning in summary.warnings" :key="warning"><IconInfoCircle :size="15" aria-hidden="true" /> {{ warning }}</li></ul>
        <template v-if="!saved">
          <p v-if="status?.live_connected" class="maker-warning">Публикация из файла отключит Live Info. Следующие обновления — из файла.</p>
          <button type="button" class="primary-button maker-publish" :disabled="!validPreview || controlsBusy || demo" @click="publish">{{ busy ? 'Публикуем…' : status?.live_connected ? 'Перейти на файл и обновить' : existing ? 'Обновить страницу' : 'Опубликовать страницу' }}</button>
        </template>
        <p v-else class="maker-success" role="status"><IconCircleCheck :size="17" aria-hidden="true" /> Данные успешно опубликованы.</p>
      </section>
      <p v-if="apiError" class="maker-error" role="alert">{{ apiError }}</p>

      <details v-if="filePicker && !demo" class="maker-details" :open="Boolean(fileHandle)">
        <summary>Автообновление файла (по желанию)</summary>
        <p class="maker-muted">Повторно экспортируйте LENEX в тот же файл. Браузер будет следить за ним только пока открыта карточка соревнования. Закрытие карточки или переход на Live Info остановит обновление.</p>
        <button v-if="!fileHandle || !saved" type="button" class="maker-watch-button" :disabled="controlsBusy" @click="selectWatchedFile">Выбрать файл для автообновления</button>
        <button v-if="fileHandle && saved" type="button" class="maker-watch-button" :disabled="controlsBusy" @click="toggleWatching">{{ watchingFile ? 'Остановить автообновление' : 'Включить автообновление' }}</button>
        <p v-if="watchMessage" class="maker-muted" role="status">{{ watchMessage }}</p>
      </details>
    </template>

    <template v-else>
      <section class="maker-step" aria-labelledby="maker-agent-heading">
        <h4 id="maker-agent-heading">Подключить SwimTab Sync</h4>
        <p class="maker-muted maker-compact">На компьютере с Meet Manager запустите Live Info. Откройте SwimTab Sync: выбранное соревнование будет передано автоматически. Проверьте его и подтвердите подключение в программе.</p>
        <button type="button" class="primary-button maker-publish maker-primary-link" :disabled="controlsBusy || demo" @click="openAgent">{{ liveBusy ? 'Подготавливаем…' : 'Открыть SwimTab Sync' }} <IconArrowUpRight :size="15" /></button>
        <p class="maker-hint">Действующее подключение будет заменено только после подтверждения в программе.</p>
        <div v-if="connectTicket" class="maker-connect-result" role="status">
          <strong>Запрос на открытие отправлен</strong>
          <p>Подтвердите открытие программы в браузере, затем подключение в SwimTab Sync. Это ещё не означает, что синхронизация запущена.</p>
          <div class="maker-agent-links maker-secondary-link">
            <a :href="agentProtocolUrl" rel="noreferrer">Повторить открытие программы <IconArrowUpRight :size="14" /></a>
            <a :href="agentFallbackUrl" target="_blank" rel="noopener noreferrer">Открыть уже запущенный SwimTab Sync в браузере <IconArrowUpRight :size="14" /></a>
          </div>
          <p>Ссылка одноразовая, действует 3 минуты. Если она уже использована или устарела, нажмите «Открыть SwimTab Sync» заново.</p>
        </div>
        <p v-if="connectError" class="maker-error" role="alert">{{ connectError }}</p>
        <div v-if="!demo" class="maker-agent-links maker-secondary-link">
          <a :href="agentDownload" target="_blank" rel="noopener noreferrer">Скачать SwimTab Sync 0.2.3 для Windows <IconArrowUpRight :size="14" /></a>
          <a v-if="!connectTicket && status?.live_connected" :href="agentUrl" target="_blank" rel="noopener noreferrer">Управление уже запущенной программой <IconArrowUpRight :size="14" /></a>
        </div>
        <p v-if="status?.source === 'lenex'" class="maker-hint">Файл останется текущим источником до первой успешной передачи из Live Info.</p>
        <p v-if="status?.live_bound" class="maker-hint">Остановить или возобновить синхронизацию можно в программе. Время последней связи показано выше.</p>
      </section>

      <details class="maker-details" :open="Boolean(liveToken) || undefined">
        <summary>Настройки подключения</summary>
        <label class="maker-field" for="maker-live-name">Название соревнования в Meet Manager</label>
        <input id="maker-live-name" v-model="expectedName" class="maker-text-input" :disabled="controlsBusy || demo" autocomplete="off" />
        <p v-if="status?.live_expected_name && status.live_expected_name !== expectedName" class="maker-hint">Текущий ключ настроен на «{{ status.live_expected_name }}». Новое название применяется при следующем подключении.</p>
        <p class="maker-muted">Если автоматическое подключение недоступно, создайте ключ вручную и вставьте его в SwimTab Sync. При замене старый ключ перестанет работать.</p>
        <button type="button" class="maker-watch-button" :disabled="controlsBusy || demo || !expectedName.trim() || !status || Boolean(statusError)" @click="createLiveToken">{{ status?.live_connected ? 'Заменить ключ' : 'Создать ключ' }}</button>
        <template v-if="liveToken">
          <label class="maker-field" for="maker-live-token">Ключ — показывается только сейчас</label>
          <input id="maker-live-token" class="maker-text-input maker-secret" :value="liveToken" readonly autocomplete="off" spellcheck="false" />
          <button type="button" class="maker-watch-button" @click="copyToken">{{ tokenCopied ? 'Ключ скопирован' : 'Скопировать ключ' }}</button>
          <p class="maker-hint">Вставьте ключ в SwimTab Sync и запустите синхронизацию. После закрытия карточки его нельзя будет посмотреть снова.</p>
        </template>
        <button v-if="status?.live_connected" type="button" class="maker-watch-button maker-danger" :disabled="controlsBusy || demo || Boolean(statusError)" @click="revokeLiveToken">Отключить Live Info</button>
        <p v-if="status?.live_connected" class="maker-hint">Отключение отзывает ключ, но сохраняет опубликованную страницу.</p>
        <a v-if="!demo" class="maker-watch-button" :href="agentUrl" target="_blank" rel="noopener noreferrer">Открыть локальную панель вручную</a>
      </details>
      <p v-if="liveError" class="maker-error" role="alert">{{ liveError }}</p>

      <details class="maker-details">
        <summary>Технические данные</summary>
        <div class="maker-address"><span>URL синхронизации</span><code>{{ syncUrl }}</code><button type="button" class="maker-watch-button" @click="copyDetail('URL', syncUrl)">Скопировать URL</button></div>
        <div class="maker-address maker-config"><span>ID публикации</span><code>{{ publication.id }}</code><button type="button" class="maker-watch-button" @click="copyDetail('ID', publication.id)">Скопировать ID</button></div>
        <div class="maker-address maker-config"><span>Адрес страницы</span><code>{{ pageUrl }}</code><button type="button" class="maker-watch-button" @click="copyDetail('Адрес', pageUrl)">Скопировать адрес</button></div>
        <p v-if="copiedDetail" class="maker-hint" role="status">{{ copiedDetail.startsWith('Не удалось') ? copiedDetail : copiedDetail + ' скопирован' }}</p>
      </details>
    </template>
  </div>
</template>

<style scoped>
.athlete-maker{padding:21px 23px 26px;min-width:0;color:var(--ink)}
.maker-intro h3{margin:0 0 5px;font-size:17px;font-weight:650;letter-spacing:-.02em}
.maker-intro p,.maker-method-heading p,.maker-step-header p{margin:0;color:#597488;font-size:12px;line-height:1.55}
.maker-status{margin:15px 0 18px;padding:12px;border:1px solid #dce5eb;border-radius:7px;background:#f8fafc;min-width:0}
.maker-status-top{display:flex;align-items:flex-start;justify-content:space-between;gap:6px;flex-wrap:wrap;font-size:12px}
.maker-status-top strong{display:flex;gap:5px;align-items:center;font-weight:650}
.maker-status-top svg{flex:none}
.maker-status-top strong svg,.maker-success svg{color:var(--success)}
.maker-status-top a,.maker-agent-links a{color:var(--accent);font-weight:600;display:inline-flex;align-items:center;gap:4px;text-decoration:none}
.maker-status-top a:hover,.maker-agent-links a:hover{text-decoration:underline}
.maker-status-line,.maker-contact p{font-size:11.5px;color:#597488;line-height:1.5;margin:6px 0 0;overflow-wrap:anywhere}
.maker-status-line b{font-weight:650;color:var(--ink)}
.maker-contact{border-top:1px solid #e0e8ed;padding-top:9px;margin-top:9px;font-size:12px}
.maker-contact strong{font-weight:650}
.maker-method-heading h4,.maker-step h4{font-size:13px;font-weight:650;line-height:1.4;margin:0 0 5px}
.maker-source{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;margin:10px 0 17px}
.maker-source button{display:grid;grid-template-rows:auto auto 1fr;justify-items:start;gap:4px;min-width:0;text-align:left;padding:10px;border:1px solid var(--rule);border-radius:6px;color:#597488;background:#fff;cursor:pointer;font:inherit}
.maker-source button[aria-pressed="true"]{color:var(--accent);border-color:#91bed9;background:var(--accent-soft)}
.maker-source button:disabled{cursor:default}
.maker-source strong{font-size:12px;font-weight:650}
.maker-source small{font-size:10.5px;line-height:1.4}
.maker-step{border-top:1px solid var(--rule);padding:15px 0}
.maker-step-header{display:flex;align-items:flex-start;gap:9px}
.maker-step-header>div{min-width:0}
.maker-step-header h4{margin:1px 0 4px}
.maker-number{width:24px;height:24px;flex:none;display:grid;place-items:center;background:var(--accent-soft);border:1px solid #d5e5ee;color:var(--accent);border-radius:5px;font-weight:700;font-size:12px}
.maker-upload{display:flex;justify-content:center;align-items:center;min-height:44px;gap:7px;border:1px dashed #91bed9;border-radius:6px;background:#f8fbfd;position:relative;color:var(--accent);cursor:pointer;padding:10px;text-align:center;margin-top:12px}
.maker-upload:hover,.maker-upload:focus-within{border-color:var(--accent);background:#eff7fc}
.maker-upload:focus-within{outline:2px solid #2279b5;outline-offset:3px}
.maker-upload span{font-size:12px;font-weight:650;overflow-wrap:anywhere;min-width:0}
.maker-upload svg{flex:none}
.maker-upload input{opacity:0;position:absolute;inset:0;width:100%;height:100%;cursor:pointer}
.maker-filename{font-size:12px;color:var(--ink);margin:7px 0 0;overflow-wrap:anywhere}
.maker-hint{font-size:11px;color:#637c8f;display:block;margin:7px 0 0;line-height:1.5;overflow-wrap:anywhere}
.maker-muted{font-size:12px;color:#597488;line-height:1.55;margin:9px 0 0}
.maker-compact{margin:0}
.maker-error,.maker-warning{font-size:12px;color:#a33f37;background:#fff2ef;border:1px solid #f2d8d1;padding:9px;border-radius:5px;line-height:1.5;margin:9px 0 0;overflow-wrap:anywhere}
.maker-warning{color:#8b642a;background:#fcf8f0;border-color:#ede1c7}
.maker-meet{font-size:12px;line-height:1.5;font-weight:650;margin:10px 0 13px;color:var(--ink);overflow-wrap:anywhere}
.maker-meet small{display:block;color:#637c8f;font-size:11px;font-weight:400;margin-top:4px}
.maker-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border:1px solid #dee8ef;border-radius:6px;overflow:hidden}
.maker-stats>div{display:grid;place-items:center;align-content:center;gap:5px;text-align:center;padding:11px 2px;border-right:1px solid #dee8ef}
.maker-stats>div:last-child{border:0}
.maker-stats strong{font-size:20px;font-weight:700;color:var(--accent);font-variant-numeric:tabular-nums}
.maker-stats span{font-size:10px;color:#607b90;line-height:1.4}
.maker-results{font-size:11px;line-height:1.5;color:#597488;margin:11px 0 0}
.maker-warnings{padding:0;margin:13px 0 0;list-style:none;display:grid;gap:8px}
.maker-warnings li{font-size:11px;color:#956d30;display:flex;align-items:center;gap:6px;line-height:1.45}
.maker-warnings svg{flex:none}
.maker-address{margin-top:12px}
.maker-address span{font-weight:650;color:#637c8f;font-size:11px;display:block;margin-bottom:5px}
.maker-address code{display:block;padding:9px;background:#f5f8fa;border:1px solid #e1e9ee;color:#4e6d80;border-radius:6px;font:11px/1.5 var(--mono);overflow-wrap:anywhere}
.maker-field{display:block;color:var(--ink);font-size:12px;font-weight:650;margin:12px 0 7px}
.maker-text-input{box-sizing:border-box;width:100%;min-width:0;border:1px solid #cbdbe5;border-radius:6px;padding:10px;background:#fff;color:var(--ink);font:inherit;font-size:12px}
.maker-text-input:focus{outline:2px solid #2279b5;outline-offset:1px}
.maker-secret{font-family:var(--mono)}
.maker-publish{margin-top:12px;width:100%;min-height:44px}
.maker-primary-link{display:flex;align-items:center;justify-content:center;gap:6px;text-align:center;text-decoration:none;font-size:12px}
.maker-watch-button{display:block;margin-top:8px;padding:5px 0;border:0;background:none;color:var(--accent);font:inherit;font-size:12px;text-align:left;cursor:pointer;text-decoration:underline}
.maker-watch-button:disabled{opacity:.55;cursor:default}
.maker-refresh{margin-top:6px;font-size:11px}
.maker-agent-links{display:grid;gap:8px;margin:11px 0 0 33px}
.maker-agent-links a{font-size:12px;line-height:1.4;overflow-wrap:anywhere}
.maker-agent-links svg{flex:none}
.maker-secondary-link{margin-left:0}
.maker-success{display:flex;align-items:center;gap:7px;margin:12px 0 0;font-size:12px;color:var(--success)}
.maker-details{border-top:1px solid var(--rule);padding:13px 0}
.maker-details:last-child{padding-bottom:0}
.maker-details summary{font-weight:600;color:var(--accent);font-size:12px;cursor:pointer;line-height:1.5}
.maker-danger{color:var(--danger)}
.maker-connect-result{margin-top:12px;padding:10px;border:1px solid var(--rule);border-radius:6px;background:#f8fafc;font-size:12px;line-height:1.5}
.maker-connect-result strong{font-weight:650}
.maker-connect-result p{margin:6px 0 0;color:#597488}
@media(max-width:500px){.athlete-maker{padding:17px}}
</style>
