import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { clearCache, readCache, writeCache } from './local-store.js'

let dir = ''

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'local-store-'))
})

afterEach(() => {
  rmSync(dir, { recursive: true, force: true })
})

describe('local-store', () => {
  it('写入后可原样读回', () => {
    writeCache('demo', { value: 42 }, dir)
    expect(readCache('demo', (data) => data as { value: number }, dir)).toEqual({ value: 42 })
  })

  it('没有缓存时返回 null', () => {
    expect(readCache('missing', (data) => data, dir)).toBeNull()
  })

  it('文件损坏或版本不符时当作无缓存', () => {
    writeFileSync(join(dir, 'broken.json'), '{oops', 'utf8')
    expect(readCache('broken', (data) => data, dir)).toBeNull()

    writeFileSync(join(dir, 'old.json'), JSON.stringify({ version: 0, data: 1 }), 'utf8')
    expect(readCache('old', (data) => data, dir)).toBeNull()
  })

  it('解析函数拒绝的数据按无缓存处理', () => {
    writeCache('shape', { unexpected: true }, dir)
    expect(readCache('shape', () => null, dir)).toBeNull()
  })

  it('clearCache 后读不到', () => {
    writeCache('temp', { value: 1 }, dir)
    clearCache('temp', dir)
    expect(readCache('temp', (data) => data, dir)).toBeNull()
  })
})
