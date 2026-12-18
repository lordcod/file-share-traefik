export type Operation = 'create' | 'replace' | 'mkdir' | 'delete' | 'rename'
export type Permissions = Record<Operation, boolean>
export interface User {
  id: string | number
  username: string
  display_name?: string
  role: string
  enabled?: boolean
  active?: boolean
  is_root?: boolean
}
export interface Rule {
  id: string | number
  user_id: string | number
  scope_prefix: string
  pattern: string
  permissions: Permissions
  effect: 'allow' | 'deny'
}
export interface Session { user: User; csrf_token?: string }
export interface FileEntry { name: string; path: string; type?: string; is_dir?: boolean; size?: number | null; modified_at?: string }
export interface AuditEntry {
  id: string | number
  timestamp?: string
  created_at?: string
  username?: string
  actor?: string
  operation?: string
  action?: string
  path?: string
  target_path?: string
  status?: string
  allowed?: boolean
  reason?: string
  detail?: string
  details?: unknown
  source?: string
}
export const demoMode = new URLSearchParams(window.location.search).get('demo') === '1'
export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) { super(message); this.status = status }
}
const serverMessages: Record<string, string> = {
  'Invalid credentials': 'Неверный логин или пароль. Для входа в панель нужна роль с веб-доступом.',
  'Authentication required': 'Сессия истекла. Войдите снова.',
  'Invalid CSRF token': 'Сессия изменилась в другой вкладке. Обновите страницу и повторите действие.',
  'Origin forbidden': 'Сервер отклонил адрес панели. Проверьте конфигурацию адреса.',
  'Administrator required': 'Для этого действия нужны права администратора.',
  'Too many login attempts': 'Слишком много попыток входа. Повторите через несколько минут.',
  'Authentication service busy': 'Сервис авторизации занят. Повторите через несколько секунд.',
  'Username already exists': 'Пользователь с таким логином уже существует.',
  'Username reserved for the primary administrator': 'Этот логин зарезервирован. Выберите другой.',
  'Primary administrator is managed through FTP_USER and FTP_PASSWORD': 'Основная учётная запись управляется конфигурацией FTP.',
  'Primary administrator password is managed through FTP_PASSWORD': 'Пароль основного администратора меняется в конфигурации FTP.',
  'Primary administrator has unrestricted FTP access': 'Основной администратор имеет полный доступ FTP.',
  'Unsupported access pattern': 'Неверный шаблон пути. Используйте выбор года, серии и соревнования.',
  'Scope does not match pattern': 'Префикс пути не соответствует шаблону.',
  'Scope must stop before a wildcard': 'В префиксе допускаются только постоянные части пути до первого шаблона.',
  'Invalid year pattern': 'Укажите год из четырёх цифр или любой год.',
  'Unsupported literal segment': 'В шаблоне есть недопустимые символы.',
  'Invalid literal segment': 'Недопустимый сегмент пути.',
  'Invalid path': 'Недопустимый путь.',
  'Directory not found': 'Папка не найдена или больше недоступна.',
  'Catalog unavailable': 'Каталог временно недоступен.',
  'User not found': 'Пользователь не найден. Обновите список.',
  'Rule not found': 'Правило не найдено. Обновите список.',
  'At least one active administrator must remain': 'Должен остаться хотя бы один активный администратор.',
  'Remove FTP rules before changing role': 'Удалите правила FTP этого пользователя, прежде чем менять роль.',
  'Only FTP users may have FTP rules': 'Правила FTP можно назначать только FTP-публикаторам.',
  'Cannot delete own account': 'Нельзя удалить собственную учётную запись.',
}
const fieldMessages: Record<string, string> = {
  username: 'Логин: от 3 до 64 символов, латинские буквы, цифры, дефис или подчёркивание; первый символ — буква или цифра.',
  display_name: 'Имя: от 1 до 80 символов, без управляющих символов.',
  password: 'Пароль: проверьте длину и допустимые символы.',
  role: 'Выберите допустимую роль.',
  active: 'Проверьте состояние учётной записи.',
  user_id: 'Выберите существующего пользователя.',
  scope_prefix: 'Проверьте префикс пути.',
  pattern: 'Проверьте шаблон пути.',
  permissions: 'Проверьте разрешения операций.',
  effect: 'Выберите разрешение или запрет.',
}
function validationMessage(data: unknown, path: string): string {
  const obj = data && typeof data === 'object' ? data as Record<string, unknown> : {}
  const errors = Array.isArray(obj.errors) ? obj.errors : Array.isArray(obj.detail) ? obj.detail : []
  const messages = errors.flatMap(item => {
    if (!item || typeof item !== 'object') return []
    const e = item as Record<string, unknown>
    const field = typeof e.field === 'string' ? e.field.split('.')[0] : Array.isArray(e.loc) ? e.loc.find(x => typeof x === 'string' && x in fieldMessages) : undefined
    return typeof field === 'string' && fieldMessages[field] ? [fieldMessages[field]] : []
  })
  if (messages.length) return [...new Set(messages)].join(' ')
  if (typeof obj.detail === 'string' && obj.detail !== 'Invalid request fields') return serverMessages[obj.detail] || obj.detail
  if (path === '/users' || path.startsWith('/users/')) return 'Сервер не принял данные пользователя. Проверьте имя, логин, роль и пароль (от 16 до 256 символов для нового пароля).'
  if (path.startsWith('/rules')) return 'Сервер не принял правило. Проверьте пользователя, область и разрешения.'
  return 'Сервер не принял данные. Проверьте поля формы.'
}
let csrfToken = ''
let unauthorized: (() => void) | undefined
export function onUnauthorized(callback: () => void) { unauthorized = callback }
export function setCsrf(value: string) { csrfToken = value }

export async function api<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (method !== 'GET' && csrfToken) headers['X-CSRF-Token'] = csrfToken
  let response: Response
  try {
    response = await fetch('/api' + path, {
      method, headers, credentials: 'same-origin', cache: 'no-store', signal,
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (error) {
    if (signal?.aborted) throw error
    throw new Error(method === 'GET' ? 'Нет связи с сервером. Повторите загрузку.' : 'Нет связи с сервером. Перед повтором обновите данные: операция могла быть выполнена.')
  }
  const data = response.status === 204 ? undefined : await response.json().catch(() => undefined)
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/auth/')) unauthorized?.()
    const message = typeof data?.detail === 'string' ? data.detail : typeof data?.message === 'string' ? data.message : ''
    const fallback = response.status === 401 ? 'Неверный логин или пароль' : response.status === 403 ? 'Недостаточно прав' : response.status >= 500 ? 'Сервер временно недоступен. Повторите позже.' : `Ошибка сервера (HTTP ${response.status})`
    throw new ApiError(response.status, response.status === 422 ? validationMessage(data, path) : serverMessages[message] || (response.status < 500 && message) || fallback)
  }
  if (response.status !== 204 && data === undefined) throw new Error('Сервер вернул неожиданный ответ')
  return data as T
}
export function readList<T>(data: unknown, key: string): T[] {
  const list = Array.isArray(data) ? data : data && typeof data === 'object' ? (data as Record<string, unknown>)[key] : undefined
  if (!Array.isArray(list)) throw new Error('Неизвестный формат ответа сервера')
  return list as T[]
}
export function errorText(error: unknown): string { return error instanceof Error ? error.message : 'Не удалось выполнить операцию' }
