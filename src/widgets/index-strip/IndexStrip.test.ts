import type { ListMarketIndicesResponse, MarketIndex, MarketNode } from '@platform/contracts'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useMarketStore } from '@/entities/market-node'
import * as api from '@/shared/api'

import IndexStrip from './IndexStrip.vue'

type SharedApiModule = typeof api

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<SharedApiModule>()
  return {
    ...actual,
    fetchMarketIndices: vi.fn(),
    addMarketIndex: vi.fn(),
    removeMarketIndex: vi.fn(),
    searchMarketIndices: vi.fn(),
  }
})

const fetchMarketIndices = vi.mocked(api.fetchMarketIndices)

const OFFLINE_TEXT = '指数行情暂不可用，请稍后重试'

function makeIndex(patch: Partial<MarketIndex> = {}): MarketIndex {
  return {
    secid: '1.000300',
    code: '000300',
    market: 1,
    name: '沪深300',
    price: 4114.32,
    change: 51.2,
    changePct: 1.26,
    preClose: 4063.12,
    high: 4130.5,
    low: 4060.2,
    turnover: 3120.4,
    spark: [4063.12, 4090.5, 4114.32],
    sparkAxis: 240,
    asOf: '2026-11-30',
    ...patch,
  }
}

/** 后端不可用时 rows 会退回 store 里的指数，这里用它构造「有旧数据但接口挂了」的场景。 */
function makeIndexNode(): MarketNode {
  return {
    id: '6a1e6b1e-5c1a-5f2d-9a44-1b7f20a0d1c9',
    symbol: '000001',
    exchange: 'SH',
    name: '上证指数',
    kind: 'index',
    board: 'index',
    price: 3674.49,
    changePct: 1.89,
    amplitude: 2.1,
    turnoverRate: 0,
    volumeRatio: 1,
    turnover: 8620.5,
    marketCap: 0,
    mainNetInflow: 0,
    heat: 0.4,
    tags: [],
    secid: '1.000001',
    custom: false,
    spark: [3606.49, 3640.2, 3674.49],
    sparkAxis: 240,
    createdAt: '2026-11-29T01:30:00.000Z',
    updatedAt: '2026-11-30T07:30:00.000Z',
  }
}

function resolveWith(item: MarketIndex): ListMarketIndicesResponse {
  return { items: [item], asOf: item.asOf }
}

let wrapper: ReturnType<typeof mount> | null = null

function mountStrip(seedNodes: MarketNode[] = []): ReturnType<typeof mount> {
  const pinia = createPinia()
  setActivePinia(pinia)
  if (seedNodes.length) useMarketStore().nodes = seedNodes
  wrapper = mount(IndexStrip, { global: { plugins: [pinia] } })
  return wrapper
}

beforeEach(() => {
  vi.mocked(api.addMarketIndex).mockReset()
  vi.mocked(api.removeMarketIndex).mockReset()
  vi.mocked(api.searchMarketIndices).mockReset()
  fetchMarketIndices.mockReset()
})

afterEach(() => {
  // 组件里挂了 15s 轮询，必须卸载，否则定时器会活到下一个用例里
  wrapper?.unmount()
  wrapper = null
})

describe('IndexStrip 指数行情不可用', () => {
  it('首屏取数失败时给出「不可用」提示，而不是留一条空白面板', async () => {
    fetchMarketIndices.mockRejectedValue(new Error('无法连接后端服务'))

    mountStrip()
    await flushPromises()

    expect(wrapper?.text()).toContain(OFFLINE_TEXT)
    // 失败不等于「没有指数」：空态只在取数成功后才有意义
    expect(wrapper?.text()).not.toContain('暂无指数')
  })

  it('取数成功后不显示不可用提示，并渲染指数行', async () => {
    fetchMarketIndices.mockResolvedValue(resolveWith(makeIndex()))

    mountStrip()
    await flushPromises()

    expect(wrapper?.text()).not.toContain(OFFLINE_TEXT)
    expect(wrapper?.text()).toContain('沪深300')
    expect(wrapper?.text()).toContain('4,114.32')
  })

  it('失败时保留已有指数，并注明下方是最近一次数据', async () => {
    fetchMarketIndices.mockRejectedValue(new Error('请求超时（15s）'))

    mountStrip([makeIndexNode()])
    await flushPromises()

    expect(wrapper?.text()).toContain(OFFLINE_TEXT)
    expect(wrapper?.text()).toContain('（下方为最近一次数据）')
    expect(wrapper?.text()).toContain('上证指数')
  })

  it('点「重试」重新取数，成功后提示消失', async () => {
    fetchMarketIndices
      .mockRejectedValueOnce(new Error('无法连接后端服务'))
      .mockResolvedValueOnce(resolveWith(makeIndex()))

    mountStrip()
    await flushPromises()
    expect(wrapper?.text()).toContain(OFFLINE_TEXT)

    await wrapper?.get('.index-strip__retry').trigger('click')
    await flushPromises()

    expect(wrapper?.text()).not.toContain(OFFLINE_TEXT)
    expect(wrapper?.text()).toContain('沪深300')
  })
})

describe('IndexStrip 提示去重', () => {
  function countOf(text: string): number {
    return (wrapper?.html().match(new RegExp(text, 'g')) ?? []).length
  }

  it('添加指数遇上行情源不可用时，同一句提示只出现一次', async () => {
    fetchMarketIndices.mockRejectedValue(new Error('无法连接后端服务'))
    vi.mocked(api.addMarketIndex).mockRejectedValue(
      new api.ApiError('upstream_unavailable', OFFLINE_TEXT, 502),
    )

    mountStrip()
    await flushPromises()

    await wrapper?.get('.index-strip__add').trigger('click')
    await wrapper?.get('.index-picker__preset').trigger('click')
    await flushPromises()

    // 横幅 + 面板内操作提示曾各写一遍，同屏出现两条相同文案
    expect(countOf(OFFLINE_TEXT)).toBe(1)
    expect(wrapper?.find('.index-strip__notice').exists()).toBe(false)
  })

  it('添加失败但行情源正常时，提示只渲染一处', async () => {
    fetchMarketIndices.mockResolvedValue(resolveWith(makeIndex()))
    vi.mocked(api.addMarketIndex).mockRejectedValue(
      new api.ApiError('not_found', '行情源没有这个指数的报价', 404),
    )

    mountStrip()
    await flushPromises()

    await wrapper?.get('.index-strip__add').trigger('click')
    await wrapper?.get('.index-picker__preset').trigger('click')
    await flushPromises()

    expect(countOf('行情源没有这个指数的报价')).toBe(1)
    expect(wrapper?.text()).not.toContain(OFFLINE_TEXT)
  })
})
