import { BufferAttribute, BufferGeometry, Color, Vector3 } from 'three'

/**
 * 星图几何：星点、银河带、星团与亮星。
 *
 * 全部用固定种子生成。刷新或 HMR 后星图保持一致，
 * 否则每次热更新都换一张图，调视觉时分不清改动到底有没有生效。
 */

const TAU = Math.PI * 2

/**
 * 银河带的「极点」。带子铺在与此向量垂直的大圆上。
 *
 * 这个方向不是随手取的：相机固定俯视蜂巢，屏幕上方的「深空」其实位于
 * 地平线以下约 6°~24°。把大圆压到这一条视窗里，银河带才会真正出现在
 * 蜂巢背后，而不是跑到画面外的天顶。
 */
const BAND_NORMAL = new Vector3(0.12, 0.969, -0.215).normalize()

/** 大圆平面内的一组正交基，用切向参数 along 铺开整条星带。 */
const BAND_U = new Vector3().crossVectors(BAND_NORMAL, new Vector3(0, 1, 0)).normalize()
const BAND_V = new Vector3().crossVectors(BAND_NORMAL, BAND_U).normalize()

/** 银河带上星云团的角度，星点会向这些位置聚拢，形成疏密不均的星群。 */
const BAND_CLOUDS = [0.35, 0.9, 1.35, 1.85, 2.07, 2.5, 3.1, 3.8, 4.6, 5.4]

/** 银心方向：靠近它的星点偏暖、偏亮，离得越远越冷。 */
const GALACTIC_CENTER = 2.05

const COOL_PALETTE = [
  new Color('#ffffff'),
  new Color('#dcecff'),
  new Color('#9fc4ff'),
  new Color('#c8b8ff'),
]

const WARM_PALETTE = [
  new Color('#ffffff'),
  new Color('#ffe6b8'),
  new Color('#ffc9a0'),
  new Color('#ffb3c8'),
]

/** mulberry32：几行代码的确定性随机，用来保证星图稳定。 */
export function createRandom(seed: number): () => number {
  let state = seed >>> 0
  return () => {
    state = (state + 0x6d2b79f5) >>> 0
    let value = state
    value = Math.imul(value ^ (value >>> 15), value | 1)
    value ^= value + Math.imul(value ^ (value >>> 7), value | 61)
    return ((value ^ (value >>> 14)) >>> 0) / 4294967296
  }
}

/** 由银道角、带内偏移与抬升量求一个天球方向。 */
export function bandDirection(along: number, normalOffset = 0, lift = 0): Vector3 {
  return new Vector3()
    .addScaledVector(BAND_U, Math.cos(along))
    .addScaledVector(BAND_V, Math.sin(along))
    .addScaledVector(BAND_NORMAL, normalOffset)
    .addScaledVector(new Vector3(0, 1, 0), lift)
    .normalize()
}

/** 方位角 0 朝屏幕正前方（-Z），向右为正；仰角向上为正。 */
export function skyDirection(azimuth: number, elevation: number): Vector3 {
  const cosElevation = Math.cos(elevation)
  return new Vector3(
    Math.sin(azimuth) * cosElevation,
    Math.sin(elevation),
    -Math.cos(azimuth) * cosElevation,
  ).normalize()
}

/** 以方向为法线取一组切线，用来把星团铺成圆盘。 */
function tangentBasis(direction: Vector3): [Vector3, Vector3] {
  const helper = Math.abs(direction.y) > 0.9 ? new Vector3(1, 0, 0) : new Vector3(0, 1, 0)
  const tangentA = new Vector3().crossVectors(direction, helper).normalize()
  const tangentB = new Vector3().crossVectors(direction, tangentA).normalize()
  return [tangentA, tangentB]
}

function writeStarColor(
  target: Float32Array,
  index: number,
  palette: readonly Color[],
  brightness: number,
  rng: () => number,
): void {
  const color = palette[Math.floor(rng() * palette.length)] ?? palette[0]
  if (!color) return
  target[index * 3] = color.r * brightness
  target[index * 3 + 1] = color.g * brightness
  target[index * 3 + 2] = color.b * brightness
}

