<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  IconArrowRight, IconCheck, IconChevronDown,
  IconPlus, IconRefresh, IconSearch,
  IconShieldLock, IconX,
} from '@tabler/icons-vue'
import {
  DialogClose, DialogContent, DialogDescription, DialogOverlay, DialogPortal,
  DialogRoot, DialogTitle, DialogTrigger,
} from 'reka-ui'
import type { Competition } from '../catalog'

type Action = 'create' | 'replace' | 'mkdir' | 'delete' | 'rename'
type Permissions = Record<Action, boolean>
interface Rule {
  id: string
  name: string
  login: string
  scope: string
  pattern: string
  permissions: Permissions
  editable: boolean
}

const props = defineProps<{ competitions: Competition[]; focusPublication: Competition | null }>()

const actions: { key: Action; short: string; full: string }[] = [
  { key: 'create', short: 'Создать', full: 'Добавлять новые файлы' },
  { key: 'replace', short: 'Заменить', full: 'Заменять существующие файлы' },
  { key: 'mkdir', short: 'Папка', full: 'Создавать папки' },
  { key: 'delete', short: 'Удалить', full: 'Удалять файлы и папки' },
  { key: 'rename', short: 'Перенести', full: 'Переименовывать и перемещать' },
]

const initialRules: Rule[] = [
  { id: 'admin', name: 'Администратор', login: 'root-admin', scope: 'Все публикации', pattern: '^/.*$', permissions: { create: true, replace: true, mkdir: true, delete: true, rename: true }, editable: false },
  { id: 'gnp', name: 'Публикатор ГНП', login: 'publisher-gnp', scope: '2026 / GNP / Все', pattern: '^/2026/GNP/[^/]+/.*$', permissions: { create: true, replace: true, mkdir: true, delete: false, rename: false }, editable: true },
  { id: 'art', name: 'Секретарь SwimArt', login: 'publisher-art', scope: '2026 / ART / 02', pattern: '^/2026/ART/02/.*$', permissions: { create: true, replace: true, mkdir: false, delete: false, rename: false }, editable: true },
  { id: 'dze', name: 'Публикатор WS', login: 'publisher-dze', scope: '2026 / DZE / Все', pattern: '^/2026/DZE/[^/]+/.*$', permissions: { create: true, replace: true, mkdir: false, delete: false, rename: false }, editable: true },
  { id: 'kat', name: 'Секретарь Катюши', login: 'publisher-kat', scope: '2026 / KAT / 01', pattern: '^/2026/KAT/01/.*$', permissions: { create: true, replace: true, mkdir: false, delete: false, rename: false }, editable: true },
  { id: 'view', name: 'Гостевой доступ', login: 'viewer-test', scope: '2026 / Все серии', pattern: '^/2026/[^/]+/[^/]+/.*$', permissions: { create: false, replace: false, mkdir: false, delete: false, rename: false }, editable: true },
]

function makeRules(): Rule[] { return initialRules.map((r) => ({ ...r, permissions: { ...r.permissions } })) }
const rules = ref<Rule[]>(makeRules())
const selectedId = ref(props.focusPublication
  ? initialRules.find((r) => r.editable && new RegExp(r.pattern).test(`/${props.focusPublication!.id}/index.html`))?.id ?? 'gnp'
  : 'gnp')
const lookup = ref('')
const matchingRules = computed(() => {
  const q = lookup.value.trim().toLocaleLowerCase('ru')
  return rules.value.filter((r) => `${r.name} ${r.login} ${r.scope}`.toLocaleLowerCase('ru').includes(q))
})
const altered = ref(false)
const addOpen = ref(false)
const newName = ref('')
const newLogin = ref('')
const newYear = ref('2026')
const newSeries = ref('GNP')
const newCode = ref('*')
const newError = ref('')
const newRulesCount = ref(0)
const seriesOptions = computed(() => [...new Set(props.competitions.filter((p) => newYear.value === '*' || String(p.year) === newYear.value).map((p) => p.series))].sort())
const codeOptions = computed(() => [...new Set(props.competitions.filter((p) => (newYear.value === '*' || String(p.year) === newYear.value) && p.series === newSeries.value).map((p) => p.code))].sort())

