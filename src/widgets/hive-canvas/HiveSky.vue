<script setup lang="ts">
import type { Object3D } from 'three'
import { useLoop, useTresContext } from '@tresjs/core'
import { AdditiveBlending, Raycaster, Sphere, SpriteMaterial, Vector2, Vector3 } from 'three'
import { onMounted, onUnmounted, ref } from 'vue'

import {
  meteorTailTexture,
  nebulaGlowTexture,
  radialGlowTexture,
  ringGlowTexture,
  starDotTexture,
  starPinTexture,
} from '@/shared/lib/three/glow-textures'

import {
  BEACON_RADIUS,
  createBandHazeGlow,
  createBeaconField,
  createClusterField,
  createHeroStars,
  createMilkyWayVeils,
  createNebulaClouds,
  createStarLayer,
  skyDirection,
} from './star-map'
import type { NebulaSeed } from './star-map'
import { advanceNebulaClock, createNebulaMaterial } from './nebula-shader'
import { advanceStarClock, createHeroStarMaterial, createStarMaterial } from './star-points'

/**
 * 天穹分五层：星云（最远）→ 银河底光 → 均匀星野 → 银河带与星团 → 亮星与主角星。
 * 整片天穹锁定在相机位置上：拖拽旋转蜂巢时只有盘面在转，星空保持不动；
 * 各层再按不同幅度跟随鼠标做视差，鼠标越靠近，星图越像一张被照亮的实体星盘。
 */

/**
 * 默认取景的相机俯角约 26°。天穹锁定到相机后，星空不再被俯角「托高」，
 * 银道面与最亮的几片星云会沉到画面下半部、被蜂巢台面挡住；
 * 这里把整片星空绕相机的右向轴抬回这个角度，恢复默认取景时的构图。
 */
const SKY_PITCH = 0.45

/** 均匀星野：铺满整个天球，负责基础密度 */
const fieldGeometry = createStarLayer({
  seed: 7,
  count: 8200,
  minBrightness: 0.24,
  maxBrightness: 0.82,
  minDistance: 58,
  maxDistance: 98,
  minSize: 1.5,
  maxSize: 5.4,
  sizeCurve: 4.2,
})

/**
 * 银河光晕：宽而暗的一层，让银道面像一条弥散的亮带而不是一条细线。
 * 点云看着多，但相机只截到天球的一小块，实际进画面的只有十分之一左右。
 */
const bandHazeGeometry = createStarLayer({
  seed: 19,
  count: 9200,
  minBrightness: 0.16,
  maxBrightness: 0.58,
  minDistance: 78,
  maxDistance: 112,
  bandSpread: 0.26,
  minSize: 1.3,
  maxSize: 4,
  sizeCurve: 4.2,
})

/** 银河核心：窄而亮，并让出一条尘带 */
const bandCoreGeometry = createStarLayer({
  seed: 31,
  count: 4800,
  minBrightness: 0.42,
  maxBrightness: 1,
  minDistance: 66,
  maxDistance: 104,
  bandSpread: 0.09,
  dustLane: true,
  minSize: 1.5,
  maxSize: 6,
  sizeCurve: 4.4,
})

/** 银河带上的疏散星团 */
const clusterField = createClusterField()

/** 亮星：拉开星野的前后层次 */
const beaconGeometry = createBeaconField()

/** 主角星：带星芒的极少数亮星，给整片天穹一个视觉落点 */
const heroField = createHeroStars()

const nebulaClouds = createNebulaClouds()
const milkyWayVeils = createMilkyWayVeils()
const bandHazeGlows = createBandHazeGlow()

const nebulaTextures = {
  0: nebulaGlowTexture(0),
  1: nebulaGlowTexture(1),
  2: nebulaGlowTexture(2),
}

interface NebulaBillboard extends NebulaSeed {
  material: SpriteMaterial
}

/**
 * 星云不再是「一张贴图摆在那里」：每片云有自己的材质，
 * 内部气流在着色器里翻涌，自转和明暗呼吸在每一帧写入。
 */
