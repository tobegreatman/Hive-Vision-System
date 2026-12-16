import { AdditiveBlending, ShaderMaterial } from 'three'
import type { Texture } from 'three'

/**
 * 星点的着色器材质。
 *
 * 换掉 PointsMaterial 的原因有三个：
 * 1. PointsMaterial 一整层只有一个 size，星点因此全都一样大 —— 真实星空的「惊艳」
 *    来自极少数亮星和一地暗星的反差，而不是均匀的沙粒。
 * 2. sizeAttenuation 关闭时 gl_PointSize 直接以设备像素计，2x 屏上星点会被腰斩一半，
 *    所以这里显式乘上 pixelRatio，让 size 始终按 CSS 像素解释。
 * 3. 闪烁必须逐颗独立：振幅 / 速度 / 相位都写进顶点属性，
 *    否则整片天穹只会像一盏灯那样一起明灭。
 */

/** 全站星点共用一条时间轴，一帧只写一次。 */
const clock = { value: 0 }

export function advanceStarClock(elapsed: number): void {
  clock.value = elapsed
}

const VERTEX_SHADER = /* glsl */ `
attribute vec3 aColor;
attribute float aSize;
attribute float aPhase;
/** x 为闪烁振幅，y 为闪烁速度 */
attribute vec2 aTwinkle;

uniform float uTime;
uniform float uPixelRatio;
uniform float uSizeScale;
uniform float uIntensity;

varying vec3 vColor;
varying float vShimmer;

void main() {
  vec4 mvPosition = modelViewMatrix * vec4( position, 1.0 );
  gl_Position = projectionMatrix * mvPosition;

  // 两个不同频率的正弦叠加，避免闪烁读成规律的呼吸灯
  float t = uTime * aTwinkle.y + aPhase;
  float shimmer = 1.0 + aTwinkle.x * ( sin( t ) * 0.62 + sin( t * 2.71 + aPhase * 1.7 ) * 0.38 );

  vColor = aColor * uIntensity;
  vShimmer = shimmer;

  gl_PointSize = aSize * uSizeScale * uPixelRatio * ( 0.9 + 0.1 * shimmer );
}
`

const FRAGMENT_SHADER = /* glsl */ `
uniform sampler2D uMap;
uniform float uOpacity;

varying vec3 vColor;
varying float vShimmer;

void main() {
  vec4 texel = texture2D( uMap, gl_PointCoord );
  if ( texel.a < 0.01 ) discard;

  gl_FragColor = vec4( vColor * texel.rgb * vShimmer, texel.a * uOpacity );
  #include <colorspace_fragment>
}
`

export interface StarMaterialOptions {
  map: Texture
  /** 统一缩放每颗星的像素尺寸 */
  sizeScale?: number
  /** 顶点色整体亮度倍率 */
  intensity?: number
  opacity?: number
}

/** 渲染器的 dpr 被限制在 [1, 2]，这里取同一上限，避免高 dpr 机器上星点过大。 */
const pixelRatio = Math.min(typeof window === 'undefined' ? 1 : window.devicePixelRatio || 1, 2)

export function createStarMaterial(options: StarMaterialOptions): ShaderMaterial {
  const { map, sizeScale = 1, intensity = 1, opacity = 1 } = options

  return new ShaderMaterial({
    uniforms: {
      uMap: { value: map },
      uTime: clock,
      uPixelRatio: { value: pixelRatio },
      uSizeScale: { value: sizeScale },
      uIntensity: { value: intensity },
      uOpacity: { value: opacity },
    },
    vertexShader: VERTEX_SHADER,
    fragmentShader: FRAGMENT_SHADER,
    transparent: true,
    depthWrite: false,
    blending: AdditiveBlending,
  })
}

/**
 * 主角星：星芒在片元里现算，不用贴图。
 *
 * 贴图方案在缩小采样时会整根消失 —— 256px 图上 2px 宽的射线，
 * 压到 20px 的精灵上只剩 0.15px，mipmap 一平均就没了。
 * 这里用归一化的点内坐标算十字与斜向射线，任何尺寸都保持一根清晰的细线。
 */
const HERO_FRAGMENT_SHADER = /* glsl */ `
uniform float uOpacity;

varying vec3 vColor;
varying float vShimmer;

void main() {
  // 点内坐标：中心 0，边缘 1
  vec2 p = gl_PointCoord * 2.0 - 1.0;
  float r2 = dot( p, p );

  float core = exp( -r2 * 52.0 ) * 1.6;
  float halo = exp( -r2 * 4.0 ) * 0.22;

  // 十字射线：横向衰减系数决定射线「多细」。
  // 14 对应 30px 精灵上约 1.5px 的线宽；更大的值会把射线细到采样不到。
  // 变量不能叫 cross —— 那是 GLSL 内置函数，部分驱动会直接编译失败。
  float spikes = exp( -abs( p.y ) * 14.0 ) * exp( -abs( p.x ) * 1.9 )
               + exp( -abs( p.x ) * 14.0 ) * exp( -abs( p.y ) * 1.9 );

  // 斜向短芒：旋转 45°，更细更短
  vec2 q = vec2( p.x + p.y, p.x - p.y ) * 0.7071;
  float diagonal = ( exp( -abs( q.y ) * 22.0 ) * exp( -abs( q.x ) * 3.6 )
                   + exp( -abs( q.x ) * 22.0 ) * exp( -abs( q.y ) * 3.6 ) ) * 0.35;

  float intensity = core + halo + spikes * 0.85 + diagonal;

  gl_FragColor = vec4( vColor * intensity * vShimmer, intensity * uOpacity );
  #include <colorspace_fragment>
}
`

export interface HeroStarMaterialOptions {
  sizeScale?: number
  intensity?: number
  opacity?: number
}

export function createHeroStarMaterial(options: HeroStarMaterialOptions = {}): ShaderMaterial {
  const { sizeScale = 1, intensity = 1, opacity = 1 } = options

  return new ShaderMaterial({
    uniforms: {
      uTime: clock,
      uPixelRatio: { value: pixelRatio },
      uSizeScale: { value: sizeScale },
      uIntensity: { value: intensity },
      uOpacity: { value: opacity },
    },
    vertexShader: VERTEX_SHADER,
    fragmentShader: HERO_FRAGMENT_SHADER,
    transparent: true,
    depthWrite: false,
    blending: AdditiveBlending,
  })
}
