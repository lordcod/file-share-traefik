<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { IconArrowRight, IconCheck, IconChevronDown, IconPlus, IconRefresh, IconSearch, IconShieldLock, IconX, IconMinus, IconEye, IconEyeOff, IconCopy } from '@tabler/icons-vue'
import { DialogClose, DialogContent, DialogDescription, DialogOverlay, DialogPortal, DialogRoot, DialogTitle } from 'reka-ui'
import { api, errorText, readList, type Operation, type Permissions, type Rule, type User } from '../api'
import type { Competition } from '../catalog'

const props = defineProps<{ competitions: Competition[]; focusPublication: Competition | null; currentUserId?: string | number }>()
const actions: { key: Operation; short: string; full: string }[] = [
  { key: 'create', short: 'Создать', full: 'Добавлять новые файлы' },
  { key: 'replace', short: 'Заменить', full: 'Заменять существующие файлы' },
  { key: 'mkdir', short: 'Папка', full: 'Создавать папки' },
  { key: 'delete', short: 'Удалить', full: 'Удалять файлы и папки' },
  { key: 'rename', short: 'Перенести', full: 'Переименовывать и перемещать' },
]
const roles = [{ value: 'ftp', title: 'FTP-публикатор' }, { value: 'viewer', title: 'Наблюдатель' }, { value: 'operator', title: 'Оператор' }, { value: 'admin', title: 'Администратор' }]
const emptyPermissions = (): Permissions => ({ create: false, replace: false, mkdir: false, delete: false, rename: false })
const users = ref<User[]>([])
const rules = ref<Rule[]>([])
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const lookup = ref('')
const selectedId = ref('')
const dialog = ref<'rule' | 'user' | 'reset' | 'delete' | 'delete-user'>('rule')
const open = ref(false)
const formError = ref('')
const userId = ref('')
const editRule = ref<Rule | null>(null)
const editUser = ref<User | null>(null)
const username = ref('')
const displayName = ref('')
const password = ref('')
const passwordVisible = ref(false)
const copiedPassword = ref(false)
const role = ref('ftp')
const active = ref(true)
const year = ref('*')
const series = ref('*')
const code = ref('*')
const prefix = ref('/')
const pattern = ref('')
const advanced = ref(false)
const effect = ref<'allow' | 'deny'>('allow')
const permissions = ref<Permissions>(emptyPermissions())
function canUseFtp(user: User) { return !user.is_root && user.role === 'ftp' && user.active !== false }
const ruleUsers = computed(() => users.value.filter(canUseFtp))
const allFtpUsers = computed(() => users.value.filter(u => !u.is_root && u.role === 'ftp'))
const years = computed(() => [...new Set([...props.competitions.map(p => String(p.year)), ...(year.value === '*' ? [] : [year.value])])].sort().reverse())
const seriesOptions = computed(() => [...new Set([...props.competitions.filter(p => year.value === '*' || String(p.year) === year.value).map(p => p.series), ...(series.value === '*' ? [] : [series.value])])].sort())
const codeOptions = computed(() => [...new Set([...props.competitions.filter(p => (year.value === '*' || String(p.year) === year.value) && p.series === series.value).map(p => p.code), ...(code.value === '*' ? [] : [code.value])])].sort())
function changeYear(value: string) {
  year.value = value
  if (series.value !== '*' && !props.competitions.some(p => (value === '*' || String(p.year) === value) && p.series === series.value)) series.value = '*'
  code.value = '*'
}
function changeSeries(value: string) { series.value = value; code.value = '*' }
watch(open, (value) => { if (!value) { password.value = ''; passwordVisible.value = false; copiedPassword.value = false } })
watch(password, () => { copiedPassword.value = false })

