import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * 自选池落盘：服务重启后恢复用户添加的标的。
 *
 * 只存「用户选择」（secid 白名单与兜底名称），行情 / 分时 / K 线一律不存——
 * 那些数据分钟级变化，落盘只会让重启后先看到一帧陈旧价格。
 *
 * 写盘走原子写：先写同目录临时文件再 rename，避免进程被杀时留下半个 JSON。
 */

const STORE_VERSION = 1

/** 仓库根目录下的 .cache/，已在 .gitignore 中忽略；测试环境没有 file URL 时退回工作目录。 */
function defaultDir(): string {
  const url = import.meta.url
  if (url.startsWith('file:')) return join(fileURLToPath(new URL('../../../', url)), '.cache')
  return join(process.cwd(), '.cache')
}

interface WatchlistFile {
  version: number
  updatedAt: string
  secids: string[]
  names: Record<string, string>
}

export interface RestoredWatchlist {
  secids: string[]
  names: Record<string, string>
}

function filePathOf(name: string, dir: string): string {
  return join(dir, `${name}.json`)
}

/** 首次启动 / 文件损坏 / 版本不符都当作没有存档，不能影响服务启动。 */
export function loadWatchlist(
  name: string,
  isSecid: (value: string) => boolean,
  dir: string = defaultDir(),
): RestoredWatchlist | null {
  let raw: string
  try {
    raw = readFileSync(filePathOf(name, dir), 'utf8')
  } catch {
    return null
  }

  try {
    const parsed = JSON.parse(raw) as Partial<WatchlistFile> | null
    if (!parsed || parsed.version !== STORE_VERSION || !Array.isArray(parsed.secids)) return null

    const secids: string[] = []
    for (const value of parsed.secids) {
      if (typeof value !== 'string' || !isSecid(value) || secids.includes(value)) continue
      secids.push(value)
    }

    const names: Record<string, string> = {}
    if (parsed.names && typeof parsed.names === 'object') {
      for (const [secid, value] of Object.entries(parsed.names)) {
        if (typeof value === 'string' && value.trim()) names[secid] = value
      }
    }

    return { secids, names }
  } catch {
    return null
  }
}

export function saveWatchlist(
  name: string,
  secids: string[],
  names: Record<string, string>,
  dir: string = defaultDir(),
): void {
  const target = filePathOf(name, dir)
  const tmp = `${target}.${process.pid}.${Date.now()}.tmp`
  const payload: WatchlistFile = {
    version: STORE_VERSION,
    updatedAt: new Date().toISOString(),
    secids: [...secids],
    names,
  }

  try {
    mkdirSync(dirname(target), { recursive: true })
    writeFileSync(tmp, JSON.stringify(payload), 'utf8')
    renameSync(tmp, target)
  } catch (error) {
    // 落盘失败不影响本次操作：自选仍然生效，只是重启后恢复不了
    console.warn(
      '[watchlist] 自选池落盘失败:',
      error instanceof Error ? error.message : String(error),
    )
  }
}
