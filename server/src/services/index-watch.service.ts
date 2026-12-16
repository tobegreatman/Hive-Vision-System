import type { MarketIndex, MarketIndexCandidate } from '@platform/contracts'

import {
  fetchWatchedIndexQuotes,
  fetchWatchedIndexTrend,
  type WatchedIndexQuote,
  type WatchedIndexTrend,
} from './quote.service.js'
import { fetchSearchRows, type SearchRow } from './quote-search.js'
import { fetchTencentQuotes, fetchTencentTrend } from './tencent-quote.js'
import { loadWatchlist, saveWatchlist } from './watch-store.js'

/**
 * 自选指数（板块导航里的「大盘指数」）。
 *
 * 与 A 股盘面拆开的原因：盘面的 MarketNode 契约要求 6 位 A 股代码 + 沪深北交易所，
 * 而用户想加的是「韩国KOSPI」「证券Ⅱ」这类 secid 完全不同的标的。
 * 这里只维护一份 secid 白名单，行情走 quote.service 的统一上游通道：
 * - 快照：`ulist.np` 一次批量取回（沪 / 深 / 板块 / 全球混排都行）
 * - 分时：`trends2` 每只一次，缓存 60s（分钟数据本身一分钟才变一次）
 *
 * 东财 push2 三个域会按出口 IP 掐连接（WAF），只绑一个源时整个「大盘指数」区域
 * 连同「添加指数」一起变成 502——个股自选早就接了腾讯兜底，指数这条漏了，这里补齐。
 *
 * 列表落盘到 `.cache/index-watch.json`：服务重启后按存档恢复；没有存档时回到默认三大指数。
 */

const DEFAULT_SECIDS = ['1.000001', '0.399001', '0.399006']
/** 上限既保护上游额度，也避免左侧面板无限拉长。 */
const MAX_WATCHED = 10
const QUOTE_TTL_MS = 15_000
const TREND_TTL_MS = 60_000
const SEARCH_TTL_MS = 5 * 60_000
const SECID_PATTERN = /^\d{1,3}\.[A-Za-z0-9]{1,16}$/

export type IndexWatchErrorCode = 'limit' | 'not_found' | 'upstream'

export class IndexWatchError extends Error {
  constructor(
    readonly code: IndexWatchErrorCode,
    message: string,
  ) {
    super(message)
    this.name = 'IndexWatchError'
  }
}

function toItem(
  quote: WatchedIndexQuote,
  trend: WatchedIndexTrend | null,
  asOf = new Date().toISOString(),
): MarketIndex {
  return {
    ...quote,
    spark: trend?.points ?? [],
    sparkAxis: trend?.axisMinutes ?? null,
    asOf,
  }
}

function toCandidate(raw: SearchRow): MarketIndexCandidate | null {
  const secid = String(raw.QuoteID ?? '').trim()
  const code = String(raw.Code ?? '').trim()
  const name = String(raw.Name ?? '').trim()
  const market = Number(raw.MktNum)
  const typeLabel = String(raw.SecurityTypeName ?? '').trim()

  if (!SECID_PATTERN.test(secid) || !code || !name || !Number.isInteger(market)) return null

  const kind = typeLabel.includes('板块') ? 'sector' : typeLabel.includes('指数') ? 'index' : null
  if (!kind) return null

  return {
    secid,
    code,
    market,
    name: name.slice(0, 24),
    kind,
    typeLabel: (typeLabel || '指数').slice(0, 12),
  }
}

export interface IndexQuotes {
  rows: WatchedIndexQuote[]
  /**
   * 至少有一个源给出有效响应。
   * 用来区分两种「没有报价」：源全挂了（稍后重试）vs 源正常但没有这个代码（代码不存在）。
   */
  reachable: boolean
}