function createBillboards(seeds: readonly NebulaSeed[]): NebulaBillboard[] {
  return seeds.map((seed) => ({
    ...seed,
    material: createNebulaMaterial({
      map: nebulaTextures[seed.variant],
      color: seed.color,
      opacity: seed.opacity,
      rotation: seed.rotation,
      motion: seed,
    }),
  }))
}

const nebulaBillboards = createBillboards(nebulaClouds)
const veilBillboards = createBillboards([...milkyWayVeils, ...bandHazeGlows])
/** 逐帧需要推进的全部云片：大星云 + 银河薄纱 + 银河底光 */
const flowingClouds = [...nebulaBillboards, ...veilBillboards]

/**
 * 星点材质换成自定义着色器后，每颗星都能有自己的尺寸与闪烁节奏。
 * 小尺寸层亮核要实（dot），中尺寸层边缘要柔（pin），
 * 主角星的星芒不靠贴图，直接在片元里现算，缩到多小都不会断线。
 */
const fieldMaterial = createStarMaterial({ map: starDotTexture(), opacity: 0.95, intensity: 1.12 })
const bandHazeMaterial = createStarMaterial({
  map: starDotTexture(),
  opacity: 0.62,
  intensity: 1.05,
})
const bandCoreMaterial = createStarMaterial({ map: starDotTexture(), opacity: 1, intensity: 1.1 })
const clusterMaterial = createStarMaterial({ map: starPinTexture(), opacity: 1 })
const beaconMaterial = createStarMaterial({ map: starPinTexture(), opacity: 1 })
const heroMaterial = createHeroStarMaterial({ opacity: 1 })

const glowTexture = radialGlowTexture()
const ringTexture = ringGlowTexture()

/** 每条星团外再罩一团柔光，星团才像被星云包住，而不是一撮噪点 */
const clusterGlows = clusterField.centers.map((center, index) => {
  const cool = index % 2 === 0
  return {
    id: `cluster-glow-${index}`,
    position: [center.x * 72, center.y * 72, center.z * 72] as [number, number, number],
    scale: cool ? 11 : 9,
    color: cool ? '#a8d7ff' : '#ffd9a3',
    opacity: cool ? 0.1 : 0.08,
  }
})

/** 主角星的外圈柔光：星芒负责「锐」，这层负责「晕」。
 *  world unit 换算成屏幕像素约 1:14（距离 90、fov 40），
 *  所以这里的 scale 必须按「想要多少像素」反推，不能再按点尺寸直接套。 */
const heroHalos = heroField.halos.map((hero, index) => ({
  id: `hero-halo-${index}`,
  position: [hero.position.x, hero.position.y, hero.position.z] as [number, number, number],
  scale: hero.size * 0.16,
  color: `#${hero.color.getHexString()}`,
  opacity: 0.22,
}))

const rippleMaterialA = new SpriteMaterial({
  map: ringTexture,
  color: '#9fe8ff',
  transparent: true,
  opacity: 0,
  depthWrite: false,
  blending: AdditiveBlending,
})
const rippleMaterialB = rippleMaterialA.clone()
const rippleMaterialC = rippleMaterialA.clone()
const rippleMaterials = [rippleMaterialA, rippleMaterialB, rippleMaterialC]

/** 流星尾迹材质：自带贴图会被 Sprite 拉长成一根丝 */
const meteorTexture = meteorTailTexture()
const meteorMaterials = [0, 1].map(
  () =>
    new SpriteMaterial({
      map: meteorTexture,
      color: '#dceaff',
      transparent: true,
      opacity: 0,
      depthWrite: false,
      blending: AdditiveBlending,
    }),
)

interface Meteor {
  active: boolean
  age: number
  life: number
  origin: Vector3
  direction: Vector3
  speed: number
  length: number
}

const meteors: Meteor[] = [0, 1].map(() => ({
  active: false,
  age: 0,
  life: 1,
  origin: new Vector3(),
  direction: new Vector3(),
  speed: 1,
  length: 1,
}))