/**
 * 逐颗星的尺寸 / 闪烁参数。
 *
 * 尺寸走幂次分布而不是均匀分布：绝大多数是 1~2px 的暗星，
 * 只有极少数撑到 6~8px。星空「像星空」的全部秘密就在这个比例上，
 * 均匀分布只会得到一层噪点。真实星空同样是暗星压着亮星。
 */
function writeStarMotion(
  sizes: Float32Array,
  phases: Float32Array,
  twinkles: Float32Array,
  index: number,
  brightness: number,
  options: { minSize: number; maxSize: number; sizeCurve: number },
  rng: () => number,
): void {
  const { minSize, maxSize, sizeCurve } = options
  sizes[index] = minSize + rng() ** sizeCurve * (maxSize - minSize)
  phases[index] = rng() * TAU
  // 暗星闪得明显、亮星几乎不动，和肉眼看天的情况一致
  twinkles[index * 2] = 0.34 - brightness * 0.22
  twinkles[index * 2 + 1] = 0.6 + rng() * 2.4
}

function writeStarAttributes(
  geometry: BufferGeometry,
  colors: Float32Array,
  sizes: Float32Array,
  phases: Float32Array,
  twinkles: Float32Array,
): void {
  geometry.setAttribute('aColor', new BufferAttribute(colors, 3))
  geometry.setAttribute('aSize', new BufferAttribute(sizes, 1))
  geometry.setAttribute('aPhase', new BufferAttribute(phases, 1))
  geometry.setAttribute('aTwinkle', new BufferAttribute(twinkles, 2))
}

function pickBandAngle(rng: () => number): number {
  // 六成星点聚进几团星云，剩下均匀铺满整条大圆。
  if (rng() < 0.62) {
    const center = BAND_CLOUDS[Math.floor(rng() * BAND_CLOUDS.length)] ?? Math.PI
    return center + (rng() + rng() + rng() - 1.5) * 0.32
  }
  return rng() * TAU
}

export interface StarLayerOptions {
  seed: number
  count: number
  minBrightness: number
  maxBrightness?: number
  minDistance: number
  maxDistance: number
  /**
   * 银河带厚度（弧度）。0 表示整片天穹均匀撒点；
   * 数值越大，星点越靠拢到银道大圆附近。
   */
  bandSpread?: number
  /** 在带中心推开一条窄缝当作星际尘带；光晕层不要用，否则星带会显得残缺。 */
  dustLane?: boolean
  /** 星点直径下限 / 上限（CSS 像素） */
  minSize?: number
  maxSize?: number
  /** 尺寸分布的幂次，越大亮星越稀少 */
  sizeCurve?: number
}

/**
 * 一层星点。均匀层只铺上半球（略低于地平线），
 * 银河带层则沿大圆拱桥分布，越靠近银心越暖。
 */