watch(() => props.focusPublication, (value) => {
  if (!value) return
  const match = rules.value.find((r) => new RegExp(r.pattern).test(`/${value.id}/index.html`) && r.editable)
  if (match) selectedId.value = match.id
})
watch(newYear, () => { if (newSeries.value !== '*' && !seriesOptions.value.includes(newSeries.value)) newSeries.value = '*'; newCode.value = '*' })
watch(newSeries, () => { newCode.value = '*' })

function resetRules(): void {
  rules.value = makeRules()
  selectedId.value = 'gnp'
  altered.value = false
  newRulesCount.value = 0
}

function toggle(rule: Rule, key: Action): void {
  if (!rule.editable) return
  rule.permissions[key] = !rule.permissions[key]
  selectedId.value = rule.id
  altered.value = true
}

function escapeExpression(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function addRule(): void {
  newError.value = ''
  const name = newName.value.trim()
  const login = newLogin.value.trim()
  if (!name || !/^[a-z0-9][a-z0-9_-]{2,31}$/.test(login)) {
    newError.value = 'Укажите имя и логин от 3 до 32 символов: латиница, цифры, дефис или подчёркивание.'
    return
  }
  if (rules.value.some((r) => r.login.toLowerCase() === login.toLowerCase())) {
    newError.value = 'Такой демонстрационный логин уже есть.'
    return
  }
  const scope = [newYear.value === '*' ? 'Все годы' : newYear.value, newSeries.value === '*' ? 'Все серии' : newSeries.value, newCode.value === '*' || newSeries.value === '*' ? '' : newCode.value].filter(Boolean).join(' / ')
  const yearRegex = newYear.value === '*' ? '[0-9]{4}' : escapeExpression(newYear.value)
  const seriesRegex = newSeries.value === '*' ? '[^/]+' : escapeExpression(newSeries.value)
  const codeRegex = newCode.value === '*' || newSeries.value === '*' ? '[^/]+' : escapeExpression(newCode.value)
  const rule: Rule = {
    id: `draft-${++newRulesCount.value}`,
    name, login, scope,
    pattern: `^/${yearRegex}/${seriesRegex}/${codeRegex}/.*$`,
    permissions: { create: false, replace: false, mkdir: false, delete: false, rename: false },
    editable: true,
  }
  rules.value.push(rule)
  selectedId.value = rule.id
  altered.value = true
  addOpen.value = false
  newName.value = ''
  newLogin.value = ''
  lookup.value = ''
}

function selectRule(rule: Rule): void {
  selectedId.value = rule.id
}
</script>

<template>
  <div class="access-workspace">
    <div class="demo-disclosure"><IconShieldLock :size="17" :stroke="1.7" /><span>Демонстрационные пользователи и права. Изменения действуют только на этой странице, не на FTP-сервере.</span></div>

    <section class="matrix-panel" aria-labelledby="matrix-title">
      <div class="matrix-head">
        <div><h2 id="matrix-title">Матрица операций <span>{{ rules.length }}</span></h2><p>Каждая строка — пользователь и область доступа. Нажмите на ячейку, чтобы изменить разрешение.</p></div>
        <div class="matrix-actions">
          <button type="button" class="quiet-tool" @click="resetRules"><IconRefresh :size="16" :stroke="1.7" /> Сбросить</button>
          <DialogRoot v-model:open="addOpen">
            <DialogTrigger as-child><button type="button" class="primary-button"><IconPlus :size="17" :stroke="1.8" /> Добавить доступ</button></DialogTrigger>
            <DialogPortal>
              <DialogOverlay class="dialog-overlay" />
              <DialogContent class="dialog-panel add-rule-dialog">
                <div class="dialog-title-row"><DialogTitle class="dialog-title">Новый доступ</DialogTitle><DialogClose as-child><button class="icon-button" type="button" aria-label="Закрыть"><IconX :size="19" /></button></DialogClose></div>
                <DialogDescription class="dialog-description">Добавление демонстрационной строки в матрицу. Реальный аккаунт не создаётся.</DialogDescription>
                <form class="add-rule-form" @submit.prevent="addRule">
                  <label class="field"><span>Имя пользователя</span><input v-model="newName" placeholder="Например, Секретарь серии" required maxlength="80" /></label>
                  <label class="field"><span>FTP-логин (пример)</span><input v-model="newLogin" placeholder="publisher-series" autocomplete="off" required maxlength="32" /></label>
                  <div class="add-form-row">
                    <label class="field"><span>Год</span><span class="select-wrap"><select v-model="newYear" aria-label="Год"><option value="*">Любой год</option><option v-for="year in [...new Set(competitions.map((p) => String(p.year)))].sort().reverse()" :key="year">{{ year }}</option></select><IconChevronDown :size="16" /></span></label>
                    <label class="field"><span>Серия</span><span class="select-wrap"><select v-model="newSeries" aria-label="Серия"><option value="*">Все серии</option><option v-for="series in seriesOptions" :key="series">{{ series }}</option></select><IconChevronDown :size="16" /></span></label>
                    <label class="field"><span>Соревнование</span><span class="select-wrap"><select v-model="newCode" aria-label="Соревнование" :disabled="newSeries === '*'"><option value="*">Вся серия</option><option v-for="code in codeOptions" :key="code">{{ code }}</option></select><IconChevronDown :size="16" /></span></label>
                  </div>
                  <p v-if="newError" class="form-error" role="alert">{{ newError }}</p>
                  <button type="submit" class="primary-button form-submit">Добавить строку <IconArrowRight :size="16" /></button>
                </form>
              </DialogContent>
            </DialogPortal>
          </DialogRoot>
        </div>
      </div>

      <div class="matrix-filter-row"><label class="matrix-search"><IconSearch :size="17" :stroke="1.8" /><span class="sr-only">Поиск по пользователям и областям</span><input v-model="lookup" type="search" placeholder="Найти пользователя или область…" /></label><div class="matrix-legend"><span><IconCheck :size="14" /> Разрешено</span><span><IconX :size="14" /> Запрещено</span></div></div>
      <p class="matrix-scroll-tip"><IconArrowRight :size="15" /> Прокрутите таблицу вправо, чтобы увидеть все операции</p>
      <div class="matrix-scroll" tabindex="0" aria-label="Таблица операций с горизонтальной прокруткой">
        <table class="permissions-table">
          <colgroup><col class="col-account" /><col class="col-area" /><col v-for="act in actions" :key="act.key" class="col-permission" /></colgroup>
          <thead><tr><th scope="col">Пользователь</th><th scope="col">Область</th><th v-for="act in actions" :key="act.key" scope="col" :title="act.full">{{ act.short }}</th></tr></thead>
          <tbody>
            <tr v-for="rule in matchingRules" :key="rule.id" :class="{ 'matrix-selected': selectedId === rule.id }">
              <th scope="row"><button type="button" class="matrix-person" @click="selectRule(rule)"><strong>{{ rule.name }}</strong><small>{{ rule.login }}</small></button></th>
              <td><button type="button" class="scope-button" @click="selectRule(rule)">{{ rule.scope }}</button></td>
              <td v-for="act in actions" :key="act.key" class="permission-cell"><button
                type="button" class="permission-toggle" :class="rule.permissions[act.key] ? 'permission-on' : 'permission-off'"
                :aria-label="`${rule.name}: ${act.full} — ${rule.permissions[act.key] ? 'разрешено' : 'запрещено'}${rule.editable ? ', изменить' : ', фиксированный доступ'}`"
                :aria-pressed="rule.permissions[act.key]" :disabled="!rule.editable" :title="rule.editable ? 'Нажмите, чтобы изменить' : 'Полные права администратора'"
                @click="toggle(rule, act.key)"><IconCheck v-if="rule.permissions[act.key]" :size="17" :stroke="2.3" /><IconX v-else :size="15" :stroke="1.6" /></button></td>
            </tr>
            <tr v-if="!matchingRules.length"><td :colspan="actions.length + 2" class="matrix-no-results">Никого не найдено. Измените запрос.</td></tr>
          </tbody>
        </table>
      </div>
      <div class="matrix-bottom"><span>{{ altered ? 'Есть несохранённые демонстрационные изменения' : 'Все записи — примеры, не реальные FTP-аккаунты' }}</span><span>5 операций · 1 строка на область</span></div>
    </section>

  </div>
</template>