const RIPPLE_LIFE = 1.15
/** 流星很贵的注意力：十几秒到几十秒才来一颗，才像真的碰上 */
let nextMeteorAt = 7

const reducedMotion =
  typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches

const { camera, renderer } = useTresContext()

const skyRoot = ref<Object3D | null>(null)
const nebulaGroup = ref<Object3D | null>(null)
const bandGroup = ref<Object3D | null>(null)
const nearGroup = ref<Object3D | null>(null)
const rippleA = ref<Object3D | null>(null)
const rippleB = ref<Object3D | null>(null)
const rippleC = ref<Object3D | null>(null)
const meteorA = ref<Object3D | null>(null)
const meteorB = ref<Object3D | null>(null)
const rippleSprites = [rippleA, rippleB, rippleC]
const meteorSprites = [meteorA, meteorB]

interface Ripple {
  active: boolean
  age: number
  /** 已经换算到亮星层局部空间的落点 */
  position: Vector3
}

const ripples: Ripple[] = [
  { active: false, age: 0, position: new Vector3() },
  { active: false, age: 0, position: new Vector3() },
  { active: false, age: 0, position: new Vector3() },
]

const raycaster = new Raycaster()
const pointerNdc = new Vector2()
const skySphere = new Sphere(new Vector3(0, 0, 0), BEACON_RADIUS)
const skyHitPoint = new Vector3()
const localPoint = new Vector3(BEACON_RADIUS, 0, 0)

let canvas: HTMLCanvasElement | null = null
let pointerInside = false
let pointerActive = false
let pointerX = 0
let pointerY = 0
let parallaxX = 0
let parallaxY = 0
let downX = 0
let downY = 0
let downAt = 0

/**
 * 把屏幕坐标投到天球上，再换算到「亮星层」的局部空间。
 * 必须用球面交点而不是射线方向：相机不在天球中心，
 * 直接归一化方向会让涟漪相对星点偏移几十像素。
 */
function syncPointerDirection(): void {
  const cam = camera.activeCamera.value
  const near = nearGroup.value
  if (!cam || !near) return

  pointerNdc.set(pointerX, pointerY)
  raycaster.setFromCamera(pointerNdc, cam)

  // 天幕跟着相机走，天球中心必须同步到相机位置，否则涟漪会落错地方
  cam.getWorldPosition(skySphere.center)
  const hit = raycaster.ray.intersectSphere(skySphere, skyHitPoint)
  if (!hit) return

  localPoint.copy(skyHitPoint)
  near.worldToLocal(localPoint)
}

/**
 * 判断鼠标是否落在「天幕」而不是蜂巢台面上：
 * 从相机发射线，打在 y=0 平面上的落点若在台面半径内，就交给蜂巢自己处理。
 * 不能再用「方向朝上」判断——相机俯视时，画面里的深空几乎都在地平线以下。
 */
function updatePointerActive(): void {
  if (!pointerInside) {
    pointerActive = false
    return
  }

  const ray = raycaster.ray
  if (ray.direction.y < -1e-4) {
    const distance = -ray.origin.y / ray.direction.y
    if (distance > 0) {
      const x = ray.origin.x + ray.direction.x * distance
      const z = ray.origin.z + ray.direction.z * distance
      pointerActive = Math.hypot(x, z) > 10
      return
    }
  }
  pointerActive = true
}

function readPointer(event: PointerEvent): void {
  if (!canvas) return
  const rect = canvas.getBoundingClientRect()
  if (rect.width === 0 || rect.height === 0) return

  pointerX = ((event.clientX - rect.left) / rect.width) * 2 - 1
  pointerY = -(((event.clientY - rect.top) / rect.height) * 2 - 1)
  pointerInside = true
  syncPointerDirection()
  updatePointerActive()
}

function onPointerMove(event: PointerEvent): void {
  readPointer(event)
}

function onPointerDown(event: PointerEvent): void {
  readPointer(event)
  downX = event.clientX
  downY = event.clientY
  downAt = performance.now()
}

