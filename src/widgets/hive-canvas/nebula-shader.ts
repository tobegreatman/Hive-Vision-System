import {
  AdditiveBlending,
  Color,
  DataTexture,
  LinearFilter,
  RepeatWrapping,
  SpriteMaterial,
} from 'three'
import type { Texture } from 'three'

import type { NebulaMotion } from './star-map'
import { createRandom } from './star-map'

/**
 * 会翻涌的星云材质。
 *
 * 星云的轮廓还是原来那张手绘贴图（构图是调过的，不能推翻），
 * 但采样坐标会被一层缓慢滚动的噪声推开，明暗再由另一层噪声调制：
 * 同一张图因此会自己拉丝、变薄、鼓起，而不是一块贴在夜空上的彩纸。
 *
 * 噪声预先烘焙成一张四通道的无缝贴图，片元里只做三次纹理采样。
 * 天穹上有三十多片云，直接在着色器里现算 fbm 会把填充率吃掉一大截。
 */

/** 所有星云材质共用的时间：一帧只写一次，三十多个材质同时生效。 */
const clock = { value: 0 }

export function advanceNebulaClock(elapsed: number): void {
  clock.value = elapsed
}

const NOISE_SIZE = 128
const LATTICE_SIZE = 8

function createLattice(seed: number): Float32Array {
  const rng = createRandom(seed)
  const lattice = new Float32Array(LATTICE_SIZE * LATTICE_SIZE)
  for (let index = 0; index < lattice.length; index += 1) lattice[index] = rng()
  return lattice
}

/** 双线性 + smoothstep 的格点噪声；坐标按 LATTICE_SIZE 回绕，贴图才能无缝平铺。 */
function sampleLattice(lattice: Float32Array, x: number, y: number): number {
  const x0 = Math.floor(x)
  const y0 = Math.floor(y)
  const fx = x - x0
  const fy = y - y0
  const sx = fx * fx * (3 - 2 * fx)
  const sy = fy * fy * (3 - 2 * fy)

  const ix0 = ((x0 % LATTICE_SIZE) + LATTICE_SIZE) % LATTICE_SIZE
  const iy0 = ((y0 % LATTICE_SIZE) + LATTICE_SIZE) % LATTICE_SIZE
  const ix1 = (ix0 + 1) % LATTICE_SIZE
  const iy1 = (iy0 + 1) % LATTICE_SIZE

  const topRow = iy0 * LATTICE_SIZE
  const bottomRow = iy1 * LATTICE_SIZE

  const v00 = lattice[topRow + ix0] ?? 0
  const v10 = lattice[topRow + ix1] ?? 0
  const v01 = lattice[bottomRow + ix0] ?? 0
  const v11 = lattice[bottomRow + ix1] ?? 0

  const top = v00 + (v10 - v00) * sx
  const bottom = v01 + (v11 - v01) * sx
  return top + (bottom - top) * sy
}

function fbm(lattice: Float32Array, x: number, y: number, octaves: number): number {
  let amplitude = 0.5
  let frequency = 1
  let sum = 0
  let norm = 0

  for (let octave = 0; octave < octaves; octave += 1) {
    sum += amplitude * sampleLattice(lattice, x * frequency, y * frequency)
    norm += amplitude
    amplitude *= 0.5
    frequency *= 2
  }

  return sum / norm
}

let flowNoise: DataTexture | null = null

/**
 * 四通道流场：
 * R/G 是两套独立的低频噪声，用来把采样坐标往不同方向推；
 * B 是中等频率的翻涌层，负责云体的明暗呼吸；
 * A 是脊状噪声的三次方，只留下细而亮的丝缕。
 */
function flowNoiseTexture(): DataTexture {
  if (flowNoise) return flowNoise

  const warpX = createLattice(0x1f3d5b)
  const warpY = createLattice(0x6a2c91)
  const churn = createLattice(0x2b7e4f)
  const vein = createLattice(0x93c1a7)

  const data = new Uint8Array(NOISE_SIZE * NOISE_SIZE * 4)

  for (let y = 0; y < NOISE_SIZE; y += 1) {
    for (let x = 0; x < NOISE_SIZE; x += 1) {
      const u = (x / NOISE_SIZE) * LATTICE_SIZE
      const v = (y / NOISE_SIZE) * LATTICE_SIZE
      const offset = (y * NOISE_SIZE + x) * 4

      data[offset] = Math.round(fbm(warpX, u, v, 4) * 255)
      data[offset + 1] = Math.round(fbm(warpY, u, v, 4) * 255)
      data[offset + 2] = Math.round(fbm(churn, u, v, 3) * 255)

      const ridge = 1 - Math.abs(fbm(vein, u, v, 4) * 2 - 1)
      data[offset + 3] = Math.round(ridge ** 3 * 255)
    }
  }

  const texture = new DataTexture(data, NOISE_SIZE, NOISE_SIZE)
  texture.wrapS = RepeatWrapping
  texture.wrapT = RepeatWrapping
  texture.minFilter = LinearFilter
  texture.magFilter = LinearFilter
  texture.generateMipmaps = false
  texture.needsUpdate = true

  flowNoise = texture
  return texture
}

/** 自定义着色器是直接改 three 内置的 sprite 着色器，替换失败说明版本变了，得早点报出来。 */
function inject(source: string, search: string, replacement: string): string {
  if (!source.includes(search)) {
    console.warn('[nebula] sprite 着色器注入失败，three 的内置着色器可能已改动：', search)
    return source
  }
  return source.replace(search, replacement)
}

