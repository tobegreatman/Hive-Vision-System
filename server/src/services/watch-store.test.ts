import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { loadWatchlist, saveWatchlist } from './watch-store.js'

const isSecid = (value: string): boolean => /^\d{1,3}\.[A-Za-z0-9]{1,16}$/.test(value)

let dir = ''

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'watch-store-'))
})

afterEach(() => {
  rmSync(dir, { recursive: true, force: true })
})

describe('watch-store', () => {
  it('写入后能原样读回，并保留兜底名称', () => {
    saveWatchlist('stock-watch', ['0.002558', '1.600519'], { '0.002558': '巨人网络' }, dir)
    expect(loadWatchlist('stock-watch', isSecid, dir)).toEqual({
      secids: ['0.002558', '1.600519'],
      names: { '0.002558': '巨人网络' },
    })
  })

  it('空列表也会落盘：用户清空后重启不应回到默认值', () => {
    saveWatchlist('index-watch', [], {}, dir)
    expect(loadWatchlist('index-watch', isSecid, dir)).toEqual({ secids: [], names: {} })
  })

  it('没有存档时返回 null', () => {
    expect(loadWatchlist('missing', isSecid, dir)).toBeNull()
  })

  it('文件损坏 / 版本不符时当作没有存档', () => {
    writeFileSync(join(dir, 'broken.json'), '{not-json', 'utf8')
    expect(loadWatchlist('broken', isSecid, dir)).toBeNull()

    writeFileSync(
      join(dir, 'old.json'),
      JSON.stringify({ version: 0, secids: ['0.002558'], names: {} }),
      'utf8',
    )
    expect(loadWatchlist('old', isSecid, dir)).toBeNull()
  })

  it('过滤非法 secid 与重复项', () => {
    writeFileSync(
      join(dir, 'stock-watch.json'),
      JSON.stringify({
        version: 1,
        updatedAt: '2026-11-12T00:00:00.000Z',
        secids: ['0.002558', 'bad', '0.002558', 42],
        names: { '0.002558': '巨人网络', bad: '' },
      }),
      'utf8',
    )
    expect(loadWatchlist('stock-watch', isSecid, dir)).toEqual({
      secids: ['0.002558'],
      names: { '0.002558': '巨人网络' },
    })
  })
})
