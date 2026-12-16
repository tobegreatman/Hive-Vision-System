import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * 进程间共享的本地缓存文件。
 *
 * 只存「重启 / 多进程需要续上」的状态（熔断冷却、代码清单），不存行情本身。
 * 统一两份契约：
 * - 原子写：先写同目录临时文件再 rename，进程被杀不会留下半个 JSON；
 * - 信封校验：`{ version, updatedAt, data }`，版本不符按无缓存处理。
 */

const STORE_VERSION = 1

interface CacheEnvelope {
  version: number
  updatedAt: string
  data: unknown
}

function defaultDir(): string {
  const url = import.meta.url
  if (url.startsWith('file:')) return join(fileURLToPath(new URL('../../../', url)), '.cache')
  // 测试环境（jsdom）里 import.meta.url 不是 file URL，退回工作目录
  return join(process.cwd(), '.cache')
}

export function readCache<T>(
  name: string,
  parse: (data: unknown) => T | null,
  dir: string = defaultDir(),
): T | null {
  let raw: string
  try {
    raw = readFileSync(join(dir, `${name}.json`), 'utf8')
  } catch {
    return null
  }

  try {
    const parsed = JSON.parse(raw) as Partial<CacheEnvelope> | null
    if (!parsed || parsed.version !== STORE_VERSION) return null
    return parse(parsed.data)
  } catch {
    return null
  }
}

export function writeCache(name: string, data: unknown, dir: string = defaultDir()): void {
  const target = join(dir, `${name}.json`)
  const tmp = `${target}.${process.pid}.${Date.now()}.tmp`
  const envelope: CacheEnvelope = {
    version: STORE_VERSION,
    updatedAt: new Date().toISOString(),
    data,
  }

  try {
    mkdirSync(dirname(target), { recursive: true })
    writeFileSync(tmp, JSON.stringify(envelope), 'utf8')
    renameSync(tmp, target)
  } catch (error) {
    // 缓存写失败不影响主流程，只是重启后恢复不了
    console.warn('[cache] 本地缓存写入失败:', error instanceof Error ? error.message : String(error))
  }
}

export function clearCache(name: string, dir: string = defaultDir()): void {
  try {
    rmSync(join(dir, `${name}.json`), { force: true })
  } catch {
    // 删除失败等同仍为关闭态，下次成功时会再清一次
  }
}
