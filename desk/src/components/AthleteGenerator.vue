<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { IconArrowUpRight, IconCircleCheck, IconFileUpload, IconInfoCircle } from '@tabler/icons-vue'
import { api, errorText } from '../api'
import type { Competition } from '../catalog'

const props = defineProps<{ publication: Competition; demo: boolean }>()
type Summary = {
  name: string
  city: string
  dates: string
  athletes: number
  races: number
  events: number
  results: number
  heat_times: number
  warnings: string[]
}
type Preview = { summary: Summary; publication_name: string; source_sha256: string }
type Published = { published: boolean; url: string; summary: Summary }
type Status = { published: boolean; url: string }

const fileInput = ref<HTMLInputElement | null>(null)
const chosenFile = ref<File | null>(null)
const fileEncoded = ref('')
const sourceHash = ref('')
const summary = ref<Summary | null>(null)
const busy = ref(false)
const fileError = ref('')
const apiError = ref('')
const saved = ref(false)
const existing = ref(false)
const loadingStatus = ref(false)
let generation = 0

const validPreview = computed(() => Boolean(summary.value && sourceHash.value && fileEncoded.value))
const pageUrl = computed(() => 'https://swimtab.ru/' + props.publication.id.split('/').map(encodeURIComponent).join('/') + '/athletes.html')

function reset(): void {
  generation++
  chosenFile.value = null
  fileEncoded.value = ''
  sourceHash.value = ''
  summary.value = null
  fileError.value = ''
  apiError.value = ''
  saved.value = false
  existing.value = false
  busy.value = false
  if (fileInput.value) fileInput.value.value = ''
}

async function loadStatus(): Promise<void> {
  if (props.demo) return
  const sequence = generation
  loadingStatus.value = true
  try {
    const status = await api<Status>('/athletes/status?publication_id=' + encodeURIComponent(props.publication.id))
    if (sequence === generation) existing.value = status.published
  } catch (error) {
    if (sequence === generation) apiError.value = errorText(error)
  } finally {
    if (sequence === generation) loadingStatus.value = false
  }
}

watch(() => props.publication.id, () => { reset(); void loadStatus() })
onMounted(() => { void loadStatus() })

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
  const sequence = ++generation
  chosenFile.value = file
  fileEncoded.value = ''
  sourceHash.value = ''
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
    fileEncoded.value = encoded
    sourceHash.value = result.source_sha256
    summary.value = result.summary
  } catch (error) {
    if (generation === sequence) fileError.value = errorText(error)
  } finally {
    if (generation === sequence) busy.value = false
  }
}

async function publish(): Promise<void> {
  if (busy.value || !validPreview.value || !chosenFile.value || props.demo) return
  const sequence = generation
  const publicationId = props.publication.id
  busy.value = true
  apiError.value = ''
  saved.value = false
  try {
    const response = await api<Published>('/athletes/publish', 'POST', {
      publication_id: publicationId, filename: chosenFile.value.name,
      content_base64: fileEncoded.value, source_sha256: sourceHash.value,
    })
    if (sequence !== generation || props.publication.id !== publicationId) return
    existing.value = response.published
    saved.value = true
  } catch (error) {
    if (sequence === generation) apiError.value = errorText(error)
  } finally {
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
    </div>

    <section class="maker-step" aria-labelledby="maker-file-heading">
      <div class="maker-step-header"><span class="maker-number">1</span><div><h4 id="maker-file-heading">Файл соревнования</h4><p>Экспорт LENEX из Splash Meet Manager.</p></div></div>
      <label class="maker-upload" for="athletes-lenex-file">
        <IconFileUpload :size="22" :stroke="1.7" aria-hidden="true" />
        <span>{{ chosenFile?.name || 'Выбрать файл LENEX' }}</span>
        <input id="athletes-lenex-file" ref="fileInput" type="file" accept=".lef,.lxf,.xml" :disabled="busy" :aria-describedby="fileError ? 'maker-file-error' : 'maker-file-helper'" @change="selectFile" />
      </label>
      <small id="maker-file-helper" class="maker-hint">.lef, .lxf, .xml · до 15 МБ</small>
      <p v-if="busy && !summary" class="maker-muted" role="status">Читаем и проверяем файл…</p>
      <p v-if="fileError" id="maker-file-error" class="maker-error" role="alert">{{ fileError }}</p>
    </section>

    <section class="maker-step" aria-labelledby="maker-check-heading">
      <div class="maker-step-header"><span class="maker-number">2</span><div><h4 id="maker-check-heading">Проверка</h4><p>Данные из выбранного файла.</p></div></div>
      <p v-if="!summary" class="maker-empty">Выберите LENEX, чтобы проверить состав участников и программу.</p>
      <template v-else>
        <p class="maker-meet">{{ summary.name }}<small>{{ summary.dates }} · {{ summary.city }}</small></p>
        <div class="maker-stats"><div><strong>{{ summary.athletes }}</strong><span>спортсменов</span></div><div><strong>{{ summary.races }}</strong><span>стартов</span></div><div><strong>{{ summary.events }}</strong><span>дистанций</span></div></div>
        <p class="maker-results">{{ summary.results }} результатов и статусов · {{ summary.heat_times }} стартов с точным временем заплыва</p>
        <ul v-if="summary.warnings.length" class="maker-warnings"><li v-for="warning in summary.warnings" :key="warning"><IconInfoCircle :size="15" aria-hidden="true" /> {{ warning }}</li></ul>
      </template>
    </section>

    <section class="maker-step maker-last" aria-labelledby="maker-publish-heading">
      <div class="maker-step-header"><span class="maker-number">3</span><div><h4 id="maker-publish-heading">Публикация</h4><p>Страница появится рядом с index.html.</p></div></div>
      <div class="maker-address"><span>АДРЕС СТРАНИЦЫ</span><code>/{{ publication.id }}/athletes.html</code></div>
      <button type="button" class="primary-button maker-publish" :disabled="!validPreview || busy" @click="publish">{{ busy && summary ? 'Публикуем…' : existing ? 'Обновить страницу' : 'Опубликовать страницу' }}</button>
      <p v-if="apiError" class="maker-error" role="alert">{{ apiError }}</p>
      <div v-if="saved" class="maker-success" role="status"><IconCircleCheck :size="17" aria-hidden="true" /> <div><strong>Страница опубликована</strong><a :href="pageUrl" target="_blank" rel="noopener noreferrer">Открыть «Мой старт» <IconArrowUpRight :size="14" /></a></div></div>
    </section>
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
.maker-publish{margin-top:12px;width:100%;min-height:44px}
.maker-success{display:flex;align-items:flex-start;gap:8px;margin-top:13px;padding:12px;background:#f0faf4;border:1px solid #cce4d6;color:#296850;border-radius:6px;font-size:12px}
.maker-success>div{display:grid;gap:7px}
@media(max-width:500px){.athlete-maker{padding:18px 17px 22px}}
</style>