function onPointerUp(event: PointerEvent): void {
  readPointer(event)
  // 区分点击和拖拽旋转：拖过 6px 或按太久都不算一次「点天幕」
  const moved = Math.hypot(event.clientX - downX, event.clientY - downY)
  if (moved > 6 || performance.now() - downAt > 700) return
  spawnRipple()
}

function onPointerLeave(): void {
  pointerInside = false
  pointerActive = false
}

/** 点击涟漪：从天幕上的一点向外扩散一圈光环 */
function spawnRipple(): void {
  if (!pointerActive) return
  const ripple = ripples.find((candidate) => !candidate.active)
  if (!ripple) return

  ripple.active = true
  ripple.age = 0
  ripple.position.copy(localPoint)
}

function updateRipples(delta: number): void {
  // 点击涟漪：从天幕上的一点向外扩散一圈光环
  for (let index = 0; index < ripples.length; index += 1) {
    const ripple = ripples[index]
    const sprite = rippleSprites[index]?.value
    const material = rippleMaterials[index]
    if (!ripple || !sprite || !material || !ripple.active) continue

    ripple.age += delta
    const progress = ripple.age / RIPPLE_LIFE
    if (progress >= 1) {
      ripple.active = false
      sprite.visible = false
      material.opacity = 0
      continue
    }

    const eased = 1 - (1 - progress) ** 2
    sprite.visible = true
    sprite.position.copy(ripple.position)
    const scale = 2.5 + eased * 22
    sprite.scale.set(scale, scale, 1)
    material.opacity = (1 - progress) ** 1.6
    material.rotation = progress * 1.2
  }
}

/**
 * 流星：从天球上随机一点沿切向划过。
 *
 * Sprite 永远面向相机，但它自己不会跟着飞行方向转，
 * 所以每帧把速度向量换算到相机空间、取屏幕平面的角度写进 material.rotation，
 * 尾迹才会拖在身后而不是横着飘。
 */
function spawnMeteor(): void {
  const slot = meteors.find((meteor) => !meteor.active)
  if (!slot) return

  const azimuth = (Math.random() - 0.5) * 2.1
  // 只在地平线下方那一窄条里划：更低的高度会被蜂巢台面挡住，
  // 流星从台面背后飞出来不会有惊喜，只会像一道划痕
  const elevation = -0.26 + Math.random() * 0.15
  const origin = skyDirection(azimuth, elevation).multiplyScalar(84 + Math.random() * 6)

  const tangent = new Vector3().crossVectors(origin, new Vector3(0, 1, 0)).normalize()
  if (tangent.lengthSq() < 0.01) tangent.set(1, 0, 0)
  const vertical = new Vector3().crossVectors(tangent, origin).normalize()

  const direction = tangent
    .multiplyScalar(Math.random() < 0.5 ? -1 : 1)
    .addScaledVector(vertical, -0.15 - Math.random() * 0.35)
    .normalize()

  slot.active = true
  slot.age = 0
  slot.life = 0.9 + Math.random() * 0.5
  slot.origin.copy(origin)
  slot.direction.copy(direction)
  slot.speed = 26 + Math.random() * 16
  slot.length = 14 + Math.random() * 12
}

function updateMeteors(elapsed: number, delta: number): void {
  if (reducedMotion) return

  if (elapsed > nextMeteorAt) {
    spawnMeteor()
    nextMeteorAt = elapsed + 12 + Math.random() * 20
  }

  const cam = camera.activeCamera.value
  const inverse = cam ? cam.quaternion.clone().invert() : null

  for (let index = 0; index < meteors.length; index += 1) {
    const meteor = meteors[index]
    const sprite = meteorSprites[index]?.value
    const material = meteorMaterials[index]
    if (!meteor || !sprite || !material) continue

    if (!meteor.active) {
      material.opacity = 0
      sprite.visible = false
      continue
    }

    meteor.age += delta
    const progress = meteor.age / meteor.life
    if (progress >= 1) {
      meteor.active = false
      material.opacity = 0
      sprite.visible = false
      continue
    }

    const traveled = meteor.speed * meteor.age
    sprite.visible = true
    sprite.position.copy(meteor.origin).addScaledVector(meteor.direction, traveled)

    if (inverse) {
      const cameraSpace = meteor.direction.clone().applyQuaternion(inverse)
      material.rotation = Math.atan2(cameraSpace.y, cameraSpace.x)
    }

    sprite.scale.set(meteor.length, Math.max(0.32, meteor.length * 0.03), 1)
    // 头尾各留一段淡入淡出，流星才不会凭空出现、凭空消失
    const fade = Math.min(1, progress / 0.18) * (1 - progress / 1) ** 0.7
    material.opacity = fade * 0.85
  }
}