export function createStarLayer(options: StarLayerOptions): BufferGeometry {
  const {
    seed,
    count,
    minBrightness,
    maxBrightness = 1,
    minDistance,
    maxDistance,
    bandSpread = 0,
    dustLane = false,
    minSize = 1.4,
    maxSize = 6,
    sizeCurve = 3.2,
  } = options

  const positions = new Float32Array(count * 3)
  const colors = new Float32Array(count * 3)
  const sizes = new Float32Array(count)
  const phases = new Float32Array(count)
  const twinkles = new Float32Array(count * 2)
  const rng = createRandom(seed)
  // 尺寸和闪烁用独立随机流：位置序列是逐颗调过的，不能被新参数挤乱
  const motionRng = createRandom(seed * 7919 + 17)

  for (let index = 0; index < count; index += 1) {
    const distance = minDistance + rng() * (maxDistance - minDistance)
    let x: number
    let y: number
    let z: number
    let warm: boolean

    if (bandSpread > 0) {
      const along = pickBandAngle(rng)
      let spread = (rng() + rng() + rng() - 1.5) * bandSpread
      if (dustLane && spread > -bandSpread * 0.62 && spread < -bandSpread * 0.14) {
        // 尘带不是把星点删掉，而是把它们从一条窄缝里推开：
        // 点数不变，视觉上却会露出发暗的星际尘埃。
        spread -= bandSpread * 0.4
      }
      const direction = bandDirection(along, spread)
      x = direction.x * distance
      y = direction.y * distance
      z = direction.z * distance
      warm = Math.cos(along - GALACTIC_CENTER) > 0.35
    } else {
      // 整个天球均匀撒点：相机俯视蜂巢，屏幕里的深空其实大部分在地平线以下，
      // 只铺上半球的话星空几乎全部落在画面外。
      const cosTheta = rng() * 2 - 1
      const theta = Math.acos(cosTheta)
      const phi = rng() * TAU

      x = distance * Math.sin(theta) * Math.cos(phi)
      y = distance * cosTheta
      z = distance * Math.sin(theta) * Math.sin(phi)
      warm = rng() < 0.14
    }

    positions[index * 3] = x
    positions[index * 3 + 1] = y
    positions[index * 3 + 2] = z

    // 平方偏置：绝大多数是暗星，亮星只占少数，星空才有明暗层次
    const brightness = minBrightness + rng() ** 2 * (maxBrightness - minBrightness)
    writeStarColor(colors, index, warm ? WARM_PALETTE : COOL_PALETTE, brightness, rng)
    writeStarMotion(
      sizes,
      phases,
      twinkles,
      index,
      brightness,
      { minSize, maxSize, sizeCurve },
      motionRng,
    )
  }

  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new BufferAttribute(positions, 3))
  writeStarAttributes(geometry, colors, sizes, phases, twinkles)
  return geometry
}

interface ClusterSeed {
  azimuth: number
  elevation: number
  /** 星团角半径（弧度） */
  radius: number
  count: number
  seed: number
}

/**
 * 沿银河带散落的疏散星团：中心密、边缘稀。
 * 前三个落在默认取景的深空条带里，保证一进页面就能看到成团的星群。
 */
const CLUSTER_SEEDS: readonly ClusterSeed[] = [
  { azimuth: -0.46, elevation: -0.24, radius: 0.06, count: 220, seed: 11 },
  { azimuth: 0.34, elevation: -0.34, radius: 0.055, count: 200, seed: 23 },
  { azimuth: 0.9, elevation: -0.1, radius: 0.05, count: 170, seed: 37 },
  { azimuth: -1.15, elevation: 0.14, radius: 0.06, count: 180, seed: 41 },
  { azimuth: 1.92, elevation: 0.32, radius: 0.055, count: 170, seed: 53 },
  { azimuth: -2.35, elevation: -0.06, radius: 0.05, count: 160, seed: 67 },
  { azimuth: 2.7, elevation: -0.4, radius: 0.06, count: 190, seed: 79 },
]

export interface ClusterField {
  geometry: BufferGeometry
  /** 各星团中心方向，用来放一团柔和的星团辉光。 */
  centers: Vector3[]
}

export function createClusterField(): ClusterField {
  const positions: number[] = []
  const colors: number[] = []
  const sizes: number[] = []
  const phases: number[] = []
  const twinkles: number[] = []
  const centers: Vector3[] = []

  for (const cluster of CLUSTER_SEEDS) {
    const center = skyDirection(cluster.azimuth, cluster.elevation)
    centers.push(center)
    const [tangentA, tangentB] = tangentBasis(center)
    const rng = createRandom(cluster.seed)

    for (let index = 0; index < cluster.count; index += 1) {
      const angle = rng() * TAU
      // 幂次让中心更密，越靠外越稀
      const radius = cluster.radius * rng() ** 1.6
      const direction = center
        .clone()
        .addScaledVector(tangentA, Math.cos(angle) * radius)
        .addScaledVector(tangentB, Math.sin(angle) * radius)
        .normalize()
      const distance = 64 + rng() * 32

      positions.push(direction.x * distance, direction.y * distance, direction.z * distance)

      const brightness = 0.55 + rng() ** 1.5 * 0.45
      const palette = rng() < 0.24 ? WARM_PALETTE : COOL_PALETTE
      const color = palette[Math.floor(rng() * palette.length)] ?? palette[0]
      if (color) colors.push(color.r * brightness, color.g * brightness, color.b * brightness)

      // 星团里应当有更亮的成员星，尺寸上限比背景层高
      sizes.push(1.4 + rng() ** 4 * 4.2)
      phases.push(rng() * TAU)
      twinkles.push(0.14 + rng() * 0.1, 0.5 + rng() * 1.8)
    }
  }

  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new BufferAttribute(new Float32Array(positions), 3))
  writeStarAttributes(
    geometry,
    new Float32Array(colors),
    new Float32Array(sizes),
    new Float32Array(phases),
    new Float32Array(twinkles),
  )
  return { geometry, centers }
}

