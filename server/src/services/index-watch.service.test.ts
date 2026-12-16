import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as quoteService from './quote.service.js'
import * as tencent from './tencent-quote.js'

vi.mock('./watch-store.js', () => ({
  loadWatchlist: () => null,
  saveWatchlist: () => undefined,
}))

vi.mock('./quote.service.js', async (importOriginal) => {
  const actual = await importOriginal<typeof quoteService>()
  return {
    ...actual,
    fetchWatchedIndexQuotes: vi.fn(),
    fetchWatchedIndexTrend: vi.fn(),
  }
})

vi.mock('./tencent-quote.js', async (importOriginal) => {
  const actual = await importOriginal<typeof tencent>()
  return {
    ...actual,
    fetchTencentQuotes: vi.fn(),
    fetchTencentTrend: vi.fn(),
  }
})

const { IndexWatchError, fetchIndexQuotes, indexWatchService } =
  await import('./index-watch.service.js')

const eastQuotes = vi.mocked(quoteService.fetchWatchedIndexQuotes)
const tencentQuotes = vi.mocked(tencent.fetchTencentQuotes)

function quote(secid: string, name: string, price: number): quoteService.WatchedIndexQuote {
  return {
    secid,
    code: secid.split('.')[1] ?? secid,
    market: Number(secid.split('.')[0] ?? 0),
    name,
    price,
    change: 10,
    changePct: 0.5,
    preClose: price - 10,
    high: price + 5,
    low: price - 5,
    turnover: 1000,
  }
}

beforeEach(() => {
  eastQuotes.mockReset()
  tencentQuotes.mockReset()
})

afterEach(() => {
  vi.mocked(quoteService.fetchWatchedIndexTrend).mockReset()
  vi.mocked(tencent.fetchTencentTrend).mockReset()
})

describe('fetchIndexQuotes 双源兜底', () => {
  it('东财整批挂掉时切腾讯，不让「大盘指数」跟着 502', async () => {
    eastQuotes.mockRejectedValue(new Error('socket hang up'))
    tencentQuotes.mockResolvedValue([quote('1.000001', '上证指数', 3674.49)])

    const result = await fetchIndexQuotes(['1.000001'])

    expect(result.reachable).toBe(true)
    expect(result.rows.map((row) => row.name)).toEqual(['上证指数'])
  })

  it('东财只回一部分时，腾讯只补缺的那几只', async () => {
    eastQuotes.mockResolvedValue([quote('1.000001', '上证指数', 3674.49)])
    tencentQuotes.mockResolvedValue([quote('100.HSI', '恒生指数', 22902.43)])

    const result = await fetchIndexQuotes(['1.000001', '100.HSI'])

    expect(result.rows).toHaveLength(2)
    expect(tencentQuotes).toHaveBeenCalledWith(['100.HSI'])
  })

  it('两个源都没响应时 reachable=false，交给调用方降级', async () => {
    eastQuotes.mockRejectedValue(new Error('socket hang up'))
    tencentQuotes.mockRejectedValue(new Error('腾讯行情不可用（502）'))

    const result = await fetchIndexQuotes(['1.000001'])

    expect(result).toEqual({ rows: [], reachable: false })
  })
})

describe('添加指数', () => {
  it('行情源全挂时报「源不可用」，而不是把用户的指数判成不存在', async () => {
    eastQuotes.mockRejectedValue(new Error('socket hang up'))
    tencentQuotes.mockRejectedValue(new Error('腾讯行情不可用（502）'))

    await expect(indexWatchService.add({ secid: '100.KS11', name: '韩国KOSPI' })).rejects.toSatisfy(
      (error: unknown) =>
        error instanceof IndexWatchError &&
        error.code === 'upstream' &&
        error.message.includes('暂时不可用'),
    )
    // 失败不应把半成品写进自选池
    expect(indexWatchService.secidList()).not.toContain('100.KS11')
  })

  it('行情源正常但没有这个代码时仍报 404 语义', async () => {
    eastQuotes.mockResolvedValue([])
    tencentQuotes.mockResolvedValue([])

    await expect(indexWatchService.add({ secid: '1.999999' })).rejects.toSatisfy(
      (error: unknown) => error instanceof IndexWatchError && error.code === 'not_found',
    )
  })
})