/**
 * 指数快照：东财为主、腾讯补缺。
 *
 * 两个源能力不同——东财认全部 secid（A 股 / 板块 / 全球），腾讯只认 A 股 6 位码与港股主要指数，
 * 所以腾讯只补东财没取到的那些，不整体替换。东财 push2 被 WAF 掐连接时
 * （`socket hang up`，今天三个域全挂），腾讯这一段就是「大盘指数」区域唯一的活路。
 */
export async function fetchIndexQuotes(secids: string[]): Promise<IndexQuotes> {
  if (secids.length === 0) return { rows: [], reachable: false }

  let rows: WatchedIndexQuote[] = []
  let reachable = false

  try {
    rows = await fetchWatchedIndexQuotes(secids)
    reachable = true
  } catch {
    // 东财整批失败：交给下面的腾讯兜底，而不是直接让「添加指数」跟着 502
  }

  const missing = secids.filter((secid) => !rows.some((row) => row.secid === secid))
  if (missing.length > 0) {
    try {
      rows = rows.concat(await fetchTencentQuotes(missing))
      reachable = true
    } catch {
      // 两个源都没有响应：reachable 保持原值，降级方式由调用方决定
    }
  }

  return { rows, reachable }
}

export class IndexWatchService {
  private readonly secids: string[]

  constructor() {
    const saved = loadWatchlist('index-watch', (secid) => SECID_PATTERN.test(secid))
    this.secids = saved ? saved.secids.slice(0, MAX_WATCHED) : [...DEFAULT_SECIDS]
  }

  private persist(): void {
    saveWatchlist('index-watch', this.secids, {})
  }

  private quotesCache: { at: number; key: string; value: IndexQuotes } | null = null
  private quotesInflight: { key: string; promise: Promise<IndexQuotes> } | null = null

  private readonly trendCache = new Map<string, { at: number; value: WatchedIndexTrend }>()
  private readonly trendInflight = new Map<string, Promise<WatchedIndexTrend>>()

  private readonly searchCache = new Map<string, { at: number; value: MarketIndexCandidate[] }>()

  secidList(): string[] {
    return [...this.secids]
  }

  async list(): Promise<MarketIndex[]> {
    const secids = [...this.secids]
    if (secids.length === 0) return []

    const { rows: quotes, reachable } = await this.ensureQuotes(secids)
    // 一个源都没响应时不要把空数组当成「用户没加指数」返回：前端会显示「暂无指数」，
    // 而真实情况是行情不可用。抛出去让路由回 502，面板据此给出「暂不可用」提示。
    if (quotes.length === 0 && !reachable) {
      throw new Error('指数行情源全部不可用（东财与腾讯均无响应）')
    }
    const trends = await Promise.all(
      secids.map(async (secid) => {
        try {
          return [secid, await this.ensureTrend(secid)] as const
        } catch {
          // 分时挂了不影响主列表：前端会画一条空基线
          return [secid, null] as const
        }
      }),
    )

    const quoteBySecid = new Map(quotes.map((quote) => [quote.secid, quote]))
    const trendBySecid = new Map(trends)
    const asOf = new Date().toISOString()

    return secids.flatMap((secid) => {
      const quote = quoteBySecid.get(secid)
      return quote ? [toItem(quote, trendBySecid.get(secid) ?? null, asOf)] : []
    })
  }