/** 亮星半径：点击涟漪也落在同一个球面上，落点才不会和星点脱节 */
export const BEACON_RADIUS = 86

/** 少量亮星：负责拉开前后层次。 */
export function createBeaconField(): BufferGeometry {
  const count = 240
  const positions = new Float32Array(count * 3)
  const colors = new Float32Array(count * 3)
  const sizes = new Float32Array(count)
  const phases = new Float32Array(count)
  const twinkles = new Float32Array(count * 2)
  const rng = createRandom(97)
  const motionRng = createRandom(1483)

  for (let index = 0; index < count; index += 1) {
    // 整个天球都撒，相机俯视时深空条带里才有足够的星点
    const cosTheta = rng() * 1.98 - 0.99
    const theta = Math.acos(cosTheta)
    const phi = rng() * TAU
    const x = Math.sin(theta) * Math.cos(phi)
    const y = cosTheta
    const z = Math.sin(theta) * Math.sin(phi)
    positions[index * 3] = x * BEACON_RADIUS
    positions[index * 3 + 1] = y * BEACON_RADIUS
    positions[index * 3 + 2] = z * BEACON_RADIUS

    const brightness = 0.8 + rng() ** 1.4 * 0.2
    writeStarColor(colors, index, rng() < 0.2 ? WARM_PALETTE : COOL_PALETTE, brightness, rng)
    writeStarMotion(
      sizes,
      phases,
      twinkles,
      index,
      brightness,
      { minSize: 2.4, maxSize: 6.8, sizeCurve: 3.2 },
      motionRng,
    )
  }

  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new BufferAttribute(positions, 3))
  writeStarAttributes(geometry, colors, sizes, phases, twinkles)
  return geometry
}

/**
 * 天穹上的「主角星」：整片星空必须有一眼看过去能落脚的地方。
 *
 * 默认取景只占天球的 6%，所以「亮星」不能按全天空的平均密度撒 ——
 * 那样画面里一次只会有两颗，等于没做。这里按银道带密集布点，
 * 保证默认视角里能同时看到七八颗，抬头看哪儿都有落脚点。
 */
export interface HeroStar {
  position: Vector3
  color: Color
  size: number
}