function esc(value: string) { return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') }
function scopeFromSelection() {
  const y = year.value === '*' ? '[0-9]{4}' : esc(year.value)
  const s = series.value === '*' ? '[^/]+' : esc(series.value)
  const c = code.value === '*' || series.value === '*' ? '[^/]+' : esc(code.value)
  const parts: string[] = []
  for (const value of [year.value, series.value, code.value]) { if (value === '*') break; parts.push(value) }
  return { scope_prefix: '/' + parts.join('/'), pattern: '^/' + y + '/' + s + '/' + c + '/.*$' }
}
function decodeScope(rule: Rule): [string, string, string] | null {
  const normalized = rule.pattern.replaceAll('[^/]+', '\u0001').replaceAll('[0-9]{4}', '\u0001')
  const match = /^\^\/([^/]+)\/([^/]+)\/([^/]+)\/\.\*\$$/.exec(normalized)
  if (!match) return null
  const parts = match.slice(1).map(s => s === '\u0001' ? '*' : s.replace(/\\(.)/g, '$1'))
  if (parts.some(s => s !== '*' && (s.includes('*') || s.includes('\\')))) return null
  const literals: string[] = []
  for (const part of parts) { if (part === '*') break; literals.push(part) }
  // Only switch to the picker if it can round-trip the rule without changing its scope.
  if ('/' + literals.join('/') !== rule.scope_prefix || (parts[1] === '*' && parts[2] !== '*')) return null
  return parts as [string, string, string]
}
function scopeLabel(rule: Rule) {
  if (rule.pattern === '^/.*$' && rule.scope_prefix === '/') return 'Все пути'
  const normalized = rule.pattern.replaceAll('[^/]+', '\u0001').replaceAll('[0-9]{4}', '\u0001')
  const parts = /^\^\/([^/]+)\/([^/]+)\/([^/]+)\/\.\*\$$/.exec(normalized)
  if (!parts) return rule.scope_prefix + ' · особый шаблон'
  const [y, s, c] = parts.slice(1).map(x => x === '\u0001' ? '*' : x.replace(/\\(.)/g, '$1'))
  return [y === '*' ? 'Все годы' : y, s === '*' ? 'Все серии' : s, c === '*' ? '' : c].filter(Boolean).join(' / ')
}
const rows = computed(() => users.value.flatMap(user => {
  const matching = user.is_root ? [] : rules.value.filter(rule => String(rule.user_id) === String(user.id))
  return (matching.length ? matching : [null]).map(rule => ({
    id: rule ? 'rule-' + rule.id : 'user-' + user.id, user, rule,
    name: user.display_name || user.username, scope: user.is_root ? 'Все публикации' : rule ? scopeLabel(rule) : canUseFtp(user) ? 'Нет правил' : 'FTP недоступен',
  }))
}))
const matchingRows = computed(() => {
  const q = lookup.value.trim().toLocaleLowerCase('ru')
  return rows.value.filter(r => (r.name + ' ' + r.user.username + ' ' + r.scope).toLocaleLowerCase('ru').includes(q))
})
async function load(): Promise<void> {
  if (loading.value && users.value.length) return
  loading.value = true; error.value = ''
  try {
    const [u, r] = await Promise.all([api('/users'), api('/rules')])
    users.value = readList<User>(u, 'users')
    rules.value = readList<Rule>(r, 'rules')
    if (props.focusPublication && !selectedId.value) {
      const path = '/' + props.focusPublication.id + '/index.html'
      const match = rules.value.find(r => { try { return new RegExp(r.pattern).test(path) } catch { return false } })
      if (match) selectedId.value = 'rule-' + match.id
    }
  } catch (e) { error.value = errorText(e) + (users.value.length ? ' Показаны ранее загруженные данные.' : '') }
  finally { loading.value = false }
}
onMounted(load)
function beginRule(user?: User, rule?: Rule, operation?: Operation) {
  if (busy.value || loading.value || error.value || (user && (user.is_root || user.role !== 'ftp'))) return
  if (!rule && !ruleUsers.value.length) { beginUser(); return }
  dialog.value = 'rule'; editRule.value = rule || null
  userId.value = user ? String(user.id) : String(ruleUsers.value.find(u => u.role !== 'admin')?.id ?? ruleUsers.value[0]?.id ?? '')
  const decoded = rule ? decodeScope(rule) : null
  const focus = props.focusPublication
  const initial = decoded || (!rule && focus ? [String(focus.year), focus.series, focus.code] : ['*', '*', '*'])
  year.value = initial[0]!; series.value = initial[1]!; code.value = initial[2]!
  advanced.value = !!rule && !decoded
  prefix.value = rule?.scope_prefix || '/'
  pattern.value = rule?.pattern || ''
  effect.value = rule?.effect || 'allow'
  permissions.value = rule ? { ...rule.permissions } : emptyPermissions()
  if (!rule && operation) permissions.value[operation] = true
  formError.value = ''; open.value = true
}
function beginUser(user?: User) {
  if (busy.value || loading.value || error.value || user?.is_root) return
  dialog.value = 'user'; editUser.value = user || null
  username.value = user?.username || ''; displayName.value = user?.display_name || ''
  role.value = user?.role || 'ftp'; active.value = user?.active !== false; password.value = ''; passwordVisible.value = false
  formError.value = ''; open.value = true
}
function beginReset(user: User) {
  if (busy.value || user.is_root) return
  dialog.value = 'reset'; editUser.value = user; password.value = ''; passwordVisible.value = false; formError.value = ''; open.value = true
}
function beginDelete(rule: Rule) {
  if (busy.value) return
  dialog.value = 'delete'; editRule.value = rule; formError.value = ''; open.value = true
}
function beginDeleteUser(user: User) {
  if (busy.value || user.is_root || user.id === props.currentUserId) return
  dialog.value = 'delete-user'; editUser.value = user; formError.value = ''; open.value = true
}
async function toggle(rule: Rule, key: Operation) {
  if (busy.value || loading.value || error.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try {
    const updated = await api<Rule>('/rules/' + rule.id, 'PATCH', { permissions: { ...rule.permissions, [key]: !rule.permissions[key] } })
    rules.value = rules.value.map(r => r.id === updated.id ? updated : r)
    selectedId.value = 'rule-' + rule.id
    await load()
    notice.value = error.value ? 'Правило сохранено, но список не удалось обновить.' : 'Правило сохранено'
  } catch (e) { error.value = errorText(e) }
  finally { busy.value = false }
}
function validateUser(): void {
  const name = displayName.value.trim()
  const login = username.value.trim()
  if (!name || [...name].length > 80 || /[\x00-\x1f]/.test(name)) throw new Error('Имя: введите от 1 до 80 символов без управляющих символов.')
  if (!editUser.value && !/^[a-zA-Z0-9][a-zA-Z0-9_-]{2,63}$/.test(login)) throw new Error('Логин: от 3 до 64 символов, латиница, цифры, дефис или подчёркивание. Первый символ — буква или цифра.')
  if (!editUser.value && login.toLowerCase() === 'anonymous') throw new Error('Логин anonymous зарезервирован.')
  if (!roles.some(r => r.value === role.value)) throw new Error('Выберите роль пользователя.')
  if (!editUser.value) validatePassword()
}
function validatePassword(): void {
  const length = [...password.value].length
  if (length < 16 || length > 256) throw new Error('Пароль должен содержать от 16 до 256 символов.')
  if (!password.value.trim() || /[\x00-\x1f\x7f]/.test(password.value)) throw new Error('Пароль не может состоять только из пробелов или содержать управляющие символы.')
}
function generatePassword(): void {
  const bytes = crypto.getRandomValues(new Uint8Array(24))
  password.value = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  passwordVisible.value = true
}
async function copyPassword(): Promise<void> {
  try { await navigator.clipboard.writeText(password.value); copiedPassword.value = true }
  catch { passwordVisible.value = true; formError.value = 'Не удалось скопировать пароль. Выделите его вручную.' }
}
function setDialogOpen(value: boolean) { if (!busy.value) open.value = value }
function roleTitle(user: User) {
  return roles.find(r => r.value === user.role)?.title || user.role
}
function permissionState(user: User, rule: Rule | null, operation: Operation) {
  if (user.is_root) return 'on'
  if (!canUseFtp(user)) return 'off'
  if (!rule?.permissions[operation]) return 'off'
  return rule.effect === 'deny' ? 'deny' : 'on'
}
function permissionLabel(user: User, rule: Rule | null, operation: Operation) {
  if (user.is_root) return 'фиксированное разрешение'
  if (!canUseFtp(user)) return 'FTP недоступен'
  const state = permissionState(user, rule, operation)
  return state === 'deny' ? 'явный запрет' : state === 'on' ? 'разрешено правилом' : rule ? 'не задано правилом' : 'добавить правило'
}
async function save() {
  if (busy.value) return
  busy.value = true; formError.value = ''; notice.value = ''
  let createdFtp = false
  try {
    if (dialog.value === 'rule') {
      const chosenUser = (editRule.value ? allFtpUsers.value : ruleUsers.value).find(u => String(u.id) === userId.value)
      if (!chosenUser) throw new Error('Выберите пользователя')
      const scope = advanced.value ? { scope_prefix: prefix.value.trim(), pattern: pattern.value.trim() } : scopeFromSelection()
      if (!scope.pattern || !scope.scope_prefix) throw new Error('Укажите область и выражение')
      if (!scope.scope_prefix.startsWith('/') || scope.scope_prefix.length > 2048) throw new Error('Префикс должен начинаться с / и содержать не более 2048 символов.')
      if (scope.pattern.length > 512) throw new Error('Шаблон не должен превышать 512 символов.')
      const body = { ...scope, permissions: permissions.value, effect: effect.value }
      if (editRule.value) {
        const updated = await api<Rule>('/rules/' + editRule.value.id, 'PATCH', body)
        rules.value = rules.value.map(r => r.id === updated.id ? updated : r)
        selectedId.value = 'rule-' + updated.id
      } else {
        if (!Object.values(permissions.value).some(Boolean)) throw new Error('Отметьте хотя бы одну операцию.')
        const created = await api<Rule>('/rules', 'POST', { user_id: chosenUser.id, ...body })
        rules.value = [...rules.value, created]
        selectedId.value = 'rule-' + created.id
      }
    } else if (dialog.value === 'user') {
      validateUser()
      const body = { display_name: displayName.value.trim(), role: role.value, active: active.value }
      if (editUser.value) {
        const updated = await api<User>('/users/' + editUser.value.id, 'PATCH', body)
        users.value = users.value.map(u => u.id === updated.id ? updated : u)
      } else {
        const created = await api<User>('/users', 'POST', { ...body, username: username.value.trim(), password: password.value })
        users.value = [...users.value, created]
        selectedId.value = 'user-' + created.id
        createdFtp = created.role === 'ftp'
      }
    } else if (dialog.value === 'reset' && editUser.value) {
      validatePassword()
      await api('/users/' + editUser.value.id + '/reset-password', 'POST', { password: password.value })
    } else if (dialog.value === 'delete' && editRule.value) {
      await api('/rules/' + editRule.value.id, 'DELETE')
      rules.value = rules.value.filter(r => r.id !== editRule.value?.id)
    } else if (dialog.value === 'delete-user' && editUser.value) {
      await api('/users/' + editUser.value.id, 'DELETE')
      users.value = users.value.filter(u => u.id !== editUser.value?.id)
      rules.value = rules.value.filter(r => String(r.user_id) !== String(editUser.value?.id))
    }
    open.value = false; password.value = ''
    await load()
    notice.value = error.value ? 'Изменения сохранены, но список не удалось обновить.' : createdFtp ? 'Изменения сохранены. Нажмите на ячейку нового пользователя или «Добавить доступ», чтобы назначить права.' : 'Изменения сохранены'
  } catch (e) { formError.value = errorText(e) }
  finally { busy.value = false }
}
</script>

<template>
  <div class="access-workspace">
    <div v-if="error" class="demo-disclosure" role="alert"><IconShieldLock :size="17" /><span>{{ error }}</span><button type="button" class="quiet-tool" @click="load">Повторить</button></div>
    <section class="matrix-panel" aria-labelledby="matrix-title">
      <div class="matrix-head">
        <div><h2 id="matrix-title">Матрица операций <span>{{ rows.length }}</span></h2><p>Каждая строка — пользователь и область доступа. Нажмите на ячейку, чтобы изменить правило.</p></div>
        <div class="matrix-actions">
          <button type="button" class="quiet-tool" :disabled="loading || busy" @click="load"><IconRefresh :size="16" :stroke="1.7" /> Обновить</button>
          <button type="button" class="secondary-button" :disabled="busy || loading || !!error" @click="beginUser()"><IconPlus :size="16" /> Пользователь</button>
          <button type="button" class="primary-button" :disabled="busy || loading || !!error" @click="beginRule()"><IconPlus :size="17" :stroke="1.8" /> Добавить доступ</button>
        </div>
      </div>
      <DialogRoot :open="open" @update:open="setDialogOpen">
        <DialogPortal>
          <DialogOverlay class="dialog-overlay" />
          <DialogContent class="dialog-panel add-rule-dialog">
            <div class="dialog-title-row"><DialogTitle class="dialog-title">{{ dialog === 'rule' ? (editRule ? 'Изменить доступ' : 'Новый доступ') : dialog === 'user' ? (editUser ? 'Учётная запись' : 'Новый пользователь') : dialog === 'reset' ? 'Сменить пароль' : dialog === 'delete-user' ? 'Удалить пользователя' : 'Удалить правило' }}</DialogTitle><DialogClose as-child><button class="icon-button" type="button" aria-label="Закрыть" :disabled="busy"><IconX :size="19" /></button></DialogClose></div>
            <DialogDescription class="dialog-description">{{ dialog === 'rule' ? 'Выберите пользователя, область и разрешения.' : dialog === 'delete' ? 'Удаление изменит действующие права FTP.' : dialog === 'delete-user' ? 'Учётная запись и её правила доступа будут удалены. Отменить это действие нельзя.' : dialog === 'user' && !editUser && !ruleUsers.length ? 'Сначала создайте FTP-публикатора, затем назначьте ему права.' : 'Настройки учётной записи.' }}</DialogDescription>
            <form class="add-rule-form" novalidate @submit.prevent="save">
              <template v-if="dialog === 'rule'">
                <label class="field"><span>Пользователь</span><span class="select-wrap"><select v-model="userId" aria-label="Пользователь" required :disabled="!!editRule"><option value="" disabled>Выберите пользователя</option><option v-for="user in (editRule ? allFtpUsers : ruleUsers)" :key="user.id" :value="String(user.id)">{{ user.display_name || user.username }} ({{ user.username }})</option></select><IconChevronDown :size="16" /></span></label>
                <div v-if="!advanced" class="add-form-row">
                  <label class="field"><span>Год</span><span class="select-wrap"><select :value="year" aria-label="Год" @change="changeYear(($event.target as HTMLSelectElement).value)"><option value="*">Любой год</option><option v-for="y in years" :key="y" :value="y">{{ y }}</option></select><IconChevronDown :size="16" /></span></label>
                  <label class="field"><span>Серия</span><span class="select-wrap"><select :value="series" aria-label="Серия" @change="changeSeries(($event.target as HTMLSelectElement).value)"><option value="*">Все серии</option><option v-for="s in seriesOptions" :key="s" :value="s">{{ s }}</option></select><IconChevronDown :size="16" /></span></label>
                  <label class="field"><span>Соревнование</span><span class="select-wrap"><select v-model="code" aria-label="Соревнование" :disabled="series === '*'"><option value="*">Вся серия</option><option v-for="c in codeOptions" :key="c" :value="c">{{ c }}</option></select><IconChevronDown :size="16" /></span></label>
                </div>
                <template v-else>
                  <label class="field"><span>Префикс пути</span><input v-model="prefix" required placeholder="/2026/GNP" /></label>
                  <label class="field"><span>Выражение для полного пути</span><input v-model="pattern" required placeholder="^/2026/GNP/[^/]+/.*$" /></label>
                </template>
                <button v-if="!editRule || !advanced" type="button" class="quiet-link" @click="advanced = !advanced; if (advanced) { prefix = scopeFromSelection().scope_prefix; pattern = scopeFromSelection().pattern }">{{ advanced ? 'Выбрать область' : 'Указать выражение вручную' }}</button>
                <label class="field"><span>Действие правила</span><span class="select-wrap"><select v-model="effect" aria-label="Действие правила"><option value="allow">Разрешить отмеченные операции</option><option value="deny">Запретить отмеченные операции</option></select><IconChevronDown :size="16" /></span></label>
                <div class="form-permissions"><label v-for="act in actions" :key="act.key"><input v-model="permissions[act.key]" type="checkbox" /> {{ act.full }}</label></div>
                <button v-if="editRule" type="button" class="quiet-link" @click="beginDelete(editRule)">Удалить правило</button>
              </template>
              <template v-else-if="dialog === 'user'">
                <label class="field"><span>Имя пользователя</span><input v-model="displayName" required maxlength="80" placeholder="Например, Секретарь серии" /></label>
                <label class="field"><span>Логин</span><input v-model="username" aria-label="Логин" :aria-describedby="editUser ? undefined : 'username-hint'" required :disabled="!!editUser" maxlength="64" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="publisher-series" /><small v-if="!editUser" id="username-hint" class="field-hint">3–64 символа: латиница, цифры, дефис или подчёркивание.</small></label>
                <div v-if="!editUser" class="field"><label for="new-account-password">Пароль (от 16 символов)</label><div class="password-field"><input id="new-account-password" v-model="password" :type="passwordVisible ? 'text' : 'password'" required autocomplete="new-password" minlength="16" maxlength="256" /><button type="button" class="icon-button" :aria-label="passwordVisible ? 'Скрыть пароль' : 'Показать пароль'" @click="passwordVisible = !passwordVisible"><IconEyeOff v-if="passwordVisible" :size="17" /><IconEye v-else :size="17" /></button><button type="button" class="icon-button" aria-label="Скопировать пароль" :disabled="!password" @click="copyPassword"><IconCopy :size="17" /></button></div><div class="password-actions"><button type="button" class="quiet-link" @click="generatePassword">Сгенерировать пароль</button><small v-if="copiedPassword" role="status">Скопирован</small></div><small class="field-hint">Сохраните пароль перед созданием учётной записи.</small></div>
                <label class="field"><span>Роль</span><span class="select-wrap"><select v-model="role" aria-label="Роль"><option v-for="r in roles" :key="r.value" :value="r.value">{{ r.title }}</option></select><IconChevronDown :size="16" /></span><small class="field-hint">{{ role === 'ftp' ? 'Только FTP. Права назначаются в матрице.' : 'Веб-панель. Доступ FTP для этой роли не предоставляется.' }}</small></label>
                <label v-if="editUser" class="form-checkbox"><input v-model="active" type="checkbox" /> Учётная запись активна</label>
                <button v-if="editUser" type="button" class="quiet-link" @click="beginReset(editUser)">Сменить пароль</button>
                <button v-if="editUser && editUser.id !== currentUserId" type="button" class="quiet-link danger-link" @click="beginDeleteUser(editUser)">Удалить пользователя</button>
              </template>
              <div v-else-if="dialog === 'reset'" class="field"><label for="reset-account-password">Новый пароль для {{ editUser?.username }} (от 16 символов)</label><div class="password-field"><input id="reset-account-password" v-model="password" :type="passwordVisible ? 'text' : 'password'" required autocomplete="new-password" minlength="16" maxlength="256" /><button type="button" class="icon-button" :aria-label="passwordVisible ? 'Скрыть пароль' : 'Показать пароль'" @click="passwordVisible = !passwordVisible"><IconEyeOff v-if="passwordVisible" :size="17" /><IconEye v-else :size="17" /></button><button type="button" class="icon-button" aria-label="Скопировать пароль" :disabled="!password" @click="copyPassword"><IconCopy :size="17" /></button></div><div class="password-actions"><button type="button" class="quiet-link" @click="generatePassword">Сгенерировать пароль</button><small v-if="copiedPassword" role="status">Скопирован</small></div></div>
              <p v-else-if="dialog === 'delete-user'" class="lead">{{ editUser?.display_name || editUser?.username }} ({{ editUser?.username }})</p>
              <p v-else class="lead">{{ editRule ? scopeLabel(editRule) : '' }}</p>
              <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>
              <button type="submit" class="primary-button form-submit" :class="{ 'danger-button': dialog === 'delete' || dialog === 'delete-user' }" :disabled="busy">{{ busy ? 'Сохранение…' : dialog === 'delete' ? 'Удалить правило' : dialog === 'delete-user' ? 'Удалить пользователя' : 'Сохранить' }} <IconArrowRight :size="16" /></button>
            </form>
          </DialogContent>
        </DialogPortal>
      </DialogRoot>
      <div class="matrix-filter-row"><label class="matrix-search"><IconSearch :size="17" :stroke="1.8" /><span class="sr-only">Поиск по пользователям и областям</span><input v-model="lookup" type="search" placeholder="Найти пользователя или область…" /></label><div class="matrix-legend"><span><IconCheck :size="14" /> Разрешено</span><span class="deny-legend"><IconX :size="14" /> Явный запрет</span><span><IconMinus :size="14" /> Не задано</span></div></div>
      <p class="matrix-scroll-tip"><IconArrowRight :size="15" /> Прокрутите таблицу вправо, чтобы увидеть все операции</p>
      <div class="matrix-scroll" tabindex="0" aria-label="Таблица операций с горизонтальной прокруткой">
        <table class="permissions-table">
          <colgroup><col class="col-account" /><col class="col-area" /><col v-for="act in actions" :key="act.key" class="col-permission" /></colgroup>
          <thead><tr><th scope="col">Пользователь</th><th scope="col">Область</th><th v-for="act in actions" :key="act.key" scope="col" :title="act.full">{{ act.short }}</th></tr></thead>
          <tbody>
            <tr v-for="row in matchingRows" :key="row.id" :class="{ 'matrix-selected': selectedId === row.id }">
              <th scope="row"><button type="button" class="matrix-person" :disabled="row.user.is_root || busy || loading || !!error" :title="row.user.is_root ? 'Основная учётная запись FTP' : 'Редактировать учётную запись'" @click="beginUser(row.user)"><strong>{{ row.name }}</strong><small>{{ row.user.username }}{{ row.user.is_root ? ' · основной FTP' : ' · ' + roleTitle(row.user) + (row.user.active === false ? ' · отключён' : '') }}</small></button></th>
              <td><button type="button" class="scope-button" :disabled="row.user.is_root || row.user.role !== 'ftp' || (!row.rule && !canUseFtp(row.user)) || busy || loading || !!error" @click="beginRule(row.user, row.rule || undefined)">{{ row.scope }}{{ row.rule?.effect === 'deny' ? ' · запрет' : '' }}{{ row.rule && !canUseFtp(row.user) ? ' · не действует' : '' }}</button></td>
              <td v-for="act in actions" :key="act.key" class="permission-cell"><button
                type="button" class="permission-toggle" :class="'permission-' + permissionState(row.user, row.rule, act.key)"
                :aria-label="`${row.name}: ${act.full} — ${permissionLabel(row.user, row.rule, act.key)}`"
                :aria-pressed="permissionState(row.user, row.rule, act.key) !== 'off'" :disabled="!canUseFtp(row.user) || busy || loading || !!error" :title="permissionLabel(row.user, row.rule, act.key)"
                @click="row.rule ? toggle(row.rule, act.key) : beginRule(row.user, undefined, act.key)"><IconCheck v-if="permissionState(row.user, row.rule, act.key) === 'on'" :size="17" :stroke="2.3" /><IconX v-else-if="permissionState(row.user, row.rule, act.key) === 'deny'" :size="16" :stroke="2.3" /><IconMinus v-else :size="15" :stroke="1.6" /></button></td>
            </tr>
            <tr v-if="!matchingRows.length"><td :colspan="actions.length + 2" class="matrix-no-results">{{ loading ? 'Загрузка доступов…' : error ? 'Не удалось загрузить доступы.' : 'Никого не найдено.' }}</td></tr>
          </tbody>
        </table>
      </div>
      <div class="matrix-bottom"><span role="status">{{ notice || (!loading && !ruleUsers.length ? 'Создайте FTP-публикатора через «Добавить доступ», чтобы назначить права.' : 'Отдельные правила могут пересекаться. Явный запрет имеет приоритет.') }}</span><span>5 операций · 1 строка на область</span></div>
    </section>
  </div>
</template>