  async add(input: { secid: string; name?: string }): Promise<MarketIndex> {
    if (!SECID_PATTERN.test(input.secid)) {
      throw new IndexWatchError('not_found', '指数代码格式应为「市场.代码」，如 100.KS11')
    }

    if (this.secids.includes(input.secid)) {
      const existing = (await this.list()).find((item) => item.secid === input.secid)
      if (existing) return existing
    }

    if (this.secids.length >= MAX_WATCHED) {
      throw new IndexWatchError('limit', `最多同时监控 ${MAX_WATCHED} 个指数，请先移除一个`)
    }

    const { rows, reachable } = await fetchIndexQuotes([input.secid])
    const [quote] = rows
    if (!quote) {
      // 两个源都没响应 = 行情不可用（可以重试）；源有响应但没这行 = 代码不存在（重试也没用）
      throw reachable
        ? new IndexWatchError('not_found', '行情源没有这个指数的报价')
        : new IndexWatchError('upstream', '指数行情源暂时不可用（东财与腾讯均无响应），请稍后重试')
    }

    if (input.name && quote.name === quote.code) quote.name = input.name

    this.secids.push(input.secid)
    this.persist()
    this.quotesCache = null
    this.trendCache.delete(input.secid)

    let trend: WatchedIndexTrend | null = null
    try {
      trend = await this.ensureTrend(input.secid, true)
    } catch {
      // 分时首次失败不阻塞添加，下一轮 list 会再试
    }

    return toItem(quote, trend)
  }

  remove(secid: string): boolean {
    const index = this.secids.indexOf(secid)
    if (index < 0) return false

    this.secids.splice(index, 1)
    this.persist()
    this.quotesCache = null
    this.trendCache.delete(secid)
    this.trendInflight.delete(secid)
    return true
  }

  /** 搜索指数 / 板块；只保留上游类型为「指数」「板块」的结果，个股直接过滤掉。 */
  async search(query: string): Promise<MarketIndexCandidate[]> {
    const keyword = query.trim()
    if (!keyword) return []

    const cached = this.searchCache.get(keyword)
    if (cached && Date.now() - cached.at < SEARCH_TTL_MS) return cached.value

    let rows: SearchRow[]
    try {
      rows = await fetchSearchRows(keyword)
    } catch (error) {
      throw new IndexWatchError(
        'upstream',
        error instanceof Error ? error.message : '指数搜索暂不可用',
      )
    }

    const seen = new Set<string>()
    const value: MarketIndexCandidate[] = []
    for (const row of rows) {
      const candidate = toCandidate(row)
      if (!candidate || seen.has(candidate.secid)) continue
      seen.add(candidate.secid)
      value.push(candidate)
      if (value.length >= 12) break
    }

    this.searchCache.set(keyword, { at: Date.now(), value })
    return value
  }

  private async ensureQuotes(secids: string[]): Promise<IndexQuotes> {
    const key = secids.join(',')

    if (
      this.quotesCache &&
      this.quotesCache.key === key &&
      Date.now() - this.quotesCache.at < QUOTE_TTL_MS
    ) {
      return this.quotesCache.value
    }
    if (this.quotesInflight?.key === key) return this.quotesInflight.promise

    const promise = fetchIndexQuotes(secids)
      .then((value) => {
        this.quotesCache = { at: Date.now(), key, value }
        return value
      })
      .finally(() => {
        if (this.quotesInflight?.promise === promise) this.quotesInflight = null
      })

    this.quotesInflight = { key, promise }
    return promise
  }

  private async ensureTrend(secid: string, force = false): Promise<WatchedIndexTrend> {
    const cached = this.trendCache.get(secid)
    if (!force && cached && Date.now() - cached.at < TREND_TTL_MS) return cached.value

    const inflight = this.trendInflight.get(secid)
    if (inflight) return inflight

    const promise = (async () => {
      try {
        return await fetchWatchedIndexTrend(secid)
      } catch (error) {
        // 东财分时同样是 push2 域（WAF 一来就整片挂），能转腾讯就转；
        // 腾讯没有这只代码时把原错误抛回去，由 list 把分时记 null、只留快照。
        const fallback = await fetchTencentTrend(secid).catch(() => null)
        if (fallback) return fallback
        throw error
      }
    })()
      .then((value) => {
        this.trendCache.set(secid, { at: Date.now(), value })
        return value
      })
      .finally(() => {
        if (this.trendInflight.get(secid) === promise) this.trendInflight.delete(secid)
      })

    this.trendInflight.set(secid, promise)
    return promise
  }
}

export const indexWatchService = new IndexWatchService()