export function createHeroStars(): { geometry: BufferGeometry; halos: HeroStar[] } {
  const count = 70
  const positions = new Float32Array(count * 3)
  const colors = new Float32Array(count * 3)
  const sizes = new Float32Array(count)
  const phases = new Float32Array(count)
  const twinkles = new Float32Array(count * 2)
  const heroes: HeroStar[] = []

  const rng = createRandom(2027)

  for (let index = 0; index < count; index += 1) {
    // 七成半沿银道带落点，其余散在带外，避免银心以外空得没有交代
    const direction =
      index < count * 0.75
        ? bandDirection(rng() * TAU, (rng() - 0.5) * 0.22)
        : skyDirection(rng() * TAU, -0.7 + rng() * 0.62)

    const distance = 88 + rng() * 8
    const x = direction.x * distance
    const y = direction.y * distance
    const z = direction.z * distance
    positions[index * 3] = x
    positions[index * 3 + 1] = y
    positions[index * 3 + 2] = z

    const warm = rng() < 0.3
    const palette = warm ? WARM_PALETTE : COOL_PALETTE
    const color = palette[Math.floor(rng() * palette.length)] ?? palette[0]
    const brightness = 0.9 + rng() * 0.1
    if (color) {
      colors[index * 3] = color.r * brightness
      colors[index * 3 + 1] = color.g * brightness
      colors[index * 3 + 2] = color.b * brightness
    }

    // 幂次分布：大部分 14~18px，只有两三颗撑到 34px。
    // 星芒需要足够的像素才画得出一根线，低于 12px 就只剩一团亮核。
    const size = 14 + rng() ** 2.2 * 20
    sizes[index] = size
    phases[index] = rng() * TAU
    twinkles[index * 2] = 0.06 + rng() * 0.08
    twinkles[index * 2 + 1] = 0.4 + rng() * 1.1

    if (color) heroes.push({ position: new Vector3(x, y, z), color, size })
  }

  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new BufferAttribute(positions, 3))
  writeStarAttributes(geometry, colors, sizes, phases, twinkles)

  // 只给最亮的几颗补外圈柔光，否则每颗都带光晕会糊成一片
  const halos = heroes
    .slice()
    .sort((a, b) => b.size - a.size)
    .slice(0, 14)
    .map((hero) => ({ ...hero }))

  return { geometry, halos }
}

/**
 * 银河底光：沿银道大圆铺一圈极大而极淡的光斑。
 * 星点再密也是离散的，只有下面先垫一层连续的光，银河才会读成「带」而不是「沙」。
 */
export function createBandHazeGlow(): NebulaSeed[] {
  const rng = createRandom(733)
  const glows: NebulaSeed[] = []

  for (let index = 0; index < 12; index += 1) {
    const along = (index / 12) * TAU + 0.12
    const direction = bandDirection(along, (rng() - 0.5) * 0.05)
    const distance = 132 + rng() * 14
    const warm = Math.cos(along - GALACTIC_CENTER) > 0.2

    glows.push({
      id: `band-haze-${index}`,
      position: [direction.x * distance, direction.y * distance, direction.z * distance],
      scale: 104 + rng() * 58,
      color: warm ? '#ffdcb4' : '#b9d0ff',
      opacity: warm ? 0.085 : 0.06,
      rotation: rng() * Math.PI,
      variant: (index % 3) as 0 | 1 | 2,
      flow: 0.18,
      spin: 0,
      pulse: 0.06,
      breathe: 0.012,
      breatheSpeed: 0.12,
      drift: 0.4,
      phase: rng() * TAU,
      seed: rng() * 40,
    })
  }

  return glows
}

/**
 * 一片星云自己的节奏。
 *
 * 参数必须彼此错开：如果所有云用同一个呼吸周期，整片天穹会像一盏灯一样
 * 一起明灭，比静止更假。所以速度、相位、种子逐片手调，周期取 20~50 秒——
 * 盯十几秒能看出云在动，又不至于分散看盘的注意力。
 */
export interface NebulaMotion {
  /** 云气内部流动强度：0 是静止贴图，1 左右开始像真的气流 */
  flow: number
  /** 自转角速度（弧度/秒），正负控制方向 */
  spin: number
  /** 明暗呼吸角速度（弧度/秒） */
  pulse: number
  /** 直径呼吸幅度，0.045 即 ±4.5% */
  breathe: number
  /** 呼吸角速度（弧度/秒） */
  breatheSpeed: number
  /** 视空间漂移幅度（世界单位），叠在天球自转之上 */
  drift: number
  /** 初相位，错开每片云的节奏 */
  phase: number
  /** 流场取样偏移，避免所有云共用同一张「噪声脸」 */
  seed: number
}

export interface NebulaSeed extends NebulaMotion {
  id: string
  position: [number, number, number]
  scale: number
  color: string
  opacity: number
  rotation: number
  variant: 0 | 1 | 2
}