const { onBeforeRender } = useLoop()
onBeforeRender(({ delta, elapsed }) => {
  const root = skyRoot.value
  const cam = camera.activeCamera.value
  if (root && cam) {
    // 天幕锁在相机的世界位置与朝向上：OrbitControls 旋转盘面时星空不动，
    // 相机位置与朝向变化不再带着整片星野一起转。
    cam.getWorldPosition(root.position)
    cam.getWorldQuaternion(root.quaternion)
    // 把星空整体抬高默认俯角，银道面与亮星云回到画面上半部
    root.rotateX(SKY_PITCH)
    // 锁定之后再叠加自身极缓慢的自转，保留深空的「活」感
    if (!reducedMotion) root.rotateY(elapsed * 0.0045)
  }

  // 视差：远层几乎不动，近层跟得多；鼠标离开后缓慢归位
  const ease = 1 - Math.exp(-delta * 3.6)
  const targetX = pointerInside && !reducedMotion ? pointerX : 0
  const targetY = pointerInside && !reducedMotion ? pointerY : 0
  parallaxX += (targetX - parallaxX) * ease
  parallaxY += (targetY - parallaxY) * ease

  const nebula = nebulaGroup.value
  if (nebula) {
    nebula.rotation.y = -parallaxX * 0.014
    nebula.rotation.x = parallaxY * 0.009
  }
  const band = bandGroup.value
  if (band) {
    band.rotation.y = -parallaxX * 0.03
    band.rotation.x = parallaxY * 0.02
  }
  const near = nearGroup.value
  if (near) {
    near.rotation.y = -parallaxX * 0.055
    near.rotation.x = parallaxY * 0.038
  }

  // 星云各自的节奏：自转 + 明暗呼吸，相位逐片错开，
  // 整片天穹就不会像一盏灯那样一起明灭
  if (!reducedMotion) {
    advanceNebulaClock(elapsed)
    advanceStarClock(elapsed)
    for (const cloud of flowingClouds) {
      cloud.material.rotation = cloud.rotation + elapsed * cloud.spin
      cloud.material.opacity =
        cloud.opacity * (0.88 + 0.12 * Math.sin(elapsed * cloud.pulse + cloud.phase))
    }
  }

  if (pointerInside) {
    syncPointerDirection()
    updatePointerActive()
  } else {
    pointerActive = false
  }

  updateRipples(delta)
  updateMeteors(elapsed, delta)

  // 呼吸：整体亮度极缓慢起伏，星空才不像一张静止的贴图
  fieldMaterial.uniforms.uOpacity!.value = 0.82 + Math.sin(elapsed * 0.5) * 0.06
  beaconMaterial.uniforms.uOpacity!.value = 0.78 + Math.sin(elapsed * 1.2 + 1.1) * 0.18
})

onMounted(() => {
  canvas = renderer.instance?.domElement ?? null
  if (!canvas) return
  canvas.addEventListener('pointermove', onPointerMove, { passive: true })
  canvas.addEventListener('pointerdown', onPointerDown, { passive: true })
  canvas.addEventListener('pointerup', onPointerUp, { passive: true })
  canvas.addEventListener('pointerleave', onPointerLeave)
  canvas.addEventListener('pointercancel', onPointerLeave)
})

