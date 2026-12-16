import { CanvasTexture, SRGBColorSpace } from 'three'

/**
 * 3D 深空场景的发光贴图。
 * 关闭了后处理 Bloom，用「加色混合的发光滑片」代替：成本更低，透明画布也不会被泛光糊掉。
 * 纹理按应用生命周期缓存，尺寸固定，避免每个格子各建一张。
 */
let radialGlow: CanvasTexture | null = null
let starPin: CanvasTexture | null = null
let starDot: CanvasTexture | null = null
let meteorTail: CanvasTexture | null = null
let beamGlow: CanvasTexture | null = null
let floorFade: CanvasTexture | null = null
let ringGlow: CanvasTexture | null = null
const nebulaGlows = new Map<number, CanvasTexture>()

/** 中心亮、边缘透明的径向渐变，用作格子落地光晕与地台能量池。 */
export function radialGlowTexture(): CanvasTexture {
  if (radialGlow) return radialGlow

  const size = 256
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) {
    const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
    gradient.addColorStop(0, 'rgba(255, 255, 255, 1)')
    gradient.addColorStop(0.22, 'rgba(255, 255, 255, 0.62)')
    gradient.addColorStop(0.52, 'rgba(255, 255, 255, 0.16)')
    gradient.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, size, size)
  }

  radialGlow = new CanvasTexture(canvas)
  radialGlow.colorSpace = SRGBColorSpace
  return radialGlow
}

/**
 * 星点贴图：中间一块实心亮核，边缘再快速淡出。
 * 3~4px 的点精灵会把 128px 贴图压缩采样，如果亮核太小，
 * 平均下来就只剩一团灰雾；实心核才能在缩小时保持「亮点」的亮度。
 */
export function starPinTexture(): CanvasTexture {
  if (starPin) return starPin

  const size = 128
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) {
    const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
    gradient.addColorStop(0, 'rgba(255, 255, 255, 1)')
    gradient.addColorStop(0.5, 'rgba(255, 255, 255, 1)')
    gradient.addColorStop(0.64, 'rgba(255, 255, 255, 0.72)')
    gradient.addColorStop(0.8, 'rgba(255, 255, 255, 0.24)')
    gradient.addColorStop(0.93, 'rgba(255, 255, 255, 0.05)')
    gradient.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, size, size)
  }

  starPin = new CanvasTexture(canvas)
  starPin.colorSpace = SRGBColorSpace
  return starPin
}

/**
 * 细星点贴图：亮核几乎铺满整张图，只在最外 15% 淡出。
 * 1.5~2px 的星点会把整张图压成一两个像素，亮核不够大就平均成一团灰。
 * 小尺寸层用这张，大尺寸层仍用 starPinTexture（有柔和的边缘）。
 */
export function starDotTexture(): CanvasTexture {
  if (starDot) return starDot

  const size = 64
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) {
    const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
    gradient.addColorStop(0, 'rgba(255, 255, 255, 1)')
    gradient.addColorStop(0.55, 'rgba(255, 255, 255, 1)')
    gradient.addColorStop(0.78, 'rgba(255, 255, 255, 0.85)')
    gradient.addColorStop(0.92, 'rgba(255, 255, 255, 0.32)')
    gradient.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, size, size)
  }

  starDot = new CanvasTexture(canvas)
  starDot.colorSpace = SRGBColorSpace
  return starDot
}

/**
 * 流星尾迹：横向的亮到透明，纵向再做一次羽化。
 * 头在右侧（x=1），尾巴拖到左侧，Sprite 的 rotation 负责对准飞行方向。
 */
export function meteorTailTexture(): CanvasTexture {
  if (meteorTail) return meteorTail

  const width = 256
  const height = 32
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d')
  if (ctx) {
    const trail = ctx.createLinearGradient(0, 0, width, 0)
    trail.addColorStop(0, 'rgba(255, 255, 255, 0)')
    trail.addColorStop(0.55, 'rgba(255, 255, 255, 0.16)')
    trail.addColorStop(0.86, 'rgba(255, 255, 255, 0.72)')
    trail.addColorStop(0.96, 'rgba(255, 255, 255, 1)')
    trail.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = trail
    ctx.fillRect(0, 0, width, height)

    // 纵向羽化：细成一根丝，而不是一根矩形条
    ctx.globalCompositeOperation = 'destination-in'
    const feather = ctx.createLinearGradient(0, 0, 0, height)
    feather.addColorStop(0, 'rgba(255, 255, 255, 0)')
    feather.addColorStop(0.35, 'rgba(255, 255, 255, 0.55)')
    feather.addColorStop(0.5, 'rgba(255, 255, 255, 1)')
    feather.addColorStop(0.65, 'rgba(255, 255, 255, 0.55)')
    feather.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = feather
    ctx.fillRect(0, 0, width, height)
  }

  meteorTail = new CanvasTexture(canvas)
  meteorTail.colorSpace = SRGBColorSpace
  return meteorTail
}

/** 底部实、顶部淡出的竖向渐变，用作选中格子的全息光柱。 */
export function beamGlowTexture(): CanvasTexture {
  if (beamGlow) return beamGlow

  const width = 64
  const height = 256
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d')
  if (ctx) {
    const gradient = ctx.createLinearGradient(0, height, 0, 0)
    gradient.addColorStop(0, 'rgba(255, 255, 255, 0.95)')
    gradient.addColorStop(0.28, 'rgba(255, 255, 255, 0.5)')
    gradient.addColorStop(0.72, 'rgba(255, 255, 255, 0.14)')
    gradient.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, width, height)
  }

  beamGlow = new CanvasTexture(canvas)
  beamGlow.colorSpace = SRGBColorSpace
  return beamGlow
}