interface NebulaConfig extends NebulaMotion {
  azimuth: number
  elevation: number
  distance: number
  scale: number
  color: string
  opacity: number
  rotation: number
  variant: 0 | 1 | 2
}

/**
 * 星云层次：大瓣云团压在默认取景的深空条带里，外围再包几层远离视线的薄纱。
 * 位置全部手调，避免随机叠出一团糊在屏幕中央的紫色。
 */
const NEBULA_CONFIGS: readonly NebulaConfig[] = [
  {
    azimuth: -0.34,
    elevation: -0.2,
    distance: 118,
    scale: 52,
    color: '#6a4dff',
    opacity: 0.5,
    rotation: 0.5,
    variant: 0,
    flow: 1.05,
    spin: 0.011,
    pulse: 0.19,
    breathe: 0.045,
    breatheSpeed: 0.21,
    drift: 2.6,
    phase: 0.4,
    seed: 3.7,
  },
  {
    azimuth: 0.3,
    elevation: -0.28,
    distance: 124,
    scale: 44,
    color: '#2aa8ff',
    opacity: 0.44,
    rotation: 1.8,
    variant: 1,
    flow: 0.95,
    spin: -0.009,
    pulse: 0.23,
    breathe: 0.04,
    breatheSpeed: 0.17,
    drift: 2.1,
    phase: 2.3,
    seed: 9.1,
  },
  {
    azimuth: 0.02,
    elevation: -0.42,
    distance: 132,
    scale: 62,
    color: '#ff5f9e',
    opacity: 0.22,
    rotation: 2.4,
    variant: 2,
    flow: 0.8,
    spin: 0.007,
    pulse: 0.15,
    breathe: 0.055,
    breatheSpeed: 0.24,
    drift: 3.0,
    phase: 4.1,
    seed: 15.6,
  },
  {
    azimuth: 0.66,
    elevation: -0.08,
    distance: 122,
    scale: 36,
    color: '#ffb35c',
    opacity: 0.38,
    rotation: 0.9,
    variant: 2,
    flow: 0.9,
    spin: -0.013,
    pulse: 0.27,
    breathe: 0.035,
    breatheSpeed: 0.19,
    drift: 1.7,
    phase: 5.6,
    seed: 21.2,
  },
  {
    azimuth: -0.8,
    elevation: -0.14,
    distance: 126,
    scale: 46,
    color: '#3f6dff',
    opacity: 0.36,
    rotation: 2.9,
    variant: 1,
    flow: 0.85,
    spin: 0.009,
    pulse: 0.17,
    breathe: 0.042,
    breatheSpeed: 0.15,
    drift: 2.2,
    phase: 1.1,
    seed: 27.8,
  },
  {
    azimuth: 1.28,
    elevation: 0.16,
    distance: 128,
    scale: 54,
    color: '#8b63ff',
    opacity: 0.24,
    rotation: 1.3,
    variant: 0,
    flow: 0.7,
    spin: -0.006,
    pulse: 0.13,
    breathe: 0.03,
    breatheSpeed: 0.22,
    drift: 1.5,
    phase: 3.3,
    seed: 33.4,
  },
  {
    azimuth: -1.6,
    elevation: 0.22,
    distance: 132,
    scale: 50,
    color: '#1fd6ff',
    opacity: 0.2,
    rotation: 0.2,
    variant: 1,
    flow: 0.75,
    spin: 0.005,
    pulse: 0.21,
    breathe: 0.035,
    breatheSpeed: 0.16,
    drift: 1.4,
    phase: 5.0,
    seed: 39.9,
  },
  {
    azimuth: 2.25,
    elevation: -0.3,
    distance: 134,
    scale: 62,
    color: '#2b4bff',
    opacity: 0.16,
    rotation: 1.5,
    variant: 2,
    flow: 0.6,
    spin: -0.007,
    pulse: 0.11,
    breathe: 0.028,
    breatheSpeed: 0.25,
    drift: 1.8,
    phase: 2.7,
    seed: 44.3,
  },
  {
    azimuth: -2.5,
    elevation: -0.06,
    distance: 130,
    scale: 56,
    color: '#7a2bd6',
    opacity: 0.16,
    rotation: 2.2,
    variant: 0,
    flow: 0.65,
    spin: 0.006,
    pulse: 0.16,
    breathe: 0.032,
    breatheSpeed: 0.18,
    drift: 1.2,
    phase: 4.8,
    seed: 51.7,
  },
  {
    azimuth: 0.12,
    elevation: 0.34,
    distance: 126,
    scale: 40,
    color: '#ff7a3d',
    opacity: 0.14,
    rotation: 2.6,
    variant: 1,
    flow: 0.55,
    spin: -0.005,
    pulse: 0.12,
    breathe: 0.026,
    breatheSpeed: 0.2,
    drift: 1.1,
    phase: 0.9,
    seed: 58.2,
  },
]

