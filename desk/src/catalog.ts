export interface Competition {
  id: string
  year: number
  series: string
  code: string
  title: string
  url: string
  sessionDates: string[]
  sourceUpdatedAtLocal: string | null
  // Derived by the panel API from successful FTP write audit, not the public catalog.
  // A shared legacy FTP login identifies an account, not a physical person.
  last_publisher?: string | null
  last_published_at?: string | null
  // The last successful server-side FTP change, independent of meet dates and
  // file modification timestamps restored by an FTP client.
  last_changed_at?: string | null
  last_changed_by?: string | null
  last_change_id?: number | null
}

export interface Catalog {
  schemaVersion: number
  generatedAt: string
  competitions: Competition[]
}

export const CATALOG_URL = import.meta.env.VITE_CATALOG_URL || 'https://origin.swimtab.ru/catalog.json'

// Examples from the public catalog, used only if the network is unavailable.
// Never imply that cached examples reflect the current publication state.
export const sampleCompetitions: Competition[] = [
  { id: '2027/KIS/01', year: 2027, series: 'KIS', code: '01', title: 'Огни Кисловодска', url: '/2027/KIS/01/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2026/ART/02', year: 2026, series: 'ART', code: '02', title: 'Весенний спринт SwimArt 2026', url: '/2026/ART/02/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2026/DME/03', year: 2026, series: 'DME', code: '03', title: 'Открытое Первенство городского округа Домодедово III этап', url: '/2026/DME/03/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2026/DZE/01', year: 2026, series: 'DZE', code: '01', title: 'Турнир WS 2026', url: '/2026/DZE/01/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2026/GNP/01', year: 2026, series: 'GNP', code: '01', title: 'ГНП спина 17.10', url: '/2026/GNP/01/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2026/GNP/03', year: 2026, series: 'GNP', code: '03', title: 'Новогоднее Первенство ГНП', url: '/2026/GNP/03/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2026/IZH/01', year: 2026, series: 'IZH', code: '01', title: 'НацПлав – Дети', url: '/2026/IZH/01/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
  { id: '2026/KAT/01', year: 2026, series: 'KAT', code: '01', title: 'Первенство ПК Катюша', url: '/2026/KAT/01/index.html', sessionDates: [], sourceUpdatedAtLocal: null },
]

export function isCompetition(value: unknown): value is Competition {
  if (!value || typeof value !== 'object') return false
  const c = value as Partial<Competition>
  return typeof c.id === 'string'
    && /^\d{4}\/[^/]+\/[^/]+$/.test(c.id)
    && typeof c.title === 'string'
    && typeof c.year === 'number'
    && typeof c.series === 'string'
    && typeof c.code === 'string'
    && typeof c.url === 'string'
    && Array.isArray(c.sessionDates)
    && c.sessionDates.every((d) => typeof d === 'string')
    && (c.sourceUpdatedAtLocal === null || typeof c.sourceUpdatedAtLocal === 'string')
    && (c.last_publisher === undefined || c.last_publisher === null || typeof c.last_publisher === 'string')
    && (c.last_published_at === undefined || c.last_published_at === null || typeof c.last_published_at === 'string')
    && (c.last_changed_at === undefined || c.last_changed_at === null || typeof c.last_changed_at === 'string')
    && (c.last_changed_by === undefined || c.last_changed_by === null || typeof c.last_changed_by === 'string')
    && (c.last_change_id === undefined || c.last_change_id === null || (Number.isSafeInteger(c.last_change_id) && c.last_change_id >= 0))
}

export async function fetchCatalog(signal?: AbortSignal): Promise<Catalog> {
  const response = await fetch(CATALOG_URL, { cache: 'no-cache', credentials: 'omit', signal })
  if (!response.ok) throw new Error(`Каталог ответил HTTP ${response.status}`)
  const data: unknown = await response.json()
  if (!data || typeof data !== 'object') throw new Error('Неверный формат каталога')
  const catalog = data as Partial<Catalog>
  if (catalog.schemaVersion !== 1 || !Array.isArray(catalog.competitions) || !catalog.competitions.every(isCompetition)) {
    throw new Error('Неизвестный формат каталога SwimTab')
  }
  return catalog as Catalog
}

export function sourceTimeText(value: string | null): string {
  if (!value) return 'Не указано в HTML'
  // The source doesn't specify a timezone: show the literal local clock reading.
  const local = value.replace('T', ' ').slice(0, 16)
  return local.replace(/^(\d{4})-(\d{2})-(\d{2}) /, '$3.$2.$1, ')
}

export function publishTimeText(value?: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('ru-RU', {
    timeZone: 'Europe/Moscow', day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit', hour12: false,
  }) + ' МСК'
}

export function sessionDateText(date: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date)
  return match ? `${match[3]}.${match[2]}.${match[1]}` : date
}