/**
 * 地台边缘的径向淡出遮罩：中心白、外围黑，直接当 alphaMap（读取绿通道）。
 * 让地台在远处溶进星空，而不是一块把视野糊死的黑色大板。
 */
export function floorFadeTexture(): CanvasTexture {
  if (floorFade) return floorFade

  const size = 256
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) {
    ctx.fillStyle = '#000000'
    ctx.fillRect(0, 0, size, size)

    const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
    gradient.addColorStop(0, '#ffffff')
    gradient.addColorStop(0.12, '#ffffff')
    gradient.addColorStop(0.17, '#b0b0b0')
    gradient.addColorStop(0.21, '#5a5a5a')
    gradient.addColorStop(0.24, '#000000')
    gradient.addColorStop(1, '#000000')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, size, size)
  }

  floorFade = new CanvasTexture(canvas)
  return floorFade
}

/**
 * 细光环：中心透明，靠外一圈亮边，再向外柔和淡出。
 * 用来做点击天幕的涟漪和悬停亮星的光环，尺寸由 Sprite 缩放，不依赖画布像素。
 */
export function ringGlowTexture(): CanvasTexture {
  if (ringGlow) return ringGlow

  const size = 256
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) {
    const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
    gradient.addColorStop(0, 'rgba(255, 255, 255, 0)')
    gradient.addColorStop(0.5, 'rgba(255, 255, 255, 0)')
    gradient.addColorStop(0.62, 'rgba(255, 255, 255, 0.16)')
    gradient.addColorStop(0.68, 'rgba(255, 255, 255, 0.95)')
    gradient.addColorStop(0.73, 'rgba(255, 255, 255, 0.4)')
    gradient.addColorStop(0.82, 'rgba(255, 255, 255, 0.1)')
    gradient.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, size, size)
  }

  ringGlow = new CanvasTexture(canvas)
  ringGlow.colorSpace = SRGBColorSpace
  return ringGlow
}

/**
 * 星云贴图：几团大瓣云 + 几缕拉长的丝状结构，最后用径向遮罩羽化掉方形边界。
 * 贴图本身是白色的，颜色交给 SpriteMaterial 的 color 染色，一张图可以当多种星云用。
 * 只生成三张变体并缓存：全部用同一张会看出复制粘贴的痕迹，做更多又会浪费显存。
 */
export function nebulaGlowTexture(variant: number): CanvasTexture {
  const cached = nebulaGlows.get(variant)
  if (cached) return cached

  const size = 256
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) {
    // lighter：云瓣重叠处更亮，形成星云内部的明暗层次
    ctx.globalCompositeOperation = 'lighter'

    for (let index = 0; index < 7; index += 1) {
      const cx = size * (0.3 + Math.random() * 0.4)
      const cy = size * (0.3 + Math.random() * 0.4)
      const radius = size * (0.14 + Math.random() * 0.2)
      const gradient = ctx.createRadialGradient(cx, cy, 0, cx, cy, radius)
      gradient.addColorStop(0, 'rgba(255, 255, 255, 0.16)')
      gradient.addColorStop(0.45, 'rgba(255, 255, 255, 0.06)')
      gradient.addColorStop(1, 'rgba(255, 255, 255, 0)')
      ctx.fillStyle = gradient
      ctx.fillRect(0, 0, size, size)
    }

    for (let index = 0; index < 9; index += 1) {
      const cx = size / 2 + (Math.random() - 0.5) * size * 0.42
      const cy = size / 2 + (Math.random() - 0.5) * size * 0.42
      const radius = size * (0.08 + Math.random() * 0.16)
      ctx.save()
      ctx.translate(cx, cy)
      ctx.rotate(Math.random() * Math.PI)
      // 压扁成椭圆，拉出丝状云气而不是一个个圆斑
      ctx.scale(1, 0.24 + Math.random() * 0.28)
      const gradient = ctx.createRadialGradient(0, 0, 0, 0, 0, radius)
      gradient.addColorStop(0, 'rgba(255, 255, 255, 0.14)')
      gradient.addColorStop(0.5, 'rgba(255, 255, 255, 0.05)')
      gradient.addColorStop(1, 'rgba(255, 255, 255, 0)')
      ctx.fillStyle = gradient
      ctx.beginPath()
      ctx.arc(0, 0, radius, 0, Math.PI * 2)
      ctx.fill()
      ctx.restore()
    }

    // 羽化方形边界：星云贴图必须溶进夜空，不能露出贴图的直角
    ctx.globalCompositeOperation = 'destination-in'
    const mask = ctx.createRadialGradient(
      size / 2,
      size / 2,
      size * 0.1,
      size / 2,
      size / 2,
      size * 0.5,
    )
    mask.addColorStop(0, 'rgba(255, 255, 255, 1)')
    mask.addColorStop(0.72, 'rgba(255, 255, 255, 0.85)')
    mask.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = mask
    ctx.fillRect(0, 0, size, size)
  }

  const texture = new CanvasTexture(canvas)
  texture.colorSpace = SRGBColorSpace
  nebulaGlows.set(variant, texture)
  return texture
}