export function createNebulaClouds(): NebulaSeed[] {
  return NEBULA_CONFIGS.map((cloud, index) => {
    const { azimuth, elevation, distance, ...seed } = cloud
    const direction = skyDirection(azimuth, elevation)
    return {
      id: `nebula-${index}`,
      position: [direction.x * distance, direction.y * distance, direction.z * distance],
      ...seed,
    }
  })
}

/**
 * 薄纱比大云团收着动：它们铺满整条银河，动得太欢会像一层抖动的雾。
 * 周期同样取 20~50 秒，只让银道面「活」起来，不抢星点的锐度。
 */
function veilMotion(rng: () => number): NebulaMotion {
  return {
    flow: 0.42 + rng() * 0.24,
    spin: (rng() - 0.5) * 0.012,
    pulse: 0.1 + rng() * 0.14,
    breathe: 0.018 + rng() * 0.018,
    breatheSpeed: 0.14 + rng() * 0.18,
    drift: 0.6 + rng() * 0.6,
    phase: rng() * TAU,
    seed: rng() * 48,
  }
}

/**
 * 银河的弥散辉光：沿银道大圆铺一圈大而淡的光斑。
 * 只靠星点，银河带看起来会像一撮撮沙粒；这层柔光把星点连成一条连续的乳白色亮带。
 */
export function createMilkyWayVeils(): NebulaSeed[] {
  const rng = createRandom(211)
  // 单独一支随机流：新加的运动参数不能把原来调好的位置序列挤乱
  const motion = createRandom(503)
  const count = 16
  const veils: NebulaSeed[] = []

  for (let index = 0; index < count; index += 1) {
    const along = (index / count) * TAU + 0.08
    const direction = bandDirection(along, (rng() - 0.5) * 0.04)
    const distance = 108 + rng() * 16
    const warm = Math.cos(along - GALACTIC_CENTER) > 0.25

    veils.push({
      id: `veil-${index}`,
      position: [direction.x * distance, direction.y * distance, direction.z * distance],
      scale: 38 + rng() * 20,
      color: warm ? '#ffd9b0' : '#a9c8ff',
      opacity: warm ? 0.16 : 0.11,
      rotation: rng() * Math.PI,
      variant: (index % 3) as 0 | 1 | 2,
      ...veilMotion(motion),
    })
  }

  // 默认取景那一段银道面额外叠亮：along 1.8~2.5 正对蜂巢上方，
  // 不加这一组的话，银河带会在画面里断开成几团星云。
  const focusRange = [1.71, 1.83, 1.95, 2.07, 2.19, 2.31, 2.43, 2.55]
  focusRange.forEach((along, index) => {
    const direction = bandDirection(along, (rng() - 0.5) * 0.03)
    const distance = 104 + rng() * 12
    const warm = Math.cos(along - 2.07) > 0.6

    veils.push({
      id: `veil-focus-${index}`,
      position: [direction.x * distance, direction.y * distance, direction.z * distance],
      scale: 46 + rng() * 18,
      color: warm ? '#ffe2bb' : '#c6dcff',
      opacity: warm ? 0.2 : 0.16,
      rotation: rng() * Math.PI,
      variant: (index % 3) as 0 | 1 | 2,
      ...veilMotion(motion),
    })
  })

  return veils
}