onUnmounted(() => {
  if (canvas) {
    canvas.removeEventListener('pointermove', onPointerMove)
    canvas.removeEventListener('pointerdown', onPointerDown)
    canvas.removeEventListener('pointerup', onPointerUp)
    canvas.removeEventListener('pointerleave', onPointerLeave)
    canvas.removeEventListener('pointercancel', onPointerLeave)
    canvas = null
  }

  for (const cloud of flowingClouds) cloud.material.dispose()

  fieldGeometry.dispose()
  bandHazeGeometry.dispose()
  bandCoreGeometry.dispose()
  clusterField.geometry.dispose()
  beaconGeometry.dispose()
  heroField.geometry.dispose()

  fieldMaterial.dispose()
  bandHazeMaterial.dispose()
  bandCoreMaterial.dispose()
  clusterMaterial.dispose()
  beaconMaterial.dispose()
  heroMaterial.dispose()

  rippleMaterials.forEach((material) => material.dispose())
  meteorMaterials.forEach((material) => material.dispose())
})
</script>

<template>
  <TresGroup ref="skyRoot">
    <!-- 星云层：最远、视差最小，负责撑开深空的色彩与纵深 -->
    <TresGroup ref="nebulaGroup">
      <TresSprite
        v-for="cloud in nebulaBillboards"
        :key="cloud.id"
        :position="cloud.position"
        :scale="[cloud.scale, cloud.scale, 1]"
        :material="cloud.material"
      />
    </TresGroup>

    <!-- 银河带：底光 + 宽光晕 + 窄核心 + 星团，叠成有厚度的星群 -->
    <TresGroup ref="bandGroup">
      <!-- 银河底光：一层极大极淡的连续光斑，把离散的星点托成一条亮带 -->
      <TresSprite
        v-for="veil in veilBillboards"
        :key="veil.id"
        :position="veil.position"
        :scale="[veil.scale, veil.scale, 1]"
        :material="veil.material"
      />

      <TresPoints :geometry="fieldGeometry" :material="fieldMaterial" />
      <TresPoints :geometry="bandHazeGeometry" :material="bandHazeMaterial" />
      <TresPoints :geometry="bandCoreGeometry" :material="bandCoreMaterial" />
      <TresPoints :geometry="clusterField.geometry" :material="clusterMaterial" />

      <TresSprite
        v-for="glow in clusterGlows"
        :key="glow.id"
        :position="glow.position"
        :scale="[glow.scale, glow.scale, 1]"
      >
        <TresSpriteMaterial
          :map="glowTexture"
          :color="glow.color"
          :opacity="glow.opacity"
          :transparent="true"
          :depth-write="false"
          :blending="AdditiveBlending"
        />
      </TresSprite>
    </TresGroup>

    <!-- 亮星层：主角星、亮星、点击涟漪与流星都挂在这里 -->
    <TresGroup ref="nearGroup">
      <TresPoints :geometry="beaconGeometry" :material="beaconMaterial" />
      <TresPoints :geometry="heroField.geometry" :material="heroMaterial" />

      <TresSprite
        v-for="halo in heroHalos"
        :key="halo.id"
        :position="halo.position"
        :scale="[halo.scale, halo.scale, 1]"
      >
        <TresSpriteMaterial
          :map="glowTexture"
          :color="halo.color"
          :opacity="halo.opacity"
          :transparent="true"
          :depth-write="false"
          :blending="AdditiveBlending"
        />
      </TresSprite>

      <TresSprite ref="meteorA" :material="meteorMaterials[0]" :visible="false" />
      <TresSprite ref="meteorB" :material="meteorMaterials[1]" :visible="false" />

      <TresSprite ref="rippleA" :material="rippleMaterials[0]" :visible="false" />
      <TresSprite ref="rippleB" :material="rippleMaterials[1]" :visible="false" />
      <TresSprite ref="rippleC" :material="rippleMaterials[2]" :visible="false" />
    </TresGroup>
  </TresGroup>
</template>