const VERTEX_UNIFORMS = /* glsl */ `
uniform float uTime;
uniform float uPhase;
uniform float uBreathe;
uniform float uBreatheSpeed;
uniform float uDrift;
`

const FRAGMENT_UNIFORMS = /* glsl */ `
uniform sampler2D uFlowNoise;
uniform float uTime;
uniform float uSeed;
uniform float uFlow;
uniform vec3 uTint;
`

/** 云团整体缓慢胀缩，让边缘不是死的。 */
const SPRITE_SCALE_HEAD =
  'vec2 alignedPosition = ( position.xy - ( center - vec2( 0.5 ) ) ) * scale'
const SPRITE_SCALE = `${SPRITE_SCALE_HEAD};`
const SPRITE_SCALE_BREATHE = `${SPRITE_SCALE_HEAD}
			* ( 1.0 + uBreathe * sin( uTime * uBreatheSpeed + uPhase ) );`

/** 视空间漂移：两片云永远不会同时走到同一个位置，天空就不会像一张匀速转动的贴图。 */
const SPRITE_PROJECT = 'gl_Position = projectionMatrix * mvPosition;'
const SPRITE_PROJECT_DRIFT = `mvPosition.xy += vec2(
				sin( uTime * 0.043 + uPhase ),
				cos( uTime * 0.037 + uPhase * 1.7 )
			) * uDrift;
			${SPRITE_PROJECT}`

/**
 * 采样被流场推歪的贴图，再用另一层噪声把云体压薄 / 鼓起。
 * 两层噪声的速度不同，云才会「内部翻涌」而不是整块平移。
 */
const MAP_FRAGMENT = /* glsl */ `
vec2 nebulaP = vMapUv - 0.5;
vec2 nebulaSeed = vec2( uSeed * 0.317, uSeed * 0.719 );
vec2 nebulaWarp = texture2D( uFlowNoise, nebulaP * 0.9 + nebulaSeed + vec2( uTime * 0.02, uTime * -0.015 ) ).rg - 0.5;

vec4 sampledDiffuseColor = texture2D( map, vMapUv + nebulaWarp * uFlow * 0.16 );

// 明暗对比要下得重：星云整体很淡，只有把云体压薄、把丝缕挑亮，
// 肉眼才看得出气在流动。均值仍维持在 1 附近，不至于把夜空整体提亮。
float nebulaChurn = texture2D( uFlowNoise, nebulaP * 1.45 - nebulaSeed + vec2( uTime * -0.017, uTime * 0.021 ) + nebulaWarp * 0.4 ).b;
float nebulaVeins = texture2D( uFlowNoise, nebulaP * 2.3 + nebulaWarp * 1.1 + vec2( uTime * 0.014, uTime * 0.009 ) ).a;

float nebulaBody = smoothstep( 0.14, 0.86, nebulaChurn );
float nebulaFilament = smoothstep( 0.48, 0.96, nebulaVeins );

sampledDiffuseColor.a *= mix( 0.62, 1.5, nebulaBody ) * ( 0.82 + 0.9 * nebulaFilament );
sampledDiffuseColor.rgb += uTint * nebulaFilament * uFlow * 0.45;

diffuseColor *= sampledDiffuseColor;
`

export interface NebulaMaterialOptions {
  /** 星云轮廓贴图（手绘的那张，只提供形状） */
  map: Texture
  color: string
  opacity: number
  rotation: number
  motion: NebulaMotion
}

/**
 * 生成一片会呼吸的星云材质。
 * 自转与明暗呼吸由 JS 每帧写入（SpriteMaterial 自带这两个 uniform，不必改着色器）；
 * 内部流动、胀缩、漂移交给着色器，材质只持有 uniform。
 */
export function createNebulaMaterial(options: NebulaMaterialOptions): SpriteMaterial {
  const { map, color, opacity, rotation, motion } = options

  const material = new SpriteMaterial({
    map,
    color,
    opacity,
    rotation,
    transparent: true,
    depthWrite: false,
    blending: AdditiveBlending,
  })

  const uniforms = {
    uFlowNoise: { value: flowNoiseTexture() },
    uTime: clock,
    uSeed: { value: motion.seed },
    uFlow: { value: motion.flow },
    uTint: { value: new Color(color).lerp(new Color('#ffffff'), 0.55) },
    uPhase: { value: motion.phase },
    uBreathe: { value: motion.breathe },
    uBreatheSpeed: { value: motion.breatheSpeed },
    uDrift: { value: motion.drift },
  }

  material.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, uniforms)

    let vertex = shader.vertexShader
    vertex = inject(vertex, '#include <common>', `#include <common>\n${VERTEX_UNIFORMS}`)
    vertex = inject(vertex, SPRITE_SCALE, SPRITE_SCALE_BREATHE)
    vertex = inject(vertex, SPRITE_PROJECT, SPRITE_PROJECT_DRIFT)
    shader.vertexShader = vertex

    let fragment = shader.fragmentShader
    fragment = inject(fragment, '#include <common>', `#include <common>\n${FRAGMENT_UNIFORMS}`)
    fragment = inject(fragment, '#include <map_fragment>', MAP_FRAGMENT)
    shader.fragmentShader = fragment
  }

  // 所有星云共用一份编译结果；每片云的差异都在 uniform 里，不必各编译一次。
  material.customProgramCacheKey = () => 'hive-nebula-flow'

  return material
}
