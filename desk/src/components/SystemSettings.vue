<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'

const endpoint = '/athletes/live/system-key'
const configured = ref<boolean | null>(null)
const token = ref('')
const busy = ref(false)
const error = ref('')
const copied = ref(false)
let alive = true

async function load(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const result = await api<{ configured: boolean }>(endpoint)
    if (typeof result.configured !== 'boolean') throw new Error()
    if (alive) configured.value = result.configured
  } catch {
    if (alive) { configured.value = null; error.value = 'Не удалось проверить состояние общего ключа. Повторите проверку.' }
  } finally { if (alive) busy.value = false }
}

async function change(revoke = false): Promise<void> {
  if (busy.value || configured.value === null || (revoke && !configured.value)) return
  const prompt = revoke
    ? 'Отозвать общий ключ Sync? Все агенты, использующие его, потеряют доступ. Опубликованные страницы останутся.'
    : configured.value
      ? 'Заменить общий ключ Sync? Старый ключ перестанет работать на всех агентах, использующих его.'
      : 'Создать общий ключ Sync для публикаций соревнований?'
  if (!window.confirm(prompt)) return
  busy.value = true
  error.value = ''
  token.value = ''
  copied.value = false
  try {
    if (revoke) {
      await api(endpoint, 'DELETE')
      if (alive) await load()
    } else {
      const result = await api<{ configured: boolean; token: string }>(endpoint, 'POST', {})
      if (result.configured !== true || !/^[A-Za-z0-9_-]{43}$/.test(result.token)) throw new Error()
      if (alive) {
        configured.value = true
        token.value = result.token
      }
    }
  } catch {
    if (alive) {
      configured.value = null
      error.value = 'Не удалось подтвердить изменение ключа. Проверьте состояние перед повторной попыткой.'
    }
  } finally { if (alive) busy.value = false }
}

async function copy(): Promise<void> {
  const current = token.value
  try {
    await navigator.clipboard.writeText(current)
    if (alive && token.value === current) copied.value = true
  } catch {
    if (alive) error.value = 'Не удалось скопировать ключ. Выделите его в поле и скопируйте вручную.'
  }
}
onMounted(load)
onUnmounted(() => { alive = false; token.value = '' })
</script>

<template>
  <section class="system-settings" aria-labelledby="sync-key-heading">
    <h2 id="sync-key-heading">Общий ключ SwimTab Sync</h2>
    <p>Один ключ для подключения агента к публикациям соревнований. Введите его в SwimTab Sync на компьютере с Meet Manager. Не передавайте ключ посторонним.</p>
    <p class="key-state" role="status">{{ configured === null ? (busy ? 'Проверяем состояние…' : 'Состояние неизвестно') : configured ? 'Общий ключ настроен' : 'Общий ключ ещё не создан' }}</p>
    <div class="key-actions">
      <button type="button" class="primary-button" :disabled="busy || configured === null" @click="change(false)">{{ configured ? 'Заменить общий ключ' : 'Создать общий ключ' }}</button>
      <button v-if="configured" type="button" class="secondary-button" :disabled="busy" @click="change(true)">Отозвать общий ключ</button>
      <button v-if="configured === null" type="button" class="secondary-button" :disabled="busy" @click="load">Проверить снова</button>
    </div>
    <div v-if="token" class="key-once">
      <label for="system-sync-key">Общий ключ — показывается только сейчас</label>
      <input id="system-sync-key" :value="token" readonly autocomplete="off" spellcheck="false" />
      <p>Скопируйте ключ перед уходом из системных параметров. Повторно посмотреть его нельзя.</p>
      <button type="button" class="secondary-button" @click="copy">{{ copied ? 'Ключ скопирован' : 'Скопировать общий ключ' }}</button>
    </div>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p class="agent-links"><a href="http://127.0.0.1:18765/" target="_blank" rel="noopener noreferrer">Открыть SwimTab Sync</a><a href="https://github.com/lordcod/file-share-traefik/releases/download/swimtab-sync-v0.2.6/SwimTab-Sync-Setup.exe" target="_blank" rel="noopener noreferrer">Скачать установщик 0.2.6 для Windows</a></p>
  </section>
</template>

<style scoped>
.system-settings{max-width:680px;background:#fff;border:1px solid var(--rule);border-radius:8px;padding:20px;overflow-wrap:anywhere}
.system-settings h2{margin:0;font-size:17px}
.system-settings p{font-size:13px;line-height:1.55;color:#597488}
.system-settings .key-state{font-weight:650;color:var(--ink)}
.key-actions,.agent-links{display:flex;flex-wrap:wrap;gap:10px}
.key-once{margin-top:16px;background:#f7fafc;padding:12px;border:1px solid var(--rule);border-radius:6px}
.key-once label{font-size:13px;font-weight:650}
.key-once input{display:block;width:100%;box-sizing:border-box;margin:8px 0;padding:10px;border:1px solid #cbdbe5;border-radius:6px;font:12px var(--mono)}
.agent-links a{color:var(--accent);font-weight:600}
</style>
