import * as THREE from 'https://esm.sh/three@0.160.0'
import { GLTFLoader } from 'https://esm.sh/three@0.160.0/examples/jsm/loaders/GLTFLoader.js'
import { RoundedBoxGeometry } from 'https://esm.sh/three@0.160.0/examples/jsm/geometries/RoundedBoxGeometry.js'
import { EffectComposer } from 'https://esm.sh/three@0.160.0/examples/jsm/postprocessing/EffectComposer.js'
import { RenderPass } from 'https://esm.sh/three@0.160.0/examples/jsm/postprocessing/RenderPass.js'
import { GTAOPass } from 'https://esm.sh/three@0.160.0/examples/jsm/postprocessing/GTAOPass.js'
import { OutputPass } from 'https://esm.sh/three@0.160.0/examples/jsm/postprocessing/OutputPass.js'

const COLLIDER_DEBUG_FILL_MATERIAL = new THREE.MeshBasicMaterial({
  color: 0x00d8ff,
  transparent: true,
  opacity: 0.08,
  depthWrite: false,
  depthTest: false,
  toneMapped: false,
})

const COLLIDER_DEBUG_LINE_MATERIAL = new THREE.LineBasicMaterial({
  color: 0x00d8ff,
  transparent: true,
  opacity: 0.95,
  depthTest: false,
  toneMapped: false,
})

function rotationToQuaternion(rot) {
  const m = new THREE.Matrix4()
  m.set(
    rot[0][0], rot[0][1], rot[0][2], 0,
    rot[1][0], rot[1][1], rot[1][2], 0,
    rot[2][0], rot[2][1], rot[2][2], 0,
    0, 0, 0, 1,
  )
  return new THREE.Quaternion().setFromRotationMatrix(m)
}

function resolveEntityModelUrl(entity) {
  if (typeof entity.model_url === 'string' && entity.model_url.length > 0) {
    return entity.model_url
  }
  const attrs = entity.attributes
  if (attrs && typeof attrs.ModelUrl === 'string' && attrs.ModelUrl.length > 0) {
    return attrs.ModelUrl
  }
  return null
}

function resolveEntityColorHex(entity) {
  const color = entity?.render?.color
  if (!Array.isArray(color) || color.length < 3) {
    console.warn(`Entity ${entity?.id ?? '?'} (role=${entity?.render?.role ?? '?'}) missing render.color`)
    return 0xff00ff
  }
  return (Math.round(color[0] * 255) << 16) |
    (Math.round(color[1] * 255) << 8) |
    Math.round(color[2] * 255)
}

function resolveEntityColor(entity) {
  const color = entity?.render?.color
  if (!Array.isArray(color) || color.length < 3) {
    console.warn(`Entity ${entity?.id ?? '?'} (role=${entity?.render?.role ?? '?'}) missing render.color`)
    return new THREE.Color(0xff00ff)
  }
  return new THREE.Color(color[0], color[1], color[2])
}

function createRockLikeMaterial(color) {
  return new THREE.MeshToonMaterial({ color, gradientMap: TOON_GRADIENT_EARLY, flatShading: true })
}

const TOON_GRADIENT_EARLY = (() => {
  const data = new Uint8Array([90, 170, 255])
  const tex = new THREE.DataTexture(data, data.length, 1, THREE.RedFormat)
  tex.minFilter = THREE.NearestFilter
  tex.magFilter = THREE.NearestFilter
  tex.generateMipmaps = false
  tex.needsUpdate = true
  return tex
})()

function readDebugFlag(name) {
  if (typeof globalThis?.location?.search !== 'string') return false
  const params = new URLSearchParams(globalThis.location.search)
  const raw = params.get(name)
  if (raw == null) return false
  const normalized = raw.trim().toLowerCase()
  return normalized === '' || normalized === '1' || normalized === 'true' || normalized === 'yes' || normalized === 'on'
}

function resolveColliderShape(entity) {
  if (typeof entity?.shape === 'string' && entity.shape.length > 0) {
    return entity.shape
  }

  const primitive = typeof entity?.render?.primitive === 'string'
    ? entity.render.primitive.toLowerCase()
    : ''
  if (primitive === 'sphere' || primitive === 'ball') return 'Ball'
  if (primitive === 'cylinder') return 'Cylinder'
  if (primitive === 'wedge') return 'Wedge'

  const role = typeof entity?.render?.role === 'string' ? entity.render.role : ''
  if (role === 'Ring') return 'Ring'
  return 'Block'
}

function createWedgeGeometry(size) {
  const hx = size[0] * 0.5
  const hy = size[1] * 0.5
  const hz = size[2] * 0.5
  const vertices = new Float32Array([
    -hx, -hy, -hz,
    hx, -hy, -hz,
    -hx, -hy, hz,
    hx, -hy, hz,
    -hx, hy, -hz,
    -hx, hy, hz,
  ])
  const indices = [
    0, 1, 2,
    1, 3, 2,
    0, 4, 1,
    2, 3, 5,
    0, 2, 4,
    2, 5, 4,
    1, 4, 3,
    3, 4, 5,
  ]
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.BufferAttribute(vertices, 3))
  geometry.setIndex(indices)
  geometry.computeVertexNormals()
  return geometry
}

function buildRingSegmentSpecs(size) {
  const outerRadius = Math.min(size[0], size[2]) * 0.5
  const tubeRadius = Math.max(Math.min(size[1] * 0.5, outerRadius * 0.45), 0.05)
  const majorRadius = Math.max(outerRadius - tubeRadius, 0.05)
  const segments = 12
  const segmentLength = Math.max(2 * majorRadius * Math.tan(Math.PI / segments), tubeRadius * 1.5) * 1.08
  const segmentSize = [segmentLength, tubeRadius * 2, tubeRadius * 2]
  const out = []
  for (let index = 0; index < segments; index += 1) {
    const angle = (index / segments) * Math.PI * 2
    out.push({
      position: [Math.cos(angle) * majorRadius, 0, Math.sin(angle) * majorRadius],
      rotationY: -(angle + Math.PI / 2),
      size: segmentSize,
    })
  }
  return out
}

function addColliderDebugPrimitive(parent, geometry, position = [0, 0, 0], quaternion = null) {
  const fill = new THREE.Mesh(geometry, COLLIDER_DEBUG_FILL_MATERIAL)
  fill.renderOrder = 999
  fill.position.set(position[0], position[1], position[2])
  if (quaternion) fill.quaternion.copy(quaternion)
  parent.add(fill)

  const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry), COLLIDER_DEBUG_LINE_MATERIAL)
  edges.renderOrder = 1000
  edges.position.copy(fill.position)
  if (quaternion) edges.quaternion.copy(quaternion)
  parent.add(edges)
}

function buildColliderDebugKey(entity) {
  const size = Array.isArray(entity?.size) && entity.size.length >= 3 ? entity.size : null
  if (!size) return 'none'
  const shape = resolveColliderShape(entity)
  return `${shape}:${size.map((value) => Number(value).toFixed(3)).join(',')}`
}

function createColliderDebugVisual(entity) {
  const size = Array.isArray(entity?.size) && entity.size.length >= 3 ? entity.size : null
  if (!size) return null

  const shape = resolveColliderShape(entity)
  const group = new THREE.Group()
  group.userData.colliderDebugKey = buildColliderDebugKey(entity)

  if (shape === 'Ball') {
    addColliderDebugPrimitive(group, new THREE.SphereGeometry(size[0] * 0.5, 18, 12))
    return group
  }

  if (shape === 'Cylinder') {
    addColliderDebugPrimitive(group, new THREE.CylinderGeometry(size[0] * 0.5, size[0] * 0.5, size[1], 18, 1, false))
    return group
  }

  if (shape === 'Wedge') {
    addColliderDebugPrimitive(group, createWedgeGeometry(size))
    return group
  }

  if (shape === 'Ring') {
    for (const segment of buildRingSegmentSpecs(size)) {
      const rotation = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), segment.rotationY)
      addColliderDebugPrimitive(
        group,
        new THREE.BoxGeometry(segment.size[0], segment.size[1], segment.size[2]),
        segment.position,
        rotation,
      )
    }
    return group
  }

  addColliderDebugPrimitive(group, new THREE.BoxGeometry(size[0], size[1], size[2]))
  return group
}

function applyColorToMeshes(obj, colorHex) {
  obj.traverse((child) => {
    if (child.isMesh && child.material && child.userData?.preserveColor !== true) {
      child.material.color.setHex(colorHex)
    }
  })
}

function applyEntityAppearance(obj, entity) {
  if (!obj?.userData) return

  if (obj.userData.dynamicRole === 'Rock' && obj.material) {
    obj.material.color.copy(resolveEntityColor(entity))
  }

  if (obj.userData.dynamicRole === 'PickupObject' && obj.material) {
    obj.material.color.setHex(resolveEntityColorHex(entity))
  }

  if ((obj.userData.dynamicRole === 'Ball' || obj.userData.dynamicRole === 'Ring') && obj.userData.isStyledCarryable) {
    applyColorToMeshes(obj, resolveEntityColorHex(entity))
  }
}

// 地平線の色。空の下端・霧（空気遠近）・遠くの丘の行き着く色をそろえて、境目を見せない
const HORIZON_COLOR = 0xdcefff

function buildSky(scene) {
  const skyMat = new THREE.ShaderMaterial({
    uniforms: {
      topColor: { value: new THREE.Color(0x5fb3ef) },
      bottomColor: { value: new THREE.Color(HORIZON_COLOR) },
      glowColor: { value: new THREE.Color(0x000000) },
      sunDir: { value: new THREE.Vector3(0, 1, 0) },
    },
    vertexShader: `
      varying vec3 vWP;
      void main(){
        vWP = (modelMatrix * vec4(position, 1.0)).xyz;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: `
      uniform vec3 topColor, bottomColor, glowColor, sunDir;
      varying vec3 vWP;
      void main(){
        // 地平線のあたりは白っぽい帯を広めに残し、上へ行くほど青を濃く
        vec3 d = normalize(vWP - cameraPosition);
        float h = max(d.y, 0.0);
        vec3 col = mix(bottomColor, topColor, pow(h, 0.55));
        // 朝夕は太陽の方の空が染まる
        float s = max(dot(d, sunDir), 0.0);
        col += glowColor * (pow(s, 5.0) * 0.55 + pow(s, 40.0) * 0.45) * (1.0 - h * 0.6);
        gl_FragColor = vec4(col, 1.0);
      }
    `,
    side: THREE.BackSide,
    depthWrite: false,
  })
  // 一人称のときはカメラの描画距離が短くなり、大きな球だと途中で切れて境目が出る。
  // 小さめの球をカメラに付いて回らせる（深度は書かないので、奥の丘もこの上に描かれる）
  const sky = new THREE.Mesh(new THREE.SphereGeometry(600, 32, 32), skyMat)
  sky.raycast = () => {}
  sky.renderOrder = -1  // 必ず最初に描く（ほかの物はすべてこの上に重なる）
  scene.add(sky)
  return sky
}

function buildClouds(scene) {
  const cloudList = []
  // 下側が草の照り返しでくすまないよう、淡い青みを自分で持たせる
  const cloudMat = toon(0xffffff, { emissive: 0xaebfd2 })
  const rand = seededRandom('clouds')

  // 頭の上だけでなく、遠くの丘の上（地平線の少し上）にも浮かべる
  const puff = new THREE.SphereGeometry(1, 20, 14)
  for (let i = 0; i < 34; i++) {
    const cg = new THREE.Group()
    const far = i >= 14
    // 頭の上の雲は、低いと真上近くに来たとき垂れ込めた塊に見えたので、高く上げてその分大きくする（2026-11-07 カノン）
    const k = far ? 1.6 : 1.3
    for (let j = 0; j < 3 + Math.floor(rand() * 4); j++) {
      const p = new THREE.Mesh(puff, cloudMat)
      const r = (6 + rand() * 10) * k
      p.scale.set(r, r * 0.6, r)
      p.position.set((j * 8 - 16) * k, rand() * 5 * k, (rand() * 6 - 3) * k)
      cg.add(p)
    }
    if (far) {
      const a = rand() * Math.PI * 2
      const dist = 480 + rand() * 380
      cg.position.set(Math.cos(a) * dist, 70 + rand() * 60, Math.sin(a) * dist)
      cg.lookAt(0, cg.position.y, 0)
    } else {
      cg.position.set(rand() * 500 - 250, 85 + rand() * 55, rand() * 300 - 150)
    }
    scene.add(cg)
    cloudList.push({ mesh: cg, speed: 0.5 + rand() * 1.5 })
  }

  return cloudList
}

function updateClouds(clouds, dt) {
  return
  for (const c of clouds) {
    c.mesh.position.x += c.speed * dt
    if (c.mesh.position.x > 250) c.mesh.position.x = -250
  }
}

// ---- 時刻: 旭川（柚月の窓の外と同じ場所）の実際の太陽と月の位置で、空と光を決める ----
// 庭の向き: 家の正面（-Z）が南。庭から家を見ると右（-X）が東・左（+X）が西。
// 撮影の確かめ用に、globalThis.__gardenClock（ミリ秒）があればその時刻で描く
// 既定は旭川。庭の本体が GardenSky に場所（PlaceLat / PlaceLon）を載せていれば、そちらに合わせる（配布版など）
let SKY_LAT = 43.77
let SKY_LON = 142.37
const DEG = Math.PI / 180

function gardenNowMs() {
  const o = Number(globalThis.__gardenClock)
  return Number.isFinite(o) && o > 0 ? o : Date.now()
}

// 黄道の経度・緯度（度）→ 旭川での高度・方位（度。方位は北0・東90）
function eclipticToHorizontal(lonEcl, latEcl, d) {
  const e = (23.439 - 0.00000036 * d) * DEG
  const l = lonEcl * DEG
  const b = latEcl * DEG
  const x = Math.cos(b) * Math.cos(l)
  const y = Math.cos(e) * Math.cos(b) * Math.sin(l) - Math.sin(e) * Math.sin(b)
  const z = Math.sin(e) * Math.cos(b) * Math.sin(l) + Math.cos(e) * Math.sin(b)
  const ra = Math.atan2(y, x)
  const dec = Math.asin(z)
  const ha = (280.46061837 + 360.98564736629 * d + SKY_LON) * DEG - ra
  const lat = SKY_LAT * DEG
  const alt = Math.asin(Math.sin(lat) * Math.sin(dec) + Math.cos(lat) * Math.cos(dec) * Math.cos(ha))
  const az = Math.atan2(-Math.cos(dec) * Math.sin(ha), Math.sin(dec) * Math.cos(lat) - Math.cos(dec) * Math.sin(lat) * Math.cos(ha))
  return { alt: alt / DEG, az: az / DEG }
}

// 太陽と月（簡略式。誤差は太陽 0.01 度・月 1 度ほどで、絵には十分）
function skyBodies(ms) {
  const d = ms / 86400000 - 10957.5 // 2000-01-01 12:00 UT からの日数
  const g = (357.528 + 0.9856003 * d) * DEG
  const sunLon = 280.46 + 0.9856474 * d + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g)
  const mM = (134.963 + 13.064993 * d) * DEG
  const mF = (93.272 + 13.22935 * d) * DEG
  const moonLon = 218.316 + 13.176396 * d + 6.289 * Math.sin(mM)
  const moonLat = 5.128 * Math.sin(mF)
  const phase = ((((moonLon - sunLon) % 360) + 360) % 360) // 0 新月・180 満月
  return { sun: eclipticToHorizontal(sunLon, 0, d), moon: eclipticToHorizontal(moonLon, moonLat, d), phase }
}

// 高度・方位 → 庭の座標の向き（単位ベクトル）
function skyDirection(alt, az, out = new THREE.Vector3()) {
  const ca = Math.cos(alt * DEG)
  return out.set(-ca * Math.sin(az * DEG), Math.sin(alt * DEG), ca * Math.cos(az * DEG))
}

// 太陽の高度ごとの空と光。間は線形につなぐ
const SKY_KEYS = [
  { alt: -18, top: 0x060a1c, horizon: 0x111a36, glow: 0x000000, sun: 0xffffff, sunI: 0, hemiSky: 0x34467e, hemiGround: 0x101a14, hemi: 0.26, amb: 0.03, cloud: 0x2b3352, cloudE: 0x0a0e1e },
  { alt: -10, top: 0x0b1430, horizon: 0x24305a, glow: 0x1a1430, sun: 0xffffff, sunI: 0, hemiSky: 0x40528c, hemiGround: 0x131f17, hemi: 0.32, amb: 0.05, cloud: 0x3a4062, cloudE: 0x10142a },
  { alt: -4, top: 0x22356e, horizon: 0x9a7a96, glow: 0xb0607a, sun: 0xff8a5a, sunI: 0, hemiSky: 0x7478ac, hemiGround: 0x243424, hemi: 0.48, amb: 0.1, cloud: 0x8a7a9a, cloudE: 0x3a2a44 },
  { alt: 0, top: 0x4473b8, horizon: 0xffb27e, glow: 0xff7a40, sun: 0xff9a5a, sunI: 0.7, hemiSky: 0xc4b8d8, hemiGround: 0x5a8a48, hemi: 0.65, amb: 0.15, cloud: 0xffd2b8, cloudE: 0x8a5a6a },
  { alt: 7, top: 0x5a9ee0, horizon: 0xffe2c4, glow: 0xffb070, sun: 0xffd2a0, sunI: 1.3, hemiSky: 0xd2e0f2, hemiGround: 0x76b856, hemi: 0.8, amb: 0.18, cloud: 0xfff4ea, cloudE: 0xb8a8b4 },
  { alt: 20, top: 0x5fb3ef, horizon: 0xdcefff, glow: 0x000000, sun: 0xfff0d6, sunI: 1.55, hemiSky: 0xd6ecff, hemiGround: 0x7cc35a, hemi: 0.85, amb: 0.2, cloud: 0xffffff, cloudE: 0xaebfd2 },
]
const SKY_COLOR_FIELDS = ['top', 'horizon', 'glow', 'sun', 'hemiSky', 'hemiGround', 'cloud', 'cloudE']
const SKY_NUMBER_FIELDS = ['sunI', 'hemi', 'amb']
const skyColorA = new THREE.Color()
const skyColorB = new THREE.Color()
function skyLook(sunAlt) {
  let i = 0
  while (i < SKY_KEYS.length - 2 && sunAlt > SKY_KEYS[i + 1].alt) i += 1
  const a = SKY_KEYS[i]
  const b = SKY_KEYS[i + 1]
  const t = Math.min(1, Math.max(0, (sunAlt - a.alt) / (b.alt - a.alt)))
  const out = {}
  for (const k of SKY_COLOR_FIELDS) out[k] = new THREE.Color().copy(skyColorA.setHex(a[k])).lerp(skyColorB.setHex(b[k]), t)
  for (const k of SKY_NUMBER_FIELDS) out[k] = a[k] + (b[k] - a[k]) * t
  return out
}

// 夜だけ灯る物（ランプの光・窓の明かり）。家や看板が作られるときに登録する
const NIGHT_LAMPS = new Set()
const NIGHT_GLOW = new Map() // 素材 → { day, night } の emissiveIntensity
function nightLamp(group, x, y, z, intensity = 6, distance = 9) {
  const light = new THREE.PointLight(0xffc878, 0, distance, 1.6)
  light.position.set(x, y, z)
  light.userData.nightIntensity = intensity
  group.add(light)
  NIGHT_LAMPS.add(light)
  return light
}
function nightGlow(mat, day, night) {
  NIGHT_GLOW.set(mat, { day, night })
  return mat
}

function makeMoonTexture() {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 128
  const tex = new THREE.CanvasTexture(canvas)
  tex.colorSpace = THREE.SRGBColorSpace
  tex.userData.phase = null
  return tex
}

// 月の満ち欠けを描く。phase は 0 新月・90 上弦・180 満月・270 下弦（北半球で上弦は右が明るい）
function drawMoon(tex, phase) {
  const q = Math.round(phase / 2) * 2
  if (tex.userData.phase === q) return
  tex.userData.phase = q
  const ctx = tex.image.getContext('2d')
  const c = 64
  const r = 56
  ctx.clearRect(0, 0, 128, 128)
  ctx.fillStyle = 'rgba(150, 165, 200, 0.22)' // 欠けた側もうっすら見せる
  ctx.beginPath()
  ctx.arc(c, c, r, 0, Math.PI * 2)
  ctx.fill()
  const k = Math.cos(q * DEG)
  ctx.save()
  if (q > 180) { ctx.translate(128, 0); ctx.scale(-1, 1) } // 欠けていく月は左が明るい
  ctx.fillStyle = '#fff6d8'
  ctx.shadowColor = 'rgba(255, 240, 200, 0.9)'
  ctx.shadowBlur = 8
  ctx.beginPath()
  ctx.arc(c, c, r, -Math.PI / 2, Math.PI / 2, false)
  ctx.ellipse(c, c, Math.max(0.01, Math.abs(k) * r), r, 0, Math.PI / 2, -Math.PI / 2, k > 0)
  ctx.fill()
  ctx.restore()
  tex.needsUpdate = true
}

function makeSunTexture() {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 128
  const ctx = canvas.getContext('2d')
  const grad = ctx.createRadialGradient(64, 64, 0, 64, 64, 64)
  grad.addColorStop(0, 'rgba(255,255,240,1)')
  grad.addColorStop(0.22, 'rgba(255,248,215,1)')
  grad.addColorStop(0.32, 'rgba(255,230,170,0.45)')
  grad.addColorStop(1, 'rgba(255,220,160,0)')
  ctx.fillStyle = grad
  ctx.fillRect(0, 0, 128, 128)
  const tex = new THREE.CanvasTexture(canvas)
  tex.colorSpace = THREE.SRGBColorSpace
  return tex
}

// 空の球に太陽・月・星を足す（どれも空の球の子なので、カメラに付いて回る）
function buildSkyBodies(sky) {
  const noPick = (o) => { o.raycast = () => {}; o.userData.gardenNoAO = true; o.userData.gardenNoBlockView = true; return o }
  const sun = noPick(new THREE.Sprite(new THREE.SpriteMaterial({ map: makeSunTexture(), fog: false, depthWrite: false, transparent: true })))
  sun.scale.set(70, 70, 1)
  sky.add(sun)
  const moonTex = makeMoonTexture()
  const moon = noPick(new THREE.Sprite(new THREE.SpriteMaterial({ map: moonTex, fog: false, depthWrite: false, transparent: true })))
  moon.scale.set(30, 30, 1)
  sky.add(moon)

  const rand = seededRandom('stars')
  const pos = []
  const col = []
  const c = new THREE.Color()
  for (let i = 0; i < 1400; i += 1) {
    const y = 0.12 + rand() * 0.88 // 地平線の近くは丘と霧に隠れるので置かない
    const a = rand() * Math.PI * 2
    const rr = Math.sqrt(1 - y * y)
    pos.push(Math.cos(a) * rr * 520, y * 520, Math.sin(a) * rr * 520)
    c.setHSL(0.58 + rand() * 0.12, 0.4, 0.55 + rand() * 0.45)
    col.push(c.r, c.g, c.b)
  }
  const starGeo = new THREE.BufferGeometry()
  starGeo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  starGeo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3))
  const stars = noPick(new THREE.Points(starGeo, new THREE.PointsMaterial({ size: 1.8, sizeAttenuation: false, vertexColors: true, fog: false, transparent: true, opacity: 0, depthWrite: false })))
  sky.add(stars)
  return { sun, moon, moonTex, stars }
}

// ---- 天気: 柚月の窓と同じ決め方の旭川のいまの空（agent\garden\weather\garden_weather.py が assets/weather.json に書く） ----
// 確かめ用に globalThis.__gardenWeather（{ key, sub, wind_kmh, wind_dir }）があればそれで描く
const WEATHER_STALE_MS = 3 * 3600 * 1000 // これより古い天気は使わない（晴れとして描く）
const CLOUD_FEW = { few: 6, some: 16, many: 28 }

// 天気 → 見た目。overcast は空の灰色っぽさ（0 晴れ〜1 厚い雲）、light は日差しの残り、clouds は浮かべる雲の数
function weatherLook(w) {
  const key = w?.key || 'clear'
  const sub = String(w?.sub || '')
  // dim は雲の厚さで空と地面が暗くなる分
  const base = { overcast: 0, light: 1, dim: 1, clouds: 16, fogNear: 90, fogFar: 900, fogWhite: 0, rain: 0, snow: 0 }
  if (key === 'clear') {
    const level = sub.split('_')[0]
    return { ...base, clouds: CLOUD_FEW[level] ?? 16, overcast: level === 'many' ? 0.15 : 0 }
  }
  if (key === 'cloudy') {
    const thick = sub.startsWith('thick')
    return { ...base, clouds: 34, overcast: thick ? 0.85 : 0.6, light: thick ? 0.15 : 0.4, dim: thick ? 0.85 : 0.97, fogNear: 70, fogFar: 650 }
  }
  if (key === 'fog') return { ...base, clouds: 0, overcast: 0.8, light: 0.2, fogNear: 4, fogFar: 110, fogWhite: 0.6 }
  if (key === 'rain') return { ...base, clouds: 34, overcast: 0.9, light: 0.1, dim: 0.8, fogNear: 35, fogFar: 380, rain: 3200 }
  if (key === 'heavy_rain' || key === 'thunder') return { ...base, clouds: 34, overcast: 0.96, light: 0.06, dim: 0.68, fogNear: 20, fogFar: 240, rain: 7000 }
  if (key === 'snow') return { ...base, clouds: 34, overcast: 0.85, light: 0.3, dim: 1, fogNear: 25, fogFar: 300, fogWhite: 0.35, snow: 3500 }
  return { ...base, clouds: 34, overcast: 0.6, light: 0.5 }
}

// 色の鮮やかさを落とし（amount 0〜1）、明るさを掛ける
const desatHSL = { h: 0, s: 0, l: 0 }
function desaturate(color, amount, lightness = 1) {
  color.getHSL(desatHSL)
  return color.setHSL(desatHSL.h, desatHSL.s * (1 - amount), Math.min(1, desatHSL.l * lightness))
}

// 雨（短い線）と雪（点）。カメラのまわりの箱に決まった位置で撒き、カメラに付いて回る
const PRECIP_BOX = [36, 24, 36]
const RAIN_MAX = 7000
const SNOW_MAX = 3500
function buildPrecip(scene) {
  const noPick = (o) => { o.raycast = () => {}; o.userData.gardenNoAO = true; o.userData.gardenNoBlockView = true; o.frustumCulled = false; return o }
  const rand = seededRandom('rain')
  const base = new Float32Array(RAIN_MAX * 3)
  const lens = new Float32Array(RAIN_MAX)
  for (let i = 0; i < RAIN_MAX; i += 1) {
    base[i * 3] = (rand() - 0.5) * PRECIP_BOX[0]
    base[i * 3 + 1] = (rand() - 0.5) * PRECIP_BOX[1]
    base[i * 3 + 2] = (rand() - 0.5) * PRECIP_BOX[2]
    lens[i] = 0.55 + rand() * 0.45
  }
  const rainGeo = new THREE.BufferGeometry()
  rainGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(RAIN_MAX * 6), 3))
  const rain = noPick(new THREE.LineSegments(rainGeo, new THREE.LineBasicMaterial({ color: 0x8996ac, transparent: true, opacity: 0.6, depthWrite: false })))
  rain.userData.base = base
  rain.userData.lens = lens
  rain.userData.slant = null
  rain.visible = false
  scene.add(rain)

  const srand = seededRandom('snow')
  const spos = new Float32Array(SNOW_MAX * 3)
  for (let i = 0; i < SNOW_MAX; i += 1) {
    spos[i * 3] = (srand() - 0.5) * PRECIP_BOX[0]
    spos[i * 3 + 1] = (srand() - 0.5) * PRECIP_BOX[1]
    spos[i * 3 + 2] = (srand() - 0.5) * PRECIP_BOX[2]
  }
  const snowGeo = new THREE.BufferGeometry()
  snowGeo.setAttribute('position', new THREE.BufferAttribute(spos, 3))
  // 点は四角く描かれるので、丸い絵を貼る
  const flake = document.createElement('canvas')
  flake.width = flake.height = 32
  const fctx = flake.getContext('2d')
  const fgrad = fctx.createRadialGradient(16, 16, 0, 16, 16, 16)
  fgrad.addColorStop(0, 'rgba(255,255,255,1)')
  fgrad.addColorStop(0.55, 'rgba(255,255,255,0.9)')
  fgrad.addColorStop(1, 'rgba(255,255,255,0)')
  fctx.fillStyle = fgrad
  fctx.fillRect(0, 0, 32, 32)
  const snow = noPick(new THREE.Points(snowGeo, new THREE.PointsMaterial({ color: 0xffffff, map: new THREE.CanvasTexture(flake), size: 0.08, sizeAttenuation: true, transparent: true, opacity: 0.95, depthWrite: false })))
  snow.visible = false
  scene.add(snow)
  return { rain, snow }
}

// 雨の線の傾きを風に合わせる。windDir は風の吹いてくる方位（北0・東90）
function setRainSlant(rain, windKmh, windDir) {
  const v = Math.min(windKmh || 0, 60) / 3.6 / 7 // 雨粒が落ちる速さ（約 7m/s）に対する横の速さ
  const to = ((windDir || 0) + 180) * DEG // 風が吹いていく方位
  const sx = -Math.sin(to) * v
  const sz = Math.cos(to) * v
  const key = `${sx.toFixed(3)}|${sz.toFixed(3)}`
  if (rain.userData.slant === key) return
  rain.userData.slant = key
  const { base, lens } = rain.userData
  const pos = rain.geometry.attributes.position.array
  const n = Math.hypot(sx, 1, sz)
  for (let i = 0; i < RAIN_MAX; i += 1) {
    const x = base[i * 3]
    const y = base[i * 3 + 1]
    const z = base[i * 3 + 2]
    const l = lens[i] / n
    pos[i * 6] = x
    pos[i * 6 + 1] = y
    pos[i * 6 + 2] = z
    pos[i * 6 + 3] = x + sx * l
    pos[i * 6 + 4] = y - l
    pos[i * 6 + 5] = z + sz * l
  }
  rain.geometry.attributes.position.needsUpdate = true
}

// ---- 庭用: トゥーン調の素材と、名前から決まる乱数（同じ状態なら同じ絵にするため） ----

// 陰はなめらかに（段を付けず線形でつなぐ）。光の裏側も暗く沈めない
const TOON_GRADIENT = (() => {
  const data = new Uint8Array([105, 160, 220, 255])
  const tex = new THREE.DataTexture(data, data.length, 1, THREE.RedFormat)
  tex.minFilter = THREE.LinearFilter
  tex.magFilter = THREE.LinearFilter
  tex.generateMipmaps = false
  tex.needsUpdate = true
  return tex
})()

const toonCache = new Map()
function toon(color, extra = {}) {
  const key = `${color}|${JSON.stringify(extra)}`
  let mat = toonCache.get(key)
  if (!mat) {
    const { noSnow, ...matExtra } = extra
    mat = new THREE.MeshToonMaterial({ color, gradientMap: TOON_GRADIENT, ...matExtra })
    if (!extra.transparent && !noSnow) addSnowCover(mat) // 水（池）には積もらせない
    toonCache.set(key, mat)
  }
  return mat
}

// 積雪: 上を向いた面（地面・屋根・木の茂みのてっぺん）ほど白くする。SNOW_COVER.value は 0（なし）〜1（一面）。
// 薄く積もっているときは、場所ごとのむらで白い所と緑の所がまだらになる
const SNOW_COVER = { value: 0 }
// 雪が積もっているあいだは隠す物（花）。雪が解ければまた咲く
const SNOW_HIDDEN = new Set()
const SNOW_HIDE_FROM = 0.5 // SNOW_COVER がこれ以上（積雪 2.5cm ほど）で隠す
function hideInSnow(obj) {
  SNOW_HIDDEN.add(obj)
  return obj
}
function addSnowCover(mat) {
  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uSnow = SNOW_COVER
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>
uniform float uSnow;
float snowHash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float snowNoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(snowHash(i), snowHash(i + vec2(1.0, 0.0)), f.x), mix(snowHash(i + vec2(0.0, 1.0)), snowHash(i + vec2(1.0, 1.0)), f.x), f.y);
}`)
      .replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
if (uSnow > 0.0) {
  vec3 snowN = inverseTransformDirection(normal, viewMatrix);
  vec3 snowP = (inverse(viewMatrix) * vec4(-vViewPosition, 1.0)).xyz;
  float n = snowNoise(snowP.xz * 0.6) * 0.7 + snowNoise(snowP.xz * 2.3) * 0.3;
  float cover = smoothstep(n - 0.08, n + 0.08, uSnow * 1.15 - 0.05);
  float up = smoothstep(0.3, 0.65, snowN.y);
  diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.95, 0.97, 1.0), up * cover);
}`)
  }
}

function seededRandom(seedText) {
  let h = 2166136261
  for (let i = 0; i < seedText.length; i += 1) {
    h ^= seedText.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  let state = h >>> 0
  return () => {
    state = (state + 0x6D2B79F5) >>> 0
    let t = state
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

// Blender で作った小物（garden_lab/blender/make_props.py → assets/props/*.glb）。
// 色は頂点の色で持っているので、白のトゥーン素材に頂点の色を掛けて描く。
// 読み込めるまで（または読めなかったとき）はコードで組んだ形をそのまま見せる
const propLoader = new GLTFLoader()
const propCache = new Map()
function loadProp(name) {
  if (!propCache.has(name)) {
    propCache.set(name, propLoader.loadAsync(`/assets/props/${name}.glb`).catch((err) => {
      console.warn(`garden prop ${name} load failed`, err)
      return null
    }))
  }
  return propCache.get(name)
}

// onReady: 小物に差し替えた後に飾りを足す（柚子の実など）
function useProp(group, name, yaw = 0, onReady = null) {
  void loadProp(name).then((gltf) => {
    if (!gltf) return
    const model = gltf.scene.clone(true)
    model.traverse((child) => {
      if (!child.isMesh) return
      child.material = toon(0xffffff, { vertexColors: true })
      child.castShadow = true
      child.receiveShadow = true
    })
    model.rotation.y = yaw
    group.clear()
    group.add(model)
    if (onReady) onReady(group, model)
  })
  return group
}

function shadowed(mesh, cast = true, receive = true) {
  mesh.castShadow = cast
  mesh.receiveShadow = receive
  return mesh
}

// 芝生: 1マス（2スタッド）ずつ角の丸いタイルを並べる。上面は当たり判定の箱の上面にそろえ、
// すき間からは暗い土台が見える。色は市松の2色に、マスごとに少しだけ揺らぎを足す
function buildTileField(seed, { x0, x1, z0, z1, topY, colors, skip = null, segments = 2 }) {
  const group = new THREE.Group()
  const cell = 2
  const gap = 0.08
  const th = 0.45
  const spots = []
  for (let x = x0 + cell / 2; x < x1; x += cell) {
    for (let z = z0 + cell / 2; z < z1; z += cell) {
      if (!skip || !skip(x, z)) spots.push([x, z])
    }
  }
  const geo = new RoundedBoxGeometry(cell - gap, th, cell - gap, segments, 0.1)
  const tiles = new THREE.InstancedMesh(geo, toon(0xffffff), spots.length)
  tiles.receiveShadow = true
  const rand = seededRandom(`${seed}:tiles`)
  const [a, b] = colors.map((hex) => new THREE.Color(hex))
  const m = new THREE.Matrix4()
  const c = new THREE.Color()
  spots.forEach(([x, z], i) => {
    m.makeTranslation(x, topY - th / 2, z)
    tiles.setMatrixAt(i, m)
    c.copy(Math.round((x + z) / cell) % 2 === 0 ? a : b).multiplyScalar(0.96 + rand() * 0.08)
    tiles.setColorAt(i, c)
  })
  group.add(tiles)
  // すき間から見える暗い土台
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(x1 - x0, z1 - z0), toon(0x4f9a3a))
  floor.rotation.x = -Math.PI / 2
  floor.position.set((x0 + x1) / 2, topY - 0.14, (z0 + z1) / 2)
  floor.receiveShadow = true
  group.add(floor)
  return group
}

function buildLawnTiles(size, seed) {
  const [w, h, d] = size
  return buildTileField(seed, { x0: -w / 2, x1: w / 2, z0: -d / 2, z1: d / 2, topY: h / 2, colors: [0x92dd52, 0xa9e663] })
}

// 柵の外の野原: 近く（±60）はタイル、その先は平らな板。芝生（main.lua の Lawn: x -20〜20, z -24〜10）の下は敷かない。
// Meadow は原点に置いてあるので、ここでの座標は世界の座標と同じ
function buildMeadow(size, seed) {
  const group = new THREE.Group()
  const base = new THREE.Mesh(new THREE.BoxGeometry(size[0], size[1], size[2]), toon(0x6cbf45))
  base.position.y = -0.06
  base.receiveShadow = true
  group.add(base)
  group.add(buildTileField(seed, {
    x0: -60, x1: 60, z0: -60, z1: 50, topY: size[1] / 2, colors: [0x82d14a, 0x95da57], segments: 1,
    skip: (x, z) => x > -20 && x < 20 && z > -24 && z < 10,
  }))
  return group
}

// ---- 遠景: 野原の外に広がる丘と林。霧で地平線の色へ溶かす ----

// 名前から決まる滑らかな乱数の起伏（0〜1）
function makeNoise(seedText) {
  const rand = seededRandom(seedText)
  const ox = rand() * 1000
  const oz = rand() * 1000
  const hash = (ix, iz) => {
    const s = Math.sin((ix + ox) * 127.1 + (iz + oz) * 311.7) * 43758.5453
    return s - Math.floor(s)
  }
  const smooth = (t) => t * t * (3 - 2 * t)
  const noise = (x, z) => {
    const ix = Math.floor(x)
    const iz = Math.floor(z)
    const fx = smooth(x - ix)
    const fz = smooth(z - iz)
    const a = hash(ix, iz) + (hash(ix + 1, iz) - hash(ix, iz)) * fx
    const b = hash(ix, iz + 1) + (hash(ix + 1, iz + 1) - hash(ix, iz + 1)) * fx
    return a + (b - a) * fz
  }
  return (x, z) => {
    let sum = 0
    let amp = 0.5
    let norm = 0
    for (let o = 0; o < 4; o += 1) {
      sum += noise(x, z) * amp
      norm += amp
      x *= 2.03
      z *= 2.03
      amp *= 0.5
    }
    return sum / norm
  }
}

// 野原（±120 の四角）の外の地面の高さ。四角に沿うよう、角の丸い四角の距離で測る
const MEADOW_EDGE = 124
function makeLandHeight(seedText) {
  const hills = makeNoise(`${seedText}:hills`)
  const ridges = makeNoise(`${seedText}:ridges`)
  return (x, z) => {
    const d = Math.pow(x ** 4 + z ** 4, 0.25)
    const s = d - MEADOW_EDGE
    if (s <= 0) return -0.3
    const rise = THREE.MathUtils.smoothstep(s, 0, 70)
    const r = Math.hypot(x, z)
    const near = 3 + 26 * hills(x / 120, z / 120) ** 1.6
    const far = 110 * THREE.MathUtils.smoothstep(r, 380, 1000) * ridges(x / 360, z / 360) ** 1.3
    return -0.3 + rise * (near + far + s * 0.015)
  }
}

function buildDistantLand(scene, seedText = 'land') {
  const height = makeLandHeight(seedText)
  const tint = makeNoise(`${seedText}:tint`)

  // 地面: 原点を囲む輪。近いほど細かく刻む（内側は野原の箱の下に隠れる）
  const rings = 110
  const segs = 360
  const r0 = 108
  const r1 = 1150
  const pos = []
  const col = []
  const low = new THREE.Color(0x8fd65a)
  const high = new THREE.Color(0x5aa94a)
  const peak = new THREE.Color(0x7aa860)
  const c = new THREE.Color()
  for (let i = 0; i <= rings; i += 1) {
    const r = r0 + (r1 - r0) * (i / rings) ** 2
    for (let j = 0; j <= segs; j += 1) {
      const a = (j / segs) * Math.PI * 2
      const x = Math.cos(a) * r
      const z = Math.sin(a) * r
      const y = height(x, z)
      pos.push(x, y, z)
      c.copy(low).lerp(high, THREE.MathUtils.clamp(y / 28, 0, 1))
      if (y > 40) c.lerp(peak, THREE.MathUtils.clamp((y - 40) / 60, 0, 0.6))
      c.multiplyScalar(0.93 + tint(x / 40, z / 40) * 0.14)
      col.push(c.r, c.g, c.b)
    }
  }
  const index = []
  for (let i = 0; i < rings; i += 1) {
    for (let j = 0; j < segs; j += 1) {
      const p = i * (segs + 1) + j
      const q = p + segs + 1
      // 上から見て表になる向き（逆だと丘の上面が裏向きで消える）
      index.push(p, p + 1, q, p + 1, q + 1, q)
    }
  }
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3))
  geo.setIndex(index)
  geo.computeVertexNormals()
  const land = new THREE.Mesh(geo, toon(0xffffff, { vertexColors: true }))
  land.receiveShadow = false
  land.raycast = () => {}  // 視点の当たり判定で何万枚もの三角形を調べない（遠景は視線をさえぎらない）
  scene.add(land)

  // 林: 丘の上に、まとまりを作って木を並べる（丸い木と、とがった木）
  const forest = makeNoise(`${seedText}:forest`)
  const rand = seededRandom(`${seedText}:trees`)
  const crowns = []
  const pines = []
  for (let n = 0; n < 9000 && crowns.length + pines.length < 1400; n += 1) {
    const a = rand() * Math.PI * 2
    const r = 132 + rand() ** 1.4 * 520
    const x = Math.cos(a) * r
    const z = Math.sin(a) * r
    if (Math.pow(x ** 4 + z ** 4, 0.25) < MEADOW_EDGE + 8) continue
    if (forest(x / 70, z / 70) < 0.52) continue
    const size = 2.6 + rand() * 2.6
    const tree = { x, z, y: height(x, z), size, shade: 0.85 + rand() * 0.3 }
    ;(rand() < 0.3 ? pines : crowns).push(tree)
  }
  const m = new THREE.Matrix4()
  const q = new THREE.Quaternion()
  const v = new THREE.Vector3()
  const sc = new THREE.Vector3()
  const leafA = new THREE.Color(0x6cc04f)
  const leafB = new THREE.Color(0x9bd968)
  const pineCol = new THREE.Color(0x4f9e4c)
  const crownMesh = new THREE.InstancedMesh(new THREE.IcosahedronGeometry(1, 2), toon(0xffffff), crowns.length)
  crowns.forEach((t, i) => {
    v.set(t.x, t.y + t.size * 1.25, t.z)
    sc.set(t.size, t.size * 1.1, t.size)
    crownMesh.setMatrixAt(i, m.compose(v, q, sc))
    crownMesh.setColorAt(i, c.copy(leafA).lerp(leafB, rand()).multiplyScalar(t.shade))
  })
  const pineMesh = new THREE.InstancedMesh(new THREE.ConeGeometry(1, 2.8, 9), toon(0xffffff), pines.length)
  pines.forEach((t, i) => {
    v.set(t.x, t.y + t.size * 1.6, t.z)
    sc.set(t.size * 0.8, t.size * 1.1, t.size * 0.8)
    pineMesh.setMatrixAt(i, m.compose(v, q, sc))
    pineMesh.setColorAt(i, c.copy(pineCol).multiplyScalar(t.shade))
  })
  const all = [...crowns, ...pines]
  const trunkMesh = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.22, 0.3, 1, 6), toon(0x8a5a3a), all.length)
  all.forEach((t, i) => {
    v.set(t.x, t.y + t.size * 0.35, t.z)
    sc.set(t.size, t.size * 0.9, t.size)
    trunkMesh.setMatrixAt(i, m.compose(v, q, sc))
  })
  for (const mesh of [crownMesh, pineMesh, trunkMesh]) mesh.raycast = () => {}
  scene.add(crownMesh, pineMesh, trunkMesh)
}

// ---- 家 ----
// カノンの絵と360度の動画（2026-11-05）をデフォルメして組む: 1棟の切妻で、三角の面（三日月と柚子の紋章）が庭を向く。
// 黄色い板張りの壁・赤い瓦・左（+X）の屋根に屋根窓・正面の左寄りに白いポーチと青緑の扉・窓辺の花箱・ラベンダーとアジサイ。
// 当たり判定の箱の中心が原点で、正面（庭の側）は -Z。庭（-Z）から見ると +X が左に映る。
const UNIT_BOX = new THREE.BoxGeometry(1, 1, 1)
const UNIT_BALL = new THREE.IcosahedronGeometry(1, 2)
const Q_IDENTITY = new THREE.Quaternion()
const WHITE = new THREE.Color(1, 1, 1)
const ROOF_TILE_COLORS = [0xd65a4e, 0xcc5146, 0xe06a5c, 0xc84c42, 0xd96155]
const BOX_FLOWER_COLORS = [0xff8fab, 0xe8546a, 0xffffff, 0xffc4d6, 0xf7d04a]
const LAVENDER_COLORS = [0x9b7fd4, 0xae94e3, 0x8a6cc6]
const HYDRANGEA_COLORS = [0xfdfcf4, 0xf3f1ff, 0xfffbe6]

// 同じ形・同じ素材の部品を InstancedMesh 1つにまとめる（庭は CPU で描くので、描く回数を減らす）。
// color を渡した部品は、白い素材に1つずつ色を掛けて描く
function makeBatch() {
  const lists = new Map()
  const v = new THREE.Vector3()
  const s = new THREE.Vector3()
  return {
    // frame: 壁などの向きを表す Matrix4（無ければ家の座標そのまま）
    // tag: 'flower' の部品は別の InstancedMesh にまとめ、雪のあいだは隠す
    add(geo, mat, size, pos, { frame = null, quat = null, color = null, tag = '' } = {}) {
      const key = `${geo.uuid}|${mat.uuid}|${tag}`
      if (!lists.has(key)) lists.set(key, { geo, mat, tag, items: [] })
      const m = new THREE.Matrix4().compose(v.set(...pos), quat || Q_IDENTITY, s.set(...size))
      if (frame) m.premultiply(frame)
      lists.get(key).items.push({ m, color: color == null ? null : new THREE.Color(color) })
    },
    build(group) {
      for (const { geo, mat, tag, items } of lists.values()) {
        const mesh = shadowed(new THREE.InstancedMesh(geo, mat, items.length))
        if (tag === 'flower') hideInSnow(mesh)
        const colored = items.some((it) => it.color)
        items.forEach((it, i) => {
          mesh.setMatrixAt(i, it.m)
          if (colored) mesh.setColorAt(i, it.color || WHITE)
        })
        group.add(mesh)
      }
    },
  }
}

// 瓦の屋根の片面。ridge は棟の中心、along は棟の向き、down は軒へ下る向き（どちらも単位ベクトル）。
// trim: 'both' なら棟の両端（ケラバ）に白い破風板、'start' なら along の逆側の端だけ
function addRoofSlope(batch, mats, { ridge, along, down, len, run, trim = 'both', seed }) {
  const ax = along.clone()
  const ay = new THREE.Vector3().crossVectors(down, ax)
  let flip = 1
  if (ay.y < 0) { ax.negate(); ay.negate(); flip = -1 }
  const frame = new THREE.Matrix4().makeBasis(ax, ay, down).setPosition(ridge)
  const rand = seededRandom(seed)
  batch.add(UNIT_BOX, mats.under, [len, 0.16, run], [0, 0, run / 2], { frame })
  // 瓦は段ごとに半枚ずらし、下の縁を少し持ち上げて重なって見せる
  const tileW = 0.72
  const rows = Math.max(1, Math.round(run / 0.5))
  const rw = run / rows
  const tilt = new THREE.Quaternion().setFromEuler(new THREE.Euler(-0.14, 0, 0))
  for (let r = 0; r < rows; r += 1) {
    const z = (r + 0.5) * rw
    for (let x0 = -len / 2 - (r % 2) * tileW * 0.5; x0 < len / 2; x0 += tileW) {
      const a = Math.max(x0, -len / 2)
      const b = Math.min(x0 + tileW, len / 2)
      if (b - a < 0.12) continue
      const color = ROOF_TILE_COLORS[Math.floor(rand() * ROOF_TILE_COLORS.length)]
      batch.add(UNIT_BOX, mats.tile, [b - a - 0.05, 0.13, rw * 1.12], [(a + b) / 2, 0.14, z], { frame, quat: tilt, color })
    }
  }
  const ends = trim === 'both' ? [-1, 1] : trim === 'start' ? [-flip] : []
  // 破風板は瓦より低く・少し内側に置き、正面からも瓦の赤い縁が見えるようにする
  for (const e of ends) batch.add(UNIT_BOX, mats.trim, [0.14, 0.26, run + 0.05], [e * (len / 2 - 0.04), -0.05, run / 2], { frame })
  batch.add(UNIT_BOX, mats.trim, [len, 0.26, 0.14], [0, 0.02, run], { frame }) // 軒先の白い鼻隠し
}

// 五角形（切妻の壁の断面）
function gableShape(half, eave, rise) {
  const s = new THREE.Shape()
  s.moveTo(-half, 0)
  s.lineTo(half, 0)
  s.lineTo(half, eave)
  s.lineTo(0, eave + rise)
  s.lineTo(-half, eave)
  s.closePath()
  return s
}

// 三日月の形: 半径 R の円から、(cx, cy) にずらした半径 r の円をくり抜いた残り。欠けた側が (cx, cy) の向き
function crescentShape(R, r, cx, cy) {
  const d = Math.hypot(cx, cy)
  const a = (R * R - r * r + d * d) / (2 * d) // 原点から2つの交点を結ぶ線までの距離
  const h = Math.sqrt(R * R - a * a)
  const ux = cx / d
  const uy = cy / d
  const p1 = [a * ux - h * uy, a * uy + h * ux]
  const p2 = [a * ux + h * uy, a * uy - h * ux]
  const away = Math.atan2(-cy, -cx) // 太い側の向き
  // from から to へ、away の向きを通る側の弧を点で返す
  const arc = (ox, oy, rad, from, to, n) => {
    const norm = (t) => ((t % (Math.PI * 2)) + Math.PI * 2) % (Math.PI * 2)
    let span = norm(to - from)
    if (norm(away - from) > span) span -= Math.PI * 2
    const pts = []
    for (let i = 0; i <= n; i += 1) {
      const t = from + (span * i) / n
      pts.push([ox + Math.cos(t) * rad, oy + Math.sin(t) * rad])
    }
    return pts
  }
  const outer = arc(0, 0, R, Math.atan2(p1[1], p1[0]), Math.atan2(p2[1], p2[0]), 40)
  const inner = arc(cx, cy, r, Math.atan2(p2[1] - cy, p2[0] - cx), Math.atan2(p1[1] - cy, p1[0] - cx), 32)
  const pts = outer.concat(inner.slice(1, -1))
  const s = new THREE.Shape()
  s.moveTo(...pts[0])
  for (const pt of pts.slice(1)) s.lineTo(...pt)
  s.closePath()
  return s
}

function buildHouse(size) {
  const group = new THREE.Group()
  const G = -size[1] / 2 // 地面の高さ
  const HW = size[0] / 2 // 間口の半分（X）
  const HD = size[2] / 2 // 奥行きの半分（Z）
  const batch = makeBatch()
  const box = (mat, s, p, o) => batch.add(UNIT_BOX, mat, s, p, o)
  const ball = (mat, r, p, o) => batch.add(UNIT_BALL, mat, Array.isArray(r) ? r : [r, r, r], p, o)

  const wallMat = toon(0xf9e6a6)
  const battenMat = toon(0xfdf1c8)
  const trim = toon(0xffffff)
  const stone = toon(0xcfc5b4)
  const wood = toon(0x9b6b45)
  const copper = toon(0x9a5a3a)
  const leaf = toon(0x5fa64a)
  const leafDark = toon(0x4f9440)
  const stem = toon(0x6a9a52)
  const tint = toon(0xffffff) // 花や瓦など、1つずつ色を持たせる部品
  const glass = nightGlow(toon(0xffe6a8, { emissive: 0xffc35a, emissiveIntensity: 0.5 }), 0.35, 1.0)
  const lampGlass = nightGlow(toon(0xfff0b0, { emissive: 0xffcf6a, emissiveIntensity: 0.9 }), 0.25, 1.4)
  const curtain = toon(0xfff7e8)
  const iron = toon(0x3a3532)
  const roofMats = { tile: tint, under: toon(0x9c3f37), trim }
  const ridgeMat = toon(0xb34a40)

  // 1棟の切妻。棟は前後（Z）に通り、三角の面が庭（-Z）と裏を向く
  const eave = 4.6 // 壁の高さ
  const pitch = THREE.MathUtils.degToRad(47)
  const tanP = Math.tan(pitch)
  const cosP = Math.cos(pitch)
  const sinP = Math.sin(pitch)
  const rise = HW * tanP
  const ohSide = 0.65 // 横の軒の出
  const ohGable = 0.45 // 切妻の側の屋根の出
  const roofY = (x) => G + eave + (HW - Math.abs(x)) * tanP // 壁の外の面での屋根の高さ

  const wGeo = new THREE.ExtrudeGeometry(gableShape(HW, eave, rise), { depth: HD * 2, bevelEnabled: false })
  wGeo.translate(0, G, -HD)
  group.add(shadowed(new THREE.Mesh(wGeo, wallMat)))

  // 土台の石
  box(stone, [HW * 2 + 0.3, 0.6, HD * 2 + 0.3], [0, G + 0.3, 0])

  // 板張りの縦の目板
  const b0 = G + 0.6
  const batten = (x, z, top, alongX) => {
    if (top - b0 < 0.2) return
    box(battenMat, alongX ? [0.1, top - b0, 0.07] : [0.07, top - b0, 0.1], [x, (top + b0) / 2, z])
  }
  for (let x = -HW + 0.35; x < HW - 0.2; x += 0.62) {
    const top = roofY(x) - 0.15
    batten(x, -HD - 0.035, top, true)
    batten(x, HD + 0.035, top, true)
  }
  for (let z = -HD + 0.35; z < HD - 0.2; z += 0.62) {
    batten(HW + 0.035, z, G + eave, false)
    batten(-HW - 0.035, z, G + eave, false)
  }

  // 角の白い板と、切妻の三角の下の白い帯
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) box(trim, [0.24, eave - 0.55, 0.24], [sx * (HW + 0.02), G + (eave + 0.6) / 2, sz * (HD + 0.02)])
  for (const sz of [-1, 1]) box(trim, [HW * 2 + 0.1, 0.22, 0.12], [0, G + eave, sz * (HD + 0.06)])
  for (const sx of [-1, 1]) box(trim, [0.12, 0.22, HD * 2 + 0.1], [sx * (HW + 0.06), G + eave - 0.1, 0])

  // 屋根
  const rLen = HD * 2 + ohGable * 2
  const ridge = new THREE.Vector3(0, G + eave + rise + 0.12, 0)
  const run = (HW + ohSide) / cosP
  for (const sx of [1, -1]) {
    addRoofSlope(batch, roofMats, { ridge, along: new THREE.Vector3(0, 0, 1), down: new THREE.Vector3(sx * cosP, -sinP, 0), len: rLen, run, seed: `roof${sx}` })
  }
  box(ridgeMat, [0.5, 0.3, rLen + 0.15], [0, ridge.y + 0.2, 0])

  // 雨どいと縦の樋（銅色）
  const gutterY = ridge.y - (HW + ohSide) * tanP - 0.2
  for (const sx of [-1, 1]) {
    const gx = sx * (HW + ohSide + 0.02)
    box(copper, [0.2, 0.16, rLen], [gx, gutterY, 0])
    for (const sz of [-1, 1]) {
      const pz = sz * (HD - 0.3)
      const px = sx * (HW + 0.2)
      box(copper, [0.13, gutterY - G - 0.3, 0.13], [px, (gutterY + G + 0.3) / 2, pz])
      box(copper, [Math.abs(gx - px) + 0.1, 0.13, 0.13], [(gx + px) / 2, gutterY - 0.05, pz])
    }
  }

  // 左（+X）の屋根窓
  const DZ = -0.4
  const D = { front: HW - 0.45, half: 1.15, bottom: G + 5.0, eave: G + 6.95, rise: 0.9 }
  const dBack = 1.2 // 屋根の中へ潜るところまで
  const dGeo = new THREE.ExtrudeGeometry(gableShape(D.half, D.eave - D.bottom, D.rise), { depth: D.front - dBack, bevelEnabled: false })
  dGeo.rotateY(Math.PI / 2) // 押し出しの向きを +X に
  dGeo.translate(dBack, D.bottom, DZ)
  group.add(shadowed(new THREE.Mesh(dGeo, wallMat)))
  {
    const dLen = D.front + 0.3 - dBack
    for (const sz of [1, -1]) {
      const down = new THREE.Vector3(0, -D.rise, sz * D.half).normalize()
      addRoofSlope(batch, roofMats, { ridge: new THREE.Vector3(dBack + dLen / 2, D.eave + D.rise + 0.1, DZ), along: new THREE.Vector3(-1, 0, 0), down, len: dLen, run: (D.half + 0.25) / Math.abs(down.z), trim: 'start', seed: `roofD${sz}` })
    }
    box(ridgeMat, [dLen + 0.05, 0.24, 0.34], [dBack + dLen / 2, D.eave + D.rise + 0.25, DZ])
    for (const sz of [-1, 1]) box(trim, [0.16, D.eave - D.bottom, 0.16], [D.front + 0.02, (D.eave + D.bottom) / 2, DZ + sz * D.half])
  }

  // 煙突（屋根窓の奥、棟の近く）
  const brick = toon(0xb8735c)
  const brickDark = toon(0x93584a)
  const chX = 0.9
  const chZ = DZ
  const chTop = ridge.y + 1.7
  box(brick, [0.95, chTop - G - 7.2, 0.95], [chX, (chTop + G + 7.2) / 2, chZ])
  for (const dy of [-1.3, -0.75, -0.2]) box(brickDark, [0.97, 0.08, 0.97], [chX, chTop + dy, chZ])
  box(brickDark, [1.25, 0.3, 1.25], [chX, chTop + 0.15, chZ])

  // 窓: (x, y, z) は壁の面の上の窓の中心。yaw は外向きの向き（正面 π・裏 0・左 +X は π/2・右 -X は -π/2）
  const addWindow = (x, y, z, yaw, w, hh, { flowers = true, seed = `win:${x}:${z}` } = {}) => {
    const frame = new THREE.Matrix4().makeRotationY(yaw).setPosition(x, y, z)
    const o = { frame }
    box(glass, [w, hh, 0.04], [0, 0, 0.09], o)
    for (const sx of [-1, 1]) box(curtain, [w * 0.24, hh * 0.9, 0.03], [sx * w * 0.36, 0.02, 0.125], o)
    box(trim, [0.08, hh, 0.07], [0, 0, 0.14], o)
    box(trim, [w, 0.08, 0.07], [0, hh * 0.1, 0.14], o)
    for (const sy of [-1, 1]) box(trim, [w + 0.36, 0.18, 0.16], [0, sy * (hh / 2 + 0.09), 0.08], o)
    for (const sx of [-1, 1]) box(trim, [0.18, hh, 0.16], [sx * (w / 2 + 0.09), 0, 0.08], o)
    box(trim, [w + 0.55, 0.12, 0.28], [0, -hh / 2 - 0.22, 0.14], o)
    if (!flowers) return
    const fy = -hh / 2 - 0.5
    box(wood, [w + 0.25, 0.36, 0.36], [0, fy, 0.32], o)
    const rand = seededRandom(seed)
    const n = Math.round(w / 0.24)
    for (let i = 0; i < n; i += 1) {
      const fx = -w / 2 + 0.05 + ((i + 0.5) * (w - 0.1)) / n
      ball(leaf, 0.15, [fx, fy + 0.22, 0.32 + (rand() - 0.5) * 0.12], o)
      ball(tint, 0.12, [fx + (rand() - 0.5) * 0.08, fy + 0.34 + rand() * 0.08, 0.36 + (rand() - 0.5) * 0.12], { frame, color: BOX_FLOWER_COLORS[Math.floor(rand() * BOX_FLOWER_COLORS.length)], tag: 'flower' })
    }
  }
  const front = Math.PI
  addWindow(0, G + 6.25, -HD, front, 2.0, 1.35)
  addWindow(-2.4, G + 2.6, -HD, front, 1.6, 1.7)
  addWindow(HW, G + 2.55, -2.5, Math.PI / 2, 1.7, 1.6)
  addWindow(HW, G + 2.55, 2.4, Math.PI / 2, 1.7, 1.6)
  addWindow(D.front, G + 6.2, DZ, Math.PI / 2, 1.0, 0.9, { flowers: false })
  addWindow(-HW, G + 2.55, -2.2, -Math.PI / 2, 1.7, 1.6)
  addWindow(-HW, G + 2.55, 2.4, -Math.PI / 2, 1.7, 1.6)
  addWindow(0, G + 6.1, HD, 0, 1.2, 1.0, { flowers: false })
  addWindow(0, G + 2.6, HD, 0, 1.7, 1.6)

  // 三日月と柚子の紋章（切妻のてっぺん）。中の座標は庭から見た向き（右が +x、手前が +z）
  const emblem = new THREE.Group()
  emblem.position.set(0, G + 7.95, -HD - 0.02)
  emblem.rotation.y = Math.PI
  group.add(emblem)
  const moonGeo = new THREE.ExtrudeGeometry(crescentShape(0.7, 0.56, 0.3, 0.18), { depth: 0.06, bevelEnabled: true, bevelThickness: 0.07, bevelSize: 0.05, bevelSegments: 3, curveSegments: 6 })
  const moon = shadowed(new THREE.Mesh(moonGeo, toon(0xf8d84a, { emissive: 0x7a5a00, emissiveIntensity: 0.35 })))
  moon.position.z = 0.08
  emblem.add(moon)
  const yuzu = shadowed(new THREE.Mesh(UNIT_BALL, toon(0xfbd030, { emissive: 0x7a5200, emissiveIntensity: 0.3 })))
  yuzu.scale.set(0.29, 0.27, 0.21)
  yuzu.position.set(0.31, -0.05, 0.24)
  emblem.add(yuzu)
  const yuzuStem = shadowed(new THREE.Mesh(UNIT_BOX, toon(0x6b4a2e)))
  yuzuStem.scale.set(0.04, 0.16, 0.04)
  yuzuStem.position.set(0.28, 0.25, 0.3)
  yuzuStem.rotation.z = 0.35
  emblem.add(yuzuStem)
  const yuzuLeaf = shadowed(new THREE.Mesh(UNIT_BALL, toon(0x4caf50)))
  yuzuLeaf.scale.set(0.15, 0.065, 0.03)
  yuzuLeaf.position.set(0.42, 0.33, 0.3)
  yuzuLeaf.rotation.z = 0.35
  emblem.add(yuzuLeaf)

  // ポーチ: 庭から見て左（+X）寄り。石の床と段・白い柱・小さな切妻屋根
  const PX = HW - 2.35 // ポーチの中心
  const DX = PX - 0.45 // 扉の中心
  const deckTop = G + 0.55
  const pz1 = -HD - 1.75 // ポーチの床の前の端
  const postZ = pz1 + 0.25
  const postHalf = 1.95
  const pHalf = 2.25
  const pEave = G + 3.9
  const pAng = THREE.MathUtils.degToRad(40)
  const pRise = pHalf * Math.tan(pAng)

  // 扉（青緑・上に窓とリース）
  const dw = 1.4
  const dh = 2.75
  const doorFrame = new THREE.Matrix4().makeRotationY(front).setPosition(DX, deckTop, -HD)
  const fo = { frame: doorFrame }
  const teal = toon(0x4f918c)
  const tealDark = toon(0x3f7d78)
  box(teal, [dw, dh, 0.1], [0, dh / 2, 0.1], fo)
  for (const sx of [-1, 1]) box(tealDark, [dw * 0.34, dh * 0.3, 0.04], [sx * dw * 0.23, dh * 0.23, 0.17], fo)
  box(glass, [dw * 0.62, dh * 0.28, 0.04], [0, dh * 0.74, 0.17], fo)
  box(teal, [0.07, dh * 0.28, 0.05], [0, dh * 0.74, 0.2], fo)
  box(teal, [dw * 0.62, 0.07, 0.05], [0, dh * 0.74, 0.2], fo)
  for (const sx of [-1, 1]) box(trim, [0.2, dh + 0.2, 0.18], [sx * (dw / 2 + 0.1), (dh + 0.2) / 2, 0.09], fo)
  box(trim, [dw + 0.4, 0.22, 0.18], [0, dh + 0.2, 0.09], fo)
  ball(toon(0xe2b23c), 0.08, [dw * 0.36, dh * 0.47, 0.2], fo)
  const wreathY = deckTop + dh * 0.5
  const wreath = shadowed(new THREE.Mesh(new THREE.TorusGeometry(0.26, 0.08, 8, 20), leafDark))
  wreath.position.set(DX, wreathY, -HD - 0.25)
  group.add(wreath)
  for (let i = 0; i < 5; i += 1) {
    const a = (i / 5) * Math.PI * 2 + 0.4
    ball(tint, 0.05, [DX + Math.cos(a) * 0.26, wreathY + Math.sin(a) * 0.26, -HD - 0.33], { color: 0xd9534f })
  }

  // 扉の横（庭から見て左）のランプ
  const lampX = DX + 1.3
  const lampY = deckTop + 2.25
  box(iron, [0.07, 0.07, 0.3], [lampX, lampY + 0.12, -HD - 0.15])
  box(lampGlass, [0.22, 0.3, 0.22], [lampX, lampY - 0.05, -HD - 0.32])
  box(iron, [0.28, 0.05, 0.28], [lampX, lampY - 0.22, -HD - 0.32])
  const lampCap = shadowed(new THREE.Mesh(new THREE.ConeGeometry(0.22, 0.2, 4), iron))
  lampCap.rotation.y = Math.PI / 4
  lampCap.position.set(lampX, lampY + 0.2, -HD - 0.32)
  group.add(lampCap)
  nightLamp(group, lampX, lampY - 0.15, -HD - 0.75)

  const deckD = -pz1 - HD
  box(stone, [postHalf * 2 + 0.4, 0.55, deckD], [PX, G + 0.275, -HD - deckD / 2])
  box(stone, [postHalf * 2 - 0.2, 0.37, 0.55], [PX, G + 0.185, pz1 - 0.275])
  box(stone, [postHalf * 2 + 0.1, 0.18, 0.55], [PX, G + 0.09, pz1 - 0.8])
  for (const sx of [-1, 1]) {
    const px = PX + sx * postHalf
    box(trim, [0.24, pEave - deckTop, 0.24], [px, (pEave + deckTop) / 2, postZ])
    box(trim, [0.2, pEave - deckTop, 0.1], [px, (pEave + deckTop) / 2, -HD - 0.06])
    box(trim, [0.2, 0.22, deckD], [px, pEave - 0.11, -HD - deckD / 2])
    // 柱と梁のあいだの斜めの支え
    box(trim, [0.1, 0.75, 0.12], [px - sx * 0.27, pEave - 0.48, postZ], { quat: new THREE.Quaternion().setFromEuler(new THREE.Euler(0, 0, sx * Math.PI / 4)) })
  }
  box(trim, [postHalf * 2 + 0.3, 0.22, 0.2], [PX, pEave - 0.11, postZ])
  const pLen = deckD + 0.35
  const pCz = -HD - pLen / 2
  const pRidge = new THREE.Vector3(PX, pEave + pRise + 0.1, pCz)
  for (const sx of [1, -1]) {
    addRoofSlope(batch, roofMats, { ridge: pRidge, along: new THREE.Vector3(0, 0, 1), down: new THREE.Vector3(sx * Math.cos(pAng), -Math.sin(pAng), 0), len: pLen, run: (pHalf + 0.3) / Math.cos(pAng), trim: 'start', seed: `roofP${sx}` })
  }
  box(ridgeMat, [0.4, 0.26, pLen + 0.05], [PX, pRidge.y + 0.17, pCz])
  // ポーチの切妻の三角と、白い梁の飾り
  const pGable = new THREE.Shape()
  pGable.moveTo(-pHalf, 0)
  pGable.lineTo(pHalf, 0)
  pGable.lineTo(0, pRise)
  pGable.closePath()
  const pGeo = new THREE.ExtrudeGeometry(pGable, { depth: 0.06, bevelEnabled: false })
  pGeo.translate(PX, pEave, postZ - 0.13)
  group.add(shadowed(new THREE.Mesh(pGeo, toon(0xfbf1d6))))
  const tz = postZ - 0.17
  box(trim, [0.14, pRise - 0.25, 0.1], [PX, pEave + (pRise - 0.25) / 2, tz])
  for (const sx of [-1, 1]) {
    const ax = PX + sx * 1.15
    const ay = pEave + 0.05
    const by = pEave + pRise * 0.62
    const len = Math.hypot(PX - ax, by - ay)
    const ang = Math.atan2(by - ay, PX - ax) - Math.PI / 2
    box(trim, [0.11, len, 0.09], [(ax + PX) / 2, (ay + by) / 2, tz], { quat: new THREE.Quaternion().setFromEuler(new THREE.Euler(0, 0, ang)) })
  }

  // 壁ぎわのラベンダーとアジサイ
  const lavender = (x, z, seed, s = 1, baseY = G) => {
    const rand = seededRandom(seed)
    ball(leaf, [0.42 * s, 0.22 * s, 0.42 * s], [x, baseY + 0.12 * s, z])
    const up = new THREE.Vector3()
    for (let i = 0; i < 11; i += 1) {
      const a = rand() * Math.PI * 2
      const r = rand() * 0.3 * s
      const lean = new THREE.Quaternion().setFromEuler(new THREE.Euler((rand() - 0.5) * 0.5, 0, (rand() - 0.5) * 0.5))
      const hgt = (0.55 + rand() * 0.3) * s
      const px = x + Math.cos(a) * r
      const pz = z + Math.sin(a) * r
      up.set(0, 1, 0).applyQuaternion(lean)
      box(stem, [0.035, hgt, 0.035], [px + up.x * hgt / 2, baseY + up.y * hgt / 2, pz + up.z * hgt / 2], { quat: lean, tag: 'flower' })
      ball(tint, [0.06 * s, 0.17 * s, 0.06 * s], [px + up.x * (hgt + 0.08), baseY + up.y * (hgt + 0.08), pz + up.z * (hgt + 0.08)], { quat: lean, color: LAVENDER_COLORS[Math.floor(rand() * LAVENDER_COLORS.length)], tag: 'flower' })
    }
  }
  const hydrangea = (x, z, seed, s = 1, baseY = G) => {
    const rand = seededRandom(seed)
    const cy = baseY + 0.45 * s
    ball(leafDark, [0.6 * s, 0.5 * s, 0.6 * s], [x, cy, z])
    for (let i = 0; i < 9; i += 1) {
      const a = rand() * Math.PI * 2
      const el = 0.3 + rand() * 0.9
      ball(tint, 0.22 * s, [x + Math.cos(el) * Math.cos(a) * 0.5 * s, cy + Math.sin(el) * 0.42 * s, z + Math.cos(el) * Math.sin(a) * 0.5 * s], { color: HYDRANGEA_COLORS[i % HYDRANGEA_COLORS.length], tag: 'flower' })
    }
  }
  // 正面の右（-X）の窓の下
  lavender(-1.0, -HD - 0.6, 'lav4', 0.9)
  lavender(-2.4, -HD - 0.6, 'lav5')
  lavender(-3.6, -HD - 0.55, 'lav6', 0.9)
  hydrangea(-HW - 0.2, -HD - 0.75, 'hyd3')
  // 左（+X）の壁ぎわ
  hydrangea(HW + 0.75, -HD + 0.5, 'hyd1', 0.85)
  lavender(HW + 0.6, -2.5, 'lav1', 0.9)
  lavender(HW + 0.6, -0.1, 'lav2')
  lavender(HW + 0.6, 2.4, 'lav3', 0.9)
  hydrangea(HW + 0.75, HD - 0.6, 'hyd2', 0.85)
  // ポーチの上の鉢
  for (const [sx, kind] of [[1, 'lav'], [-1, 'hyd']]) {
    const px = PX + sx * 1.45
    const pzp = pz1 + 0.6
    box(toon(0xb9774f), [0.55, 0.5, 0.55], [px, deckTop + 0.25, pzp])
    if (kind === 'lav') lavender(px, pzp, 'potlav', 0.7, deckTop + 0.45)
    else hydrangea(px, pzp, 'pothyd', 0.6, deckTop + 0.35)
  }

  batch.build(group)
  return group
}

// 看板「Crescent Grove」の板の絵（両面同じ）
function makeSignTexture() {
  const c = document.createElement('canvas')
  c.width = 512
  c.height = 384
  const g = c.getContext('2d')
  g.fillStyle = '#c4955f'
  g.fillRect(0, 0, 512, 384)
  const rand = seededRandom('signwood')
  g.strokeStyle = 'rgba(110, 70, 35, 0.22)'
  g.lineWidth = 3
  for (let i = 0; i < 16; i += 1) {
    const y = 20 + rand() * 344
    g.beginPath()
    g.moveTo(0, y)
    g.bezierCurveTo(170, y + (rand() - 0.5) * 24, 340, y + (rand() - 0.5) * 24, 512, y + (rand() - 0.5) * 12)
    g.stroke()
  }
  g.strokeStyle = '#7a5230'
  g.lineWidth = 18
  g.strokeRect(9, 9, 494, 366)
  // 三日月（大きい円から木の色の円を抜く）と柚子
  g.fillStyle = '#f2c53d'
  g.beginPath()
  g.arc(250, 108, 62, 0, Math.PI * 2)
  g.fill()
  g.fillStyle = '#c4955f'
  g.beginPath()
  g.arc(280, 94, 52, 0, Math.PI * 2)
  g.fill()
  g.fillStyle = '#f7b928'
  g.beginPath()
  g.arc(280, 116, 26, 0, Math.PI * 2)
  g.fill()
  g.fillStyle = '#5c9b45'
  g.beginPath()
  g.ellipse(296, 86, 14, 7, -0.5, 0, Math.PI * 2)
  g.fill()
  g.fillStyle = '#4a2f1a'
  g.textAlign = 'center'
  g.font = 'bold 76px Georgia, "Times New Roman", serif'
  g.fillText('Crescent', 256, 250)
  g.fillText('Grove', 256, 334)
  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  return tex
}

// 看板: 柱から腕を出して、鎖で板を下げる。腕の先に小さなランタン。当たり判定は柱だけ
function buildSign(size) {
  const group = new THREE.Group()
  const h = size[1]
  const post = toon(0x7b5a3d)
  const iron = toon(0x3a3532)
  const armY = h / 2 - 0.1
  const pole = shadowed(new THREE.Mesh(new THREE.BoxGeometry(0.34, h + 0.15, 0.34), post))
  pole.position.y = 0.075
  group.add(pole)
  const arm = shadowed(new THREE.Mesh(new THREE.BoxGeometry(2.3, 0.2, 0.2), post))
  arm.position.set(-1.05, armY, 0)
  group.add(arm)
  const brace = shadowed(new THREE.Mesh(new THREE.BoxGeometry(0.14, 0.55, 0.14), post))
  brace.position.set(-0.2, armY - 0.27, 0)
  brace.rotation.z = -Math.PI / 4
  group.add(brace)
  const face = toon(0xffffff, { map: makeSignTexture() })
  const side = toon(0xa87a4c)
  const board = shadowed(new THREE.Mesh(new THREE.BoxGeometry(1.75, 1.3, 0.12), [side, side, side, side, face, face]))
  const boardY = armY - 0.1 - 0.3 - 0.65
  board.position.set(-1.05, boardY, 0)
  group.add(board)
  for (const dx of [-0.65, 0.65]) {
    const chain = new THREE.Mesh(new THREE.BoxGeometry(0.04, 0.32, 0.04), iron)
    chain.position.set(-1.05 + dx, armY - 0.26, 0)
    group.add(chain)
  }
  const hook = new THREE.Mesh(new THREE.BoxGeometry(0.04, 0.22, 0.04), iron)
  hook.position.set(-2.05, armY - 0.2, 0)
  group.add(hook)
  const lamp = new THREE.Mesh(new THREE.BoxGeometry(0.22, 0.3, 0.22), toon(0xfff0b0, { emissive: 0xffcf6a, emissiveIntensity: 0.9 }))
  lamp.position.set(-2.05, armY - 0.47, 0)
  group.add(lamp)
  nightLamp(group, -2.05, armY - 0.75, 0, 4, 7)
  const cap = shadowed(new THREE.Mesh(new THREE.ConeGeometry(0.2, 0.18, 4), iron))
  cap.rotation.y = Math.PI / 4
  cap.position.set(-2.05, armY - 0.24, 0)
  group.add(cap)
  return group
}

const FLOWER_COLORS = [0xff8fab, 0xffc4d6, 0xfff07c, 0xc8a2ff, 0xffffff, 0xff9f68]
const FLOWER_STEM_GEO = new THREE.CylinderGeometry(0.035, 0.035, 0.5, 5)
const FLOWER_PETAL_GEO = new THREE.SphereGeometry(0.09, 8, 6)
const FLOWER_CENTER_GEO = new THREE.SphereGeometry(0.07, 8, 6)

function buildFlower(color, rand) {
  const group = new THREE.Group()
  const stem = new THREE.Mesh(FLOWER_STEM_GEO, toon(0x5fae4a))
  stem.position.y = 0.25
  group.add(stem)
  const head = new THREE.Group()
  head.position.y = 0.52
  const petals = 5
  for (let i = 0; i < petals; i += 1) {
    const a = (i / petals) * Math.PI * 2
    const petal = shadowed(new THREE.Mesh(FLOWER_PETAL_GEO, toon(color)), true, false)
    petal.position.set(Math.cos(a) * 0.1, 0, Math.sin(a) * 0.1)
    petal.scale.y = 0.6
    head.add(petal)
  }
  head.add(new THREE.Mesh(FLOWER_CENTER_GEO, toon(0xffd34e)))
  head.rotation.x = (rand() - 0.5) * 0.4
  group.add(head)
  group.scale.setScalar(0.9 + rand() * 0.4)
  return group
}

function buildFlowerBed(size, seed) {
  const group = new THREE.Group()
  const [w, h, d] = size
  const wood = toon(0xc08552)
  const t = 0.22
  for (const [sx, sz, px, pz] of [[w, t, 0, d / 2 - t / 2], [w, t, 0, -d / 2 + t / 2], [t, d, w / 2 - t / 2, 0], [t, d, -w / 2 + t / 2, 0]]) {
    const plank = shadowed(new THREE.Mesh(new THREE.BoxGeometry(sx, h, sz), wood))
    plank.position.set(px, 0, pz)
    group.add(plank)
  }
  const soil = shadowed(new THREE.Mesh(new THREE.BoxGeometry(w - t * 2, h * 0.8, d - t * 2), toon(0x7a5236)), false, true)
  group.add(soil)
  const rand = seededRandom(seed)
  const step = 0.55
  for (let x = -w / 2 + 0.5; x <= w / 2 - 0.45; x += step) {
    for (let z = -d / 2 + 0.5; z <= d / 2 - 0.45; z += step) {
      const flower = hideInSnow(buildFlower(FLOWER_COLORS[Math.floor(rand() * FLOWER_COLORS.length)], rand))
      flower.position.set(x + (rand() - 0.5) * 0.15, h * 0.4, z + (rand() - 0.5) * 0.15)
      group.add(flower)
    }
  }
  return group
}

function buildTree(size, seed) {
  const group = new THREE.Group()
  const rand = seededRandom(seed)
  const [, h] = size
  const trunk = shadowed(new THREE.Mesh(new THREE.CylinderGeometry(0.38, 0.52, h, 8), toon(0x9b6b43)))
  group.add(trunk)
  const greens = [0x6cc551, 0x7fd36a, 0x5bb548, 0x8ddc6f]
  const blobs = 4 + Math.floor(rand() * 3)
  for (let i = 0; i < blobs; i += 1) {
    const r = 1.4 + rand() * 0.9
    const blob = shadowed(new THREE.Mesh(new THREE.IcosahedronGeometry(r, 1), toon(greens[Math.floor(rand() * greens.length)], { flatShading: true })))
    const a = rand() * Math.PI * 2
    const spread = i === 0 ? 0 : 1.1 + rand() * 0.6
    blob.position.set(Math.cos(a) * spread, h / 2 + 1.2 + rand() * 1.6, Math.sin(a) * spread)
    group.add(blob)
  }
  return group
}

function buildBush(size, seed) {
  const group = new THREE.Group()
  const rand = seededRandom(seed)
  const greens = [0x74c95a, 0x66bd4f, 0x86d66c]
  for (let i = 0; i < 4; i += 1) {
    const r = size[1] * (0.45 + rand() * 0.2)
    const blob = shadowed(new THREE.Mesh(new THREE.IcosahedronGeometry(r, 3), toon(greens[i % greens.length])))
    blob.position.set((rand() - 0.5) * size[0] * 0.5, -size[1] / 2 + r * 0.9, (rand() - 0.5) * size[2] * 0.5)
    group.add(blob)
  }
  for (let i = 0; i < 6; i += 1) {
    const dot = hideInSnow(new THREE.Mesh(FLOWER_PETAL_GEO, toon(rand() < 0.5 ? 0xffffff : 0xffb3c7)))
    const a = rand() * Math.PI * 2
    dot.position.set(Math.cos(a) * size[0] * 0.4, rand() * size[1] * 0.4, Math.sin(a) * size[2] * 0.4)
    group.add(dot)
  }
  return group
}

function buildPond(size, seed) {
  const group = new THREE.Group()
  const rand = seededRandom(seed)
  const rx = size[0] / 2
  const rz = size[2] / 2
  // 水は透かさない（透かすと下の芝生の格子が水の中に見えていた。2026-11-07 カノン）。雪も積もらせない
  const water = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 0.06, 40), toon(0x74c2ec, { noSnow: true }))
  water.scale.set(rx, 1, rz)
  water.receiveShadow = true
  group.add(water)
  const stones = 22
  for (let i = 0; i < stones; i += 1) {
    const a = (i / stones) * Math.PI * 2
    const s = 0.45 + rand() * 0.3
    const stone = shadowed(new THREE.Mesh(new THREE.DodecahedronGeometry(s, 0), toon(rand() < 0.5 ? 0xd8d4cc : 0xc4beb4, { flatShading: true })))
    stone.position.set(Math.cos(a) * (rx + 0.2), 0.05, Math.sin(a) * (rz + 0.2))
    stone.scale.y = 0.55
    group.add(stone)
  }
  // 睡蓮の葉は重ならないように置く（池の縁の石にもかからない内側で、ほかの葉と葉一枚分以上あける）
  const PAD_R = 0.45
  const pads = []
  for (let tries = 0; pads.length < 4 && tries < 200; tries += 1) {
    const x = (rand() * 2 - 1) * (rx - 1.0)
    const z = (rand() * 2 - 1) * (rz - 1.0)
    if ((x / (rx - 0.9)) ** 2 + (z / (rz - 0.9)) ** 2 > 1) continue
    if (pads.some(([px, pz]) => Math.hypot(px - x, pz - z) < PAD_R * 2 + 0.35)) continue
    pads.push([x, z])
    const pad = new THREE.Mesh(new THREE.CylinderGeometry(PAD_R, PAD_R, 0.04, 14, 1, false, 0.3, Math.PI * 1.8), toon(0x5fbf63))
    pad.position.set(x, 0.06, z)
    pad.rotation.y = rand() * Math.PI * 2
    group.add(pad)
  }
  return group
}

function buildBench(size) {
  const group = new THREE.Group()
  const [w, h, d] = size
  const wood = toon(0xd08f5a)
  const leg = toon(0x8a5a3a)
  for (let i = 0; i < 3; i += 1) {
    const plank = shadowed(new THREE.Mesh(new THREE.BoxGeometry(w, 0.12, d / 3 - 0.06), wood))
    plank.position.set(0, h / 2 - 0.06, -d / 3 + i * (d / 3))
    group.add(plank)
  }
  for (const x of [-w / 2 + 0.25, w / 2 - 0.25]) {
    const l = shadowed(new THREE.Mesh(new THREE.BoxGeometry(0.2, h - 0.12, d * 0.9), leg))
    l.position.set(x, -0.06, 0)
    group.add(l)
  }
  const back = shadowed(new THREE.Mesh(new THREE.BoxGeometry(w, 0.7, 0.12), wood))
  back.position.set(0, h / 2 + 0.4, d / 2 - 0.06)
  group.add(back)
  return group
}

// 物置（Shed）: 板張りの小屋に切妻の赤い屋根。扉は -X（庭の真ん中の側）の面。当たり判定の箱（壁）が中心
function buildShed(size) {
  const group = new THREE.Group()
  const [w, h, d] = size
  const walls = shadowed(new THREE.Mesh(new RoundedBoxGeometry(w, h, d, 2, 0.06), toon(0xe9d3ae)))
  group.add(walls)
  // 板張りの目地（横の細い帯）
  const seam = toon(0xcfb48c)
  for (let i = 1; i < 5; i += 1) {
    const band = new THREE.Mesh(new THREE.BoxGeometry(w + 0.02, 0.04, d + 0.02), seam)
    band.position.y = -h / 2 + (h * i) / 5
    group.add(band)
  }
  // 切妻の屋根（棟は z の向き。軒を少し張り出す）
  const over = 0.25
  const roofH = 0.95
  const shape = new THREE.Shape()
  shape.moveTo(-w / 2 - over, 0)
  shape.lineTo(w / 2 + over, 0)
  shape.lineTo(0, roofH)
  shape.lineTo(-w / 2 - over, 0)
  const roofGeo = new THREE.ExtrudeGeometry(shape, { depth: d + over * 2, bevelEnabled: false })
  roofGeo.translate(0, 0, -(d + over * 2) / 2)
  const roof = shadowed(new THREE.Mesh(roofGeo, toon(0xc0574c)))
  roof.position.y = h / 2
  group.add(roof)
  // 扉と取っ手
  const door = shadowed(new THREE.Mesh(new THREE.BoxGeometry(0.08, h * 0.74, d * 0.42), toon(0x8a5a3a)))
  door.position.set(-w / 2 - 0.03, -h / 2 + h * 0.37, 0)
  group.add(door)
  const knob = new THREE.Mesh(new THREE.SphereGeometry(0.06, 8, 6), toon(0xe8c04a))
  knob.position.set(-w / 2 - 0.1, -h / 2 + h * 0.38, d * 0.13)
  group.add(knob)
  // 小さな窓（+Z の面）
  const win = new THREE.Mesh(new THREE.BoxGeometry(w * 0.32, h * 0.26, 0.06), toon(0xfff2c0))
  win.position.set(0, h * 0.12, d / 2 + 0.02)
  group.add(win)
  return group
}

// 柵: カノンの絵に合わせた、雨風に晒れた太い角材（当たり判定の箱より少し太く・高く見せる）
const FENCE_POST_GEO = new RoundedBoxGeometry(0.62, 1.85, 0.62, 2, 0.08)
function buildFencePost() {
  const post = shadowed(new THREE.Mesh(FENCE_POST_GEO, toon(0xa07f5c)))
  post.position.y = 0.125
  const group = new THREE.Group()
  group.add(post)
  return group
}

function buildFenceRail(size) {
  const alongX = size[0] > size[2]
  const len = Math.max(size[0], size[2])
  const geo = new RoundedBoxGeometry(alongX ? len : 0.2, 0.3, alongX ? 0.2 : len, 2, 0.06)
  return shadowed(new THREE.Mesh(geo, toon(0xb39573)))
}

function createGardenVisual(entity, role, size) {
  const seed = String(entity.attributes?.PropSeed || entity.name || entity.id)
  if (role === 'Meadow') return buildMeadow(size, seed)
  if (role === 'Lawn') return buildLawnTiles(size, seed)
  if (role === 'House') return buildHouse(size)
  if (role === 'Hidden') return new THREE.Group() // 当たり判定だけの部品（家の屋根のくさびなど）
  if (role === 'PathStone') {
    const mesh = new THREE.Mesh(new THREE.CylinderGeometry(size[0] / 2, size[0] / 2 + 0.05, size[1], 9), toon(0xebe3d3))
    mesh.receiveShadow = true
    return mesh
  }
  if (role === 'FencePost') return buildFencePost(size)
  if (role === 'FenceRail') return buildFenceRail(size)
  if (role === 'Sign') {
    // 腕を +X（飛び石の側）へ向ける。板は両面同じ絵なので、反転ではなく回して向きを変える
    const outer = new THREE.Group()
    const sign = buildSign(size)
    sign.rotation.y = Math.PI
    outer.add(sign)
    return outer
  }
  if (role === 'Tree') {
    const rand = seededRandom(`${seed}:prop`)
    const variant = Math.floor(rand() * 3)
    return useProp(buildTree(size, seed), `tree_${variant}`, rand() * Math.PI * 2)
  }
  if (role === 'Bush') return buildBush(size, seed)
  if (role === 'FlowerBed') return buildFlowerBed(size, seed)
  if (role === 'Pond') return buildPond(size, seed)
  if (role === 'Bench') return useProp(buildBench(size), 'bench')
  if (role === 'Shed') return buildShed(size)
  return null
}

// ---- 庭用ここまで ----

function createEntityVisual(entity) {
  const role = (entity.render && entity.render.role) || entity.name || ''
  const size = entity.size || [1, 1, 1]
  const modelUrl = resolveEntityModelUrl(entity)
  const color = resolveEntityColorHex(entity)

  if (modelUrl) {
    const root = new THREE.Group()
    root.userData.isModelEntity = true
    root.userData.modelUrl = modelUrl
    const fallback = new THREE.Mesh(
      new THREE.CapsuleGeometry(0.35, 0.5, 8, 16),
      new THREE.MeshStandardMaterial({ color: 0xffa07a, roughness: 0.5, metalness: 0.05 }),
    )
    fallback.castShadow = true
    fallback.receiveShadow = true
    const scale = (size[1] || 5) / 1.3
    fallback.scale.setScalar(scale)
    root.add(fallback)
    return root
  }

  const gardenVisual = createGardenVisual(entity, role, size)
  if (gardenVisual) return gardenVisual

  if (role === 'Ocean') {
    const geometry = new THREE.PlaneGeometry(size[0], size[2])
    // Bake rotation into geometry; per-frame updateScene resets object quaternion
    // when entity rotation is identity, which would otherwise flip the plane vertical.
    geometry.rotateX(-Math.PI / 2)
    const mesh = new THREE.Mesh(
      geometry,
      new THREE.MeshStandardMaterial({
        color: 0x4ab0d6,
        transparent: true,
        opacity: 0.72,
        roughness: 0.08,
        metalness: 0.18,
      }),
    )
    mesh.receiveShadow = true
    return mesh
  }

  if (role === 'Ground') {
    const group = new THREE.Group()
    const mesh = new THREE.Mesh(
      new THREE.BoxGeometry(size[0], size[1], size[2]),
      new THREE.MeshStandardMaterial({ color: 0x55efC4, roughness: 0.5, metalness: 0.2 }),
    )
    mesh.receiveShadow = true
    mesh.castShadow = true
    group.add(mesh)
    return group
  }

  if (role === 'Mesa') {
    const group = new THREE.Group()
    const w = size[0], h = size[1], d = size[2]

    const layers = [
      { frac: 0.0,  hFrac: 0.40, color: 0x8b6940 },
      { frac: 0.40, hFrac: 0.40, color: 0xa57d50 },
      { frac: 0.80, hFrac: 0.20, color: 0x55cfb0 },
    ]

    for (const layer of layers) {
      const lh = h * layer.hFrac
      const ly = -h / 2 + h * layer.frac + lh / 2
      const mesh = new THREE.Mesh(
        new THREE.BoxGeometry(w, lh, d),
        new THREE.MeshStandardMaterial({ color: layer.color, roughness: 0.9, metalness: 0.0 }),
      )
      mesh.position.y = ly
      mesh.castShadow = true
      mesh.receiveShadow = true
      group.add(mesh)
    }

    return group
  }

  if (role === 'Rock') {
    const mesh = new THREE.Mesh(
      new THREE.DodecahedronGeometry(Math.max(size[0], size[1], size[2]) / 2, 0),
      createRockLikeMaterial(resolveEntityColor(entity)),
    )
    mesh.castShadow = true
    mesh.receiveShadow = true
    mesh.userData.dynamicRole = 'Rock'
    // Blender の岩に差し替える（グループに包むので、上の色の上書きは効かなくなる＝頂点の色のまま）
    const group = new THREE.Group()
    group.add(mesh)
    return useProp(group, 'rock')
  }

  if (role === 'Plank') {
    const group = new THREE.Group()

    const body = new THREE.Mesh(
      new THREE.BoxGeometry(size[0], size[1], size[2]),
      new THREE.MeshStandardMaterial({ color: 0x9c6e48, roughness: 0.92, metalness: 0.0 }),
    )
    body.castShadow = true
    body.receiveShadow = true
    group.add(body)

    const slatOffsets = [-0.28, 0, 0.28]
    for (const zFrac of slatOffsets) {
      const groove = new THREE.Mesh(
        new THREE.BoxGeometry(size[0] * 0.96, size[1] * 0.12, size[2] * 0.08),
        new THREE.MeshStandardMaterial({ color: 0x6f4a2c, roughness: 1.0, metalness: 0.0 }),
      )
      groove.position.set(0, size[1] * 0.18, size[2] * zFrac)
      groove.castShadow = true
      groove.receiveShadow = true
      groove.userData.preserveColor = true
      group.add(groove)
    }

    return group
  }

  if (role === 'Ring') {
    const group = new THREE.Group()
    const outerRadius = Math.min(size[0], size[2]) * 0.5
    const tubeRadius = Math.max(Math.min(size[1] * 0.5, outerRadius * 0.45), 0.05)
    const ringRadius = Math.max(outerRadius - tubeRadius, 0.05)

    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(ringRadius, tubeRadius, 18, 40),
      new THREE.MeshStandardMaterial({ color, roughness: 0.82, metalness: 0.12 }),
    )
    ring.rotation.x = Math.PI / 2
    ring.castShadow = true
    ring.receiveShadow = true
    group.add(ring)
    group.userData.dynamicRole = 'Ring'
    group.userData.isStyledCarryable = true
    return group
  }

  if (role === 'Crate') {
    // [仮] 登る用の木箱（試し中）。ちゃんとした見た目は採用が決まってから
    const group = new THREE.Group()
    const [sx, sy, sz] = size
    const body = new THREE.Mesh(new THREE.BoxGeometry(sx * 0.96, sy * 0.96, sz * 0.96), toon(0xc08a58))
    body.castShadow = true
    body.receiveShadow = true
    group.add(body)
    const frameMat = toon(0x7a5434)
    const t = Math.min(sx, sy, sz) * 0.09
    for (const y of [-1, 1]) {
      for (const [w, d, x, z] of [[sx, t, 0, (sz - t) / 2], [sx, t, 0, -(sz - t) / 2], [t, sz, (sx - t) / 2, 0], [t, sz, -(sx - t) / 2, 0]]) {
        const bar = new THREE.Mesh(new THREE.BoxGeometry(w, t, d), frameMat)
        bar.position.set(x, y * (sy - t) / 2, z)
        group.add(bar)
      }
    }
    for (const [x, z] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) {
      const post = new THREE.Mesh(new THREE.BoxGeometry(t, sy, t), frameMat)
      post.position.set(x * (sx - t) / 2, 0, z * (sz - t) / 2)
      group.add(post)
    }
    return group
  }

  if (role === 'Snowball') {
    // 雪玉（直径 1 で作り、毎回の大きさに合わせて伸び縮みさせる）。少しでこぼこにして雪の塊らしく
    const group = new THREE.Group()
    const geo = new THREE.IcosahedronGeometry(0.5, 3)
    const pos = geo.attributes.position
    const v = new THREE.Vector3()
    const rand = seededRandom(`snowball:${entity.id}`)
    const bumps = new Map()
    for (let i = 0; i < pos.count; i += 1) {
      v.fromBufferAttribute(pos, i)
      const k = `${v.x.toFixed(3)},${v.y.toFixed(3)},${v.z.toFixed(3)}`
      if (!bumps.has(k)) bumps.set(k, 1 + (rand() - 0.5) * 0.06)
      v.multiplyScalar(bumps.get(k))
      pos.setXYZ(i, v.x, v.y, v.z)
    }
    geo.computeVertexNormals()
    const body = new THREE.Mesh(geo, toon(0xf4f8ff))
    body.castShadow = true
    body.receiveShadow = true
    group.add(body)
    const part = entity.attributes?.SnowmanPart
    const coal = toon(0x2a2a30)
    const dot = (x, y, z, r) => {
      const m = new THREE.Mesh(new THREE.SphereGeometry(r, 10, 8), coal)
      m.position.set(x, y, z)
      m.userData.preserveColor = true
      group.add(m)
    }
    if (part === 'head') {
      // 顔は -Z（本体が雪だるまを作った人の方へ向けている）
      dot(-0.15, 0.1, -0.46, 0.045)
      dot(0.15, 0.1, -0.46, 0.045)
      const nose = new THREE.Mesh(new THREE.ConeGeometry(0.06, 0.3, 10), toon(0xf08a3c))
      nose.rotation.x = -Math.PI / 2
      nose.position.set(0, -0.02, -0.6)
      nose.userData.preserveColor = true
      group.add(nose)
      for (let i = 0; i < 5; i += 1) dot(-0.16 + i * 0.08, -0.17 - Math.sin((i / 4) * Math.PI) * 0.05, -0.45, 0.025)
    } else if (part === 'base') {
      for (const y of [0.22, 0.05, -0.12]) dot(0, y, -0.48, 0.04)
    }
    group.userData.scaleWithSize = true
    group.userData.dynamicRole = 'Snowball'
    return group
  }

  if (role === 'Yuzu') {
    // 柚子の実（本体の物）。色は本体が暦で決めた色づき（Ripeness）。小さなへたと葉を付ける
    const group = new THREE.Group()
    const r = size[0] / 2
    const fruit = new THREE.Mesh(new THREE.IcosahedronGeometry(r, 2), toon(resolveEntityColorHex(entity), { emissive: 0x3a3000, emissiveIntensity: 0.25 }))
    fruit.scale.set(1, 0.9, 1)
    fruit.castShadow = true
    group.add(fruit)
    const stem = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.12, r * 0.12, r * 0.5, 5), toon(0x6b4a2e))
    stem.position.set(0, r * 1.05, 0)
    stem.userData.preserveColor = true
    group.add(stem)
    const leaf = new THREE.Mesh(new THREE.SphereGeometry(r * 0.55, 8, 6), toon(0x4caf50))
    leaf.scale.set(1, 0.25, 0.5)
    leaf.position.set(r * 0.45, r * 1.1, 0)
    leaf.rotation.z = 0.4
    leaf.userData.preserveColor = true
    group.add(leaf)
    group.userData.dynamicRole = 'Yuzu'
    return group
  }

  if (role === 'YuzuSprout') {
    // 柚子の芽〜小さな木（本体の SproutStage で形が変わる）。当たり判定の箱の中心が原点、足もとは -h/2
    const group = new THREE.Group()
    const h = size[1]
    const stage = entity.attributes?.SproutStage || 'sprout'
    const stemMat = toon(0x7a8f3a)
    const leafMat = toon(0x5fbf4a)
    if (stage === 'sprout' || stage === 'seedling') {
      const stem = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.035, h, 5), stemMat)
      group.add(stem)
      const leaves = stage === 'sprout' ? 2 : 5
      for (let i = 0; i < leaves; i += 1) {
        const leaf = new THREE.Mesh(new THREE.SphereGeometry(stage === 'sprout' ? 0.09 : 0.13, 8, 6), leafMat)
        leaf.scale.set(1, 0.3, 0.55)
        const a = (i / leaves) * Math.PI * 2
        const y = stage === 'sprout' ? h / 2 : -h / 2 + h * (0.45 + 0.5 * (i / leaves))
        leaf.position.set(Math.cos(a) * 0.1, y, Math.sin(a) * 0.1)
        leaf.rotation.y = -a
        group.add(leaf)
      }
    } else {
      const trunk = new THREE.Mesh(new THREE.CylinderGeometry(size[0] * 0.45, size[0] * 0.6, h, 7), toon(0x9b6b43))
      trunk.castShadow = true
      group.add(trunk)
      const cy = Number(entity.attributes?.CanopyY)
      const cr = Number(entity.attributes?.CanopyR) || 0.6
      const center = Number.isFinite(cy) && Array.isArray(entity.position) ? cy - entity.position[1] : h / 2 + cr * 0.55
      const canopy = new THREE.Mesh(new THREE.IcosahedronGeometry(cr, 1), toon(0x6cc551, { flatShading: true }))
      canopy.position.set(0, center, 0)
      canopy.castShadow = true
      group.add(canopy)
    }
    group.userData.dynamicRole = 'YuzuSprout'
    return group
  }

  if (role === 'Ball') {
    // 遊び用のボール。白い帯を2本巻いて、転がっているのが見えるようにする
    const group = new THREE.Group()
    const radius = size[0] / 2
    const ball = new THREE.Mesh(new THREE.SphereGeometry(radius, 24, 16), toon(resolveEntityColorHex(entity)))
    ball.castShadow = true
    ball.receiveShadow = true
    group.add(ball)
    const bandMat = toon(0xfff6ec)
    for (const rot of [0, Math.PI / 2]) {
      const band = new THREE.Mesh(new THREE.TorusGeometry(radius * 1.002, radius * 0.07, 8, 32), bandMat)
      band.rotation.y = rot
      band.userData.preserveColor = true
      group.add(band)
    }
    group.userData.dynamicRole = 'Ball'
    return group
  }

  if (role === 'PickupObject') {
    const mesh = new THREE.Mesh(
      new THREE.BoxGeometry(size[0], size[1], size[2]),
      createRockLikeMaterial(resolveEntityColor(entity)),
    )
    mesh.castShadow = true
    mesh.receiveShadow = true
    mesh.userData.dynamicRole = 'PickupObject'
    return mesh
  }

  // Default: box with entity color
  let geometry
  const primitive = entity.render && entity.render.primitive
  if (primitive === 'cylinder') geometry = new THREE.CylinderGeometry(size[0] / 2, size[0] / 2, size[1], 16)
  else if (primitive === 'sphere') geometry = new THREE.SphereGeometry(size[0] / 2, 16, 16)
  else geometry = new THREE.BoxGeometry(size[0], size[1], size[2])

  const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color, roughness: 0.5, metalness: 0.2 }))
  mesh.castShadow = true
  mesh.receiveShadow = true
  return mesh
}

export function createRenderer(ctx) {
  const scene = new THREE.Scene()
  const captureConfig = globalThis.__mesaCaptureConfig && typeof globalThis.__mesaCaptureConfig === 'object'
    ? globalThis.__mesaCaptureConfig
    : {}
  const debugCollidersEnabled = Boolean(captureConfig.debugColliders) || readDebugFlag('debugColliders') || readDebugFlag('debugCollider')

  const camera = new THREE.PerspectiveCamera(60, 1, 0.1, 3000)

  const renderer = new THREE.WebGLRenderer({ canvas: ctx.canvas, antialias: true })
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = THREE.PCFSoftShadowMap
  renderer.toneMapping = THREE.NoToneMapping
  renderer.toneMappingExposure = 1.0
  renderer.outputColorSpace = THREE.SRGBColorSpace

  // 光: 日なたは暖かく、影は黒ではなく空と草の照り返しの色（青みと緑み）になるよう、
  // 一様な環境光を減らして空/地面の半球光を主にする
  const ambLight = new THREE.AmbientLight(0xfff6ea, 0.2)
  scene.add(ambLight)
  const hemiLight = new THREE.HemisphereLight(0xd6ecff, 0x7cc35a, 0.85)
  scene.add(hemiLight)

  const dirLight = new THREE.DirectionalLight(0xfff0d6, 1.55)
  dirLight.position.set(30, 50, 20)
  dirLight.castShadow = true
  dirLight.shadow.mapSize.set(4096, 4096)
  dirLight.shadow.camera.left = -80
  dirLight.shadow.camera.right = 80
  dirLight.shadow.camera.top = 80
  dirLight.shadow.camera.bottom = -80
  dirLight.shadow.camera.near = 1
  dirLight.shadow.camera.far = 200
  dirLight.shadow.bias = -0.00005
  scene.add(dirLight)
  scene.add(dirLight.target)

  // Sky and clouds
  const sky = buildSky(scene)
  const skyBodyObjs = buildSkyBodies(sky)
  const clouds = buildClouds(scene)
  const cloudMat = clouds[0].mesh.children[0].material
  buildDistantLand(scene)
  // 空気遠近: 庭の中（〜90）は霧を掛けず、遠くの丘ほど地平線の色に溶ける
  scene.fog = new THREE.Fog(HORIZON_COLOR, 90, 900)

  // 天気: assets/weather.json を2分おきに読み直す（撮影の前に読み終わっていなければ、その1枚は前の天気のまま）
  let weatherData = null
  let weatherPolledAt = 0
  // 庭の本体（main.lua）が GardenSky の属性に載せた天気。テキストの観察と同じ値で描くため、こちらを優先する
  let gardenSkyAttrs = null
  function pollWeather() {
    const now = Date.now()
    if (now - weatherPolledAt < 120000) return
    weatherPolledAt = now
    fetch(`/assets/weather.json?t=${now}`, { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((w) => { if (w && typeof w === 'object') weatherData = w })
      .catch(() => {})
  }
  function currentWeather() {
    const o = globalThis.__gardenWeather
    if (o && typeof o === 'object') return o
    if (gardenSkyAttrs) {
      const a = gardenSkyAttrs
      // 一度も天気が分かっていなければ、本体は天気の属性を載せない（古くても最後の天気は載る）
      if (a.WeatherKey == null) return null
      return {
        key: a.WeatherKey, sub: a.WeatherSub, cloud: a.CloudCover, wind_kmh: a.WindKmh, wind_dir: a.WindDir,
        snow_depth_cm: a.SnowDepthCm, fetched_at: a.WeatherFetchedAt,
      }
    }
    const at = Date.parse(weatherData?.fetched_at || '')
    if (!Number.isFinite(at) || Date.now() - at > WEATHER_STALE_MS) return null
    return weatherData
  }
  pollWeather()
  const precip = buildPrecip(scene)

  // 今の時刻の太陽・月・星・空の色・光を当てる。anchor は影を落とす範囲の中心
  const skyTmp = new THREE.Vector3()
  const lightDir = new THREE.Vector3()
  const MOON_LIGHT = new THREE.Color(0x9fb2e6)
  const FOG_WHITE = new THREE.Color(0xd4dae2)
  const RAIN_DAY = new THREE.Color(0x8996ac)
  const RAIN_NIGHT = new THREE.Color(0x5c6a84)
  const SNOW_NIGHT = new THREE.Color(0x8e9ab4)
  const DAY_LIGHT_GAIN = 1.45 // 昼の光の強さの倍率（applySkyTime）
  const SNOW_BRIGHT = new THREE.Color(0xeef2f6) // 雪の日の昼の、照り返しで明るい空・霧
  const SNOW_GROUND = new THREE.Color(0xf4f6fa) // 雪の地面から返ってくる光の色
  function applySkyTime(anchor) {
    pollWeather()
    const { sun, moon, phase } = skyBodies(gardenNowMs())
    const look = skyLook(sun.alt)
    const weather = currentWeather()
    const wl = weatherLook(weather)
    // 積雪の深さ（気象台の実測、cm）→ 白さ。1cm でまだら、10cm 以上で一面
    const depth = Number(weather?.snow_depth_cm) || 0
    SNOW_COVER.value = depth > 0 ? Math.min(1, Math.sqrt(depth / 10)) : 0
    const flowersOut = SNOW_COVER.value < SNOW_HIDE_FROM
    for (const obj of SNOW_HIDDEN) obj.visible = flowersOut
    // 夜の度合い: 太陽が 2 度より下がると始まり、-8 度で真夜中と同じ
    const night = Math.min(1, Math.max(0, (2 - sun.alt) / 10))

    // 曇り: 空と雲を灰色に寄せ、朝夕の明るみと日差しを弱め、雲越しのまわりの光を少し足す
    const o = wl.overcast
    if (o > 0) {
      desaturate(look.horizon, o * 0.8, 1 - o * 0.12)
      desaturate(look.top, o * 0.85, 1 - o * 0.1).lerp(look.horizon, o * 0.6)
      look.glow.multiplyScalar(1 - o)
      desaturate(look.hemiSky, o * 0.6)
      desaturate(look.cloud, o * 0.7, 1 - o * 0.3)
      desaturate(look.cloudE, o * 0.7, 1 - o * 0.3)
      // 雲越しの光はどの向きからも来るので、影を薄くする（日差しを減らした分、まわりの光を足す）
      look.amb += o * 0.22 * (1 - night)
      look.hemi *= wl.dim
      look.amb *= wl.dim
      look.horizon.multiplyScalar(wl.dim)
      look.top.multiplyScalar(wl.dim)
      look.cloud.multiplyScalar(wl.dim)
    }
    if (wl.fogWhite > 0) look.horizon.lerp(FOG_WHITE.clone().multiplyScalar(1 - night * 0.85), wl.fogWhite)
    // 積雪の照り返し: 雪は光をよく返すので、雪の日の昼は曇っていても明るい
    // （2026-11-07 カノン「雪は降ってるけどバチクソ明るい」）。積雪が深いほど、まわりの光（半球光・環境光）と
    // 地面から返る光を足し、空と霧を明るい白に寄せる。夜は足さない
    // 晴れの日は日差しがもう強いので、足す量は曇りが厚いほど大きくする（白く飛ばさないため）
    const glare = SNOW_COVER.value * (1 - night)
    if (glare > 0) {
      const g = glare * (0.4 + 0.6 * o)
      look.hemi += g * 0.5
      look.amb += g * 0.22
      look.hemiGround.lerp(SNOW_GROUND, glare * 0.7)
      look.horizon.lerp(SNOW_BRIGHT, glare * 0.55)
      look.top.lerp(SNOW_BRIGHT, glare * 0.35)
    }
    look.sunI *= wl.light
    // 昼の光をまとめて強める（太陽・空からの光・周りの光）。晴れでも雪の地面が真っ白に届かず、くすんで見えたため
    // （2026-11-07 カノンが窓の外と見比べて 1.45 倍に決定）。夜には効かず、日が沈むにつれて元の強さへ戻る
    const dayGain = 1 + (DAY_LIGHT_GAIN - 1) * (1 - night)
    look.hemi *= dayGain
    look.amb *= dayGain
    look.sunI *= dayGain

    const u = sky.material.uniforms
    u.topColor.value.copy(look.top)
    u.bottomColor.value.copy(look.horizon)
    u.glowColor.value.copy(look.glow)
    skyDirection(sun.alt, sun.az, u.sunDir.value)
    scene.fog.color.copy(look.horizon)
    scene.fog.near = wl.fogNear
    scene.fog.far = wl.fogFar
    hemiLight.color.copy(look.hemiSky)
    hemiLight.groundColor.copy(look.hemiGround)
    hemiLight.intensity = look.hemi
    ambLight.intensity = look.amb
    cloudMat.color.copy(look.cloud)
    cloudMat.emissive.copy(look.cloudE)
    clouds.forEach((c, i) => { c.mesh.visible = (i * 7) % clouds.length < wl.clouds })

    const moonLit = (1 - Math.cos(phase * DEG)) / 2
    const moonI = night * Math.min(1, Math.max(0, moon.alt / 6)) * (0.15 + 0.45 * moonLit) * (1 - o)
    if (look.sunI >= moonI) {
      skyDirection(Math.max(sun.alt, 5), sun.az, lightDir) // 低すぎると影が庭の外まで伸びるので 5 度で止める
      dirLight.color.copy(look.sun)
      dirLight.intensity = look.sunI
    } else {
      skyDirection(Math.max(moon.alt, 10), moon.az, lightDir)
      dirLight.color.copy(MOON_LIGHT)
      dirLight.intensity = moonI
    }
    dirLight.position.copy(anchor).addScaledVector(lightDir, 70)
    dirLight.target.position.copy(anchor)

    const { sun: sunSprite, moon: moonSprite, moonTex, stars } = skyBodyObjs
    sunSprite.visible = sun.alt > 0.5 && o < 0.5
    sunSprite.position.copy(skyDirection(sun.alt, sun.az, skyTmp)).multiplyScalar(480)
    moonSprite.visible = moon.alt > 0.5 && o < 0.7
    moonSprite.position.copy(skyDirection(moon.alt, moon.az, skyTmp)).multiplyScalar(470)
    moonSprite.material.opacity = (0.35 + 0.65 * night) * (1 - o) // 昼の月は白く薄い
    drawMoon(moonTex, phase)
    stars.material.opacity = Math.min(1, Math.max(0, (night - 0.4) / 0.6)) * (1 - o)
    stars.visible = stars.material.opacity > 0.02

    // 雨と雪
    const { rain, snow } = precip
    rain.visible = wl.rain > 0
    if (rain.visible) {
      setRainSlant(rain, weather?.wind_kmh, weather?.wind_dir)
      rain.geometry.setDrawRange(0, wl.rain * 2)
      rain.position.copy(anchor).add(skyTmp.set(0, 4, 0)) // カメラはこの後で置かれるので、体のまわりに撒く
      rain.material.color.copy(RAIN_DAY).lerp(RAIN_NIGHT, night)
    }
    snow.visible = wl.snow > 0
    if (snow.visible) {
      snow.geometry.setDrawRange(0, wl.snow)
      snow.position.copy(anchor).add(skyTmp.set(0, 4, 0))
      snow.material.color.set(0xffffff).lerp(SNOW_NIGHT, night)
    }

    for (const light of NIGHT_LAMPS) light.intensity = light.userData.nightIntensity * night
    for (const [mat, v] of NIGHT_GLOW) mat.emissiveIntensity = v.day + (v.night - v.day) * night
  }

  // 物の足元や重なりの暗がり（AO）を、描いた後の画面から足す。点群（柚月の Idol の体）は AO の計算から外れる
  const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(1, 1, { samples: 4, type: THREE.HalfFloatType }))
  composer.addPass(new RenderPass(scene, camera))
  const gtaoPass = new GTAOPass(scene, camera, 1, 1)
  gtaoPass.blendIntensity = 0.85
  gtaoPass.updateGtaoMaterial({ radius: 1.4, distanceExponent: 1.5, thickness: 1.5, scale: 1.2, samples: 16 })
  gtaoPass.updatePdMaterial({ lumaPhi: 10, depthPhi: 2, normalPhi: 3, radius: 6, rings: 2, samples: 16 })
  // AO 用の法線・奥行きを描く間だけ、userData.gardenNoAO の付いた物を隠す（元に戻すのは GTAOPass が覚えた値で）
  const baseOverrideVisibility = gtaoPass.overrideVisibility.bind(gtaoPass)
  gtaoPass.overrideVisibility = () => {
    baseOverrideVisibility()
    scene.traverse((o) => { if (o.userData.gardenNoAO) o.visible = false })
  }
  composer.addPass(gtaoPass)
  composer.addPass(new OutputPass())

  const interpolationDelayMs = Number.isFinite(captureConfig.interpolationDelayMs)
    ? Math.max(0, Number(captureConfig.interpolationDelayMs))
    : 100
  const followPositionSmoothing = Number.isFinite(captureConfig.followPositionSmoothing)
    ? Math.max(0, Number(captureConfig.followPositionSmoothing))
    : 10
  const followRotationSmoothing = Number.isFinite(captureConfig.followRotationSmoothing)
    ? Math.max(0, Number(captureConfig.followRotationSmoothing))
    : 14

  const stateBuffer = ctx.runtime.state.createSnapshotBuffer({ maxSnapshots: 8, interpolationDelayMs })
  const cameraModes = ctx.runtime.three.createCameraModeController(THREE, camera, {
    canvas: ctx.canvas,
    stateBuffer,
    debugCamera: false,
    follow: {
      followDistance: 20,
      followHeight: 6,
      shoulderOffset: 0,
      positionSmoothing: followPositionSmoothing,
      rotationSmoothing: followRotationSmoothing,
    },
    spectatorOffset: new THREE.Vector3(0, 18, -18),
    spectatorBoundsPadding: 8,
  })
  // garden_lab: 撮影は一人称に付く（attach）。そのとき付いた相手を覚えておき、
  // 体の CameraView 属性が behind / front なら、毎フレーム一人称の後で引いた位置へ置き直す
  let gardenAttach = null
  const cameraApi = cameraModes?.api
    ? {
        ...cameraModes.api,
        setFirstPersonAttach(cfg) {
          gardenAttach = cfg && cfg.playerId != null
            ? { playerId: String(cfg.playerId), fovDeg: Number(cfg.fovDeg), eyeHeight: Number.isFinite(Number(cfg.eyeHeight)) ? Number(cfg.eyeHeight) : 1.6 }
            : null
          return cameraModes.api.setFirstPersonAttach(cfg)
        },
        clearFirstPersonAttach() {
          gardenAttach = null
          return cameraModes.api.clearFirstPersonAttach()
        },
      }
    : null
  if (cameraApi && ctx.runtime?.internal?.expose) {
    ctx.runtime.internal.expose('camera', cameraApi)
  }
  const viewRaycaster = new THREE.Raycaster()
  const viewBox = new THREE.Box3()
  const viewSize = new THREE.Vector3()

  // garden_lab: 柚月の体は Idol（絵1枚→3DGS）の点群で描く。Hunyuan の体（GLB）は見えなくして、影を落とす役と
  // 置き場所・大きさの目安にだけ使う。点は小さい（体の高さの 1/500 ほど）ので、丸いぼかしを奥から手前の順に重ねる。
  // GaussianSplats3D では正面・後ろから見ると前後が混ざって透けたので、描き方は自前で持つ
  // 2026-11-05: 体は Tripo（H3.1）の GLB をそのまま描くことにした。点群に戻すときは true
  const USE_SPLAT = false
  const splat = { points: null, count: 0, pos: null, dist: null, order: null, index: null, lastKey: '' }
  const splatMat = new THREE.ShaderMaterial({
    uniforms: { uScale: { value: 1 }, uFocal: { value: 1 } },
    vertexShader: `
      attribute float aSigma;
      attribute vec4 aColor;
      uniform float uScale;
      uniform float uFocal;
      varying vec4 vColor;
      varying float vRatio;
      void main() {
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        gl_Position = projectionMatrix * mv;
        float px = 3.0 * aSigma * uScale * uFocal / max(1e-4, -mv.z);
        float size = max(2.0 * px, 1.2);
        gl_PointSize = size;
        vRatio = size / max(2.0 * px, 1e-4);
        vColor = aColor;
      }`,
    fragmentShader: `
      varying vec4 vColor;
      varying float vRatio;
      void main() {
        vec2 d = (gl_PointCoord * 2.0 - 1.0) * min(vRatio, 3.0);
        float a = vColor.a * exp(-4.5 * dot(d, d));
        if (a < 1.0 / 255.0) discard;
        // 点の色は絵の色（sRGB）。描いた後に最後の仕上げで sRGB へ直すので、ここでは線形に戻しておく
        vec3 c = vColor.rgb;
        vec3 lin = mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c));
        gl_FragColor = vec4(lin, a);
      }`,
    transparent: true,
    depthWrite: false,
    depthTest: true,
  })
  if (USE_SPLAT) fetch('/assets/yuzuki_splat.bin')
    .then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(new Error('splat ' + r.status))))
    .then((buf) => {
      const n = new DataView(buf).getUint32(0, true)
      const rec = 20
      const pos = new Float32Array(n * 3)
      const sig = new Float32Array(n)
      const col = new Uint8Array(n * 4)
      const dv = new DataView(buf, 4)
      const u8 = new Uint8Array(buf, 4)
      for (let i = 0; i < n; i++) {
        const o = i * rec
        pos[i * 3] = dv.getFloat32(o, true)
        pos[i * 3 + 1] = dv.getFloat32(o + 4, true)
        pos[i * 3 + 2] = dv.getFloat32(o + 8, true)
        sig[i] = dv.getFloat32(o + 12, true)
        col[i * 4] = u8[o + 16]; col[i * 4 + 1] = u8[o + 17]; col[i * 4 + 2] = u8[o + 18]; col[i * 4 + 3] = u8[o + 19]
      }
      const geo = new THREE.BufferGeometry()
      geo.setAttribute('position', new THREE.BufferAttribute(pos, 3))
      geo.setAttribute('aSigma', new THREE.BufferAttribute(sig, 1))
      geo.setAttribute('aColor', new THREE.BufferAttribute(col, 4, true))
      splat.order = new Uint32Array(n)
      for (let i = 0; i < n; i++) splat.order[i] = i
      splat.index = new THREE.BufferAttribute(splat.order, 1)
      splat.index.setUsage(THREE.DynamicDrawUsage)
      geo.setIndex(splat.index)
      const pts = new THREE.Points(geo, splatMat)
      pts.frustumCulled = false
      pts.visible = false
      pts.renderOrder = 10
      pts.userData.gardenNoBlockView = true  // 引いた視点の「間に物があれば寄せる」判定に、柚月自身を数えない
      scene.add(pts)
      splat.points = pts
      splat.count = n
      splat.pos = pos
      splat.dist = new Float32Array(n)
    })
    .catch((err) => ctx.log('warn', 'Yuzuki splat load failed', { err: String(err) }))

  // 奥から手前の順に並べ直す（カメラか体が動いたときだけ）。距離を 65536 段に分けて数え上げで並べる
  const splatInv = new THREE.Matrix4()
  const splatCam = new THREE.Vector3()
  const splatCounts = new Uint32Array(65536)
  function sortSplat() {
    const pts = splat.points
    pts.updateMatrixWorld()
    splatInv.copy(pts.matrixWorld).invert()
    splatCam.copy(camera.position).applyMatrix4(splatInv)
    const key = splatCam.x.toFixed(4) + ',' + splatCam.y.toFixed(4) + ',' + splatCam.z.toFixed(4)
    if (key === splat.lastKey) return
    splat.lastKey = key
    const n = splat.count
    const p = splat.pos
    const dist = splat.dist
    let lo = Infinity
    let hi = -Infinity
    for (let i = 0; i < n; i++) {
      const dx = p[i * 3] - splatCam.x
      const dy = p[i * 3 + 1] - splatCam.y
      const dz = p[i * 3 + 2] - splatCam.z
      const d = dx * dx + dy * dy + dz * dz
      dist[i] = d
      if (d < lo) lo = d
      if (d > hi) hi = d
    }
    const k = 65535 / Math.max(1e-12, hi - lo)
    splatCounts.fill(0)
    for (let i = 0; i < n; i++) splatCounts[65535 - ((dist[i] - lo) * k | 0)]++
    let acc = 0
    for (let b = 0; b < 65536; b++) { const c = splatCounts[b]; splatCounts[b] = acc; acc += c }
    for (let i = 0; i < n; i++) splat.order[splatCounts[65535 - ((dist[i] - lo) * k | 0)]++] = i
    splat.index.needsUpdate = true
  }

  // 体の GLB の外接箱に合わせて点群を置き、GLB は見えなくする（影は落とす）
  // GLB の体をそのまま描くとき: 自分の目で見る間はカメラが頭の中に入るので、画面からは消して影だけ落とす
  function updateBodyGlb(obs) {
    const player = (obs.players || [])[0]
    const rootId = player?.root_part_id
    const root = rootId != null ? (obs.entities || []).find((e) => String(e?.id) === String(rootId)) : null
    const bodyObj = rootId != null ? (entityObjects.get(String(rootId)) || entityObjects.get(rootId)) : null
    if (!root || !bodyObj) return
    const mode = root.attributes?.CameraView || 'eyes'
    const eyes = Boolean(gardenAttach) && mode !== 'front' && mode !== 'behind'
    globalThis.__gardenBody = bodyObj  // 調査用: 体の素材を外から覗けるように
    bodyObj.traverse((o) => {
      if (!o.isMesh || !o.material) return
      const mats = Array.isArray(o.material) ? o.material : [o.material]
      const faded = !eyes && bodyFade
      for (const m of mats) {
        if (m.userData.gardenBaseOpacity === undefined) {
          m.userData.gardenBaseOpacity = m.opacity
          m.userData.gardenBaseTransparent = m.transparent
        }
        const wantTransparent = faded ? true : m.userData.gardenBaseTransparent
        if (m.transparent !== wantTransparent) { m.transparent = wantTransparent; m.needsUpdate = true }
        m.opacity = faded ? m.userData.gardenBaseOpacity * 0.3 : m.userData.gardenBaseOpacity
        m.colorWrite = !eyes
        m.depthWrite = !eyes && !faded
      }
      // AO の計算から体を外すのは、体を描かない自分の目のときだけ（2026-11-07）。
      // 外したまま体を描くと、体の後ろの地面のタイルの継ぎ目の暗がりが体の上に重なり、体が透けて見えた（暗い時刻ほど目立つ）
      o.userData.gardenNoAO = eyes
      o.castShadow = true
    })
  }

  function updateYuzukiSplat(obs) {
    if (!USE_SPLAT) { updateBodyGlb(obs); return }
    if (!splat.points) return
    const player = (obs.players || [])[0]
    const rootId = player?.root_part_id
    const root = rootId != null ? (obs.entities || []).find((e) => String(e?.id) === String(rootId)) : null
    const bodyObj = rootId != null ? (entityObjects.get(String(rootId)) || entityObjects.get(rootId)) : null
    if (!root || !bodyObj || !Array.isArray(root.position)) { splat.points.visible = false; return }
    bodyObj.traverse((o) => {
      if (o.isMesh && o.material && !o.userData.gardenSplatHidden) {
        const mats = Array.isArray(o.material) ? o.material : [o.material]
        for (const m of mats) { m.colorWrite = false; m.depthWrite = false }
        o.castShadow = true
        o.userData.gardenSplatHidden = true
      }
    })
    viewBox.setFromObject(bodyObj)
    if (viewBox.isEmpty()) { splat.points.visible = false; return }
    viewBox.getSize(viewSize)
    const rot = root.rotation
    let fx = 0
    let fz = -1
    if (Array.isArray(rot) && rot.length === 3) {
      const ax = -(rot[0]?.[2] ?? 0)
      const az = -(rot[2]?.[2] ?? 0)
      const mag = Math.hypot(ax, az)
      if (mag > 1e-4) { fx = ax / mag; fz = az / mag }
    }
    const pts = splat.points
    pts.position.set(root.position[0], viewBox.min.y, root.position[2])
    pts.scale.setScalar(viewSize.y)
    pts.rotation.set(0, Math.atan2(-fz, fx), 0)  // 点群の正面（+X）を柚月の向いている方へ
    // 自分の目で見るときはカメラが頭の中に入るので描かない
    const mode = root.attributes?.CameraView || 'eyes'
    pts.visible = !(gardenAttach && mode !== 'front' && mode !== 'behind')
    // 見えない体の形も、AO の計算には入ってしまう（頭の中から見た暗がりが空に写る）。
    // 自分の目のときは AO の計算からだけ外す（影は落とす）
    bodyObj.traverse((o) => { if (o.isMesh) o.userData.gardenNoAO = !pts.visible })
    splatMat.uniforms.uScale.value = viewSize.y
    // 調査用: 置き方の数字を覗けるようにしておく
    globalThis.__gardenSplat = { height: viewSize.y, bottom: viewBox.min.y, size: viewSize.toArray(), pos: pts.position.toArray(), visible: pts.visible, count: splat.count }
    splatMat.uniforms.uFocal.value = renderer.domElement.height * camera.projectionMatrix.elements[5] / 2
    if (pts.visible) sortSplat()
  }
  const entityObjects = new Map()
  const colliderDebugObjects = new Map()
  const modelController = ctx.runtime.three.createModelEntityController(THREE, {
    onError(err, meta) {
      ctx.log('warn', 'Model entity load failed', { err: String(err), ...meta })
    },
  })

  const tmpForward = new THREE.Vector3(0, 0, 1)
  const anchorPos = new THREE.Vector3(0, 4, 0)
  const clock = new THREE.Clock()

  function syncColliderDebug(entity, visible) {
    if (!debugCollidersEnabled) return

    const debugKey = buildColliderDebugKey(entity)
    let debugObj = colliderDebugObjects.get(entity.id)
    if (!debugObj || debugObj.userData.colliderDebugKey !== debugKey) {
      if (debugObj) {
        scene.remove(debugObj)
        colliderDebugObjects.delete(entity.id)
      }
      debugObj = createColliderDebugVisual(entity)
      if (debugObj) {
        colliderDebugObjects.set(entity.id, debugObj)
        scene.add(debugObj)
      }
    }

    if (!debugObj) return
    debugObj.position.set(entity.position[0], entity.position[1], entity.position[2])
    if (entity.rotation) debugObj.quaternion.copy(rotationToQuaternion(entity.rotation))
    else debugObj.quaternion.identity()
    debugObj.visible = visible
  }

  function computeAnchorPosition(obs) {
    let count = 0
    let sumX = 0
    let sumY = 0
    let sumZ = 0
    const pushPos = (pos) => {
      if (!Array.isArray(pos)) return
      const x = Number(pos[0])
      const y = Number(pos[1])
      const z = Number(pos[2])
      if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) return
      sumX += x
      sumY += y
      sumZ += z
      count += 1
    }
    for (const player of obs.players || []) pushPos(player?.position)
    for (const entity of obs.entities || []) pushPos(entity?.position)
    if (count === 0) return anchorPos.clone()
    return new THREE.Vector3(sumX / count, sumY / count, sumZ / count)
  }

  function updateScene(obs, dt) {
    const activeIds = new Set()
    const stateByRootPartId = new Map()
    for (const player of obs.players || []) {
      if (typeof player.root_part_id === 'number' && typeof player.humanoid_state === 'string') {
        stateByRootPartId.set(player.root_part_id, player.humanoid_state)
      }
    }

    for (const entity of obs.entities || []) {
      activeIds.add(entity.id)
      if (entity.name === 'GardenSky') gardenSkyAttrs = entity.attributes || null
      // 庭の場所は、属性 PlaceLat / PlaceLon を持つ物（GardenSky）から読む。renderer には entity.name が来ないことがあるので、名前では探さない
      const placeAttrs = entity.attributes
      if (typeof placeAttrs?.PlaceLat === 'number' && typeof placeAttrs?.PlaceLon === 'number') {
        SKY_LAT = placeAttrs.PlaceLat
        SKY_LON = placeAttrs.PlaceLon
      }
      let obj = entityObjects.get(entity.id)
      // 雪玉が雪だるまの頭・胴になった（またはほどけた）ら、顔やボタンの有無が変わるので作り直す
      const rr = entity.attributes?.RenderRole
      const snowKey = rr === 'Snowball' ? (entity.attributes?.SnowmanPart || 'ball')
        : rr === 'Yuzu' ? `yuzu:${entity.attributes?.Ripeness ?? ''}`
          : rr === 'YuzuSprout' ? `sprout:${entity.attributes?.SproutStage ?? ''}:${(entity.size || [])[1] ?? ''}`
            : undefined
      if (obj && obj.userData.snowKey !== snowKey) {
        scene.remove(obj)
        entityObjects.delete(entity.id)
        obj = null
      }
      if (!obj) {
        obj = createEntityVisual(entity)
        obj.userData.snowKey = snowKey
        entityObjects.set(entity.id, obj)
        scene.add(obj)
      }
      // 雪玉は転がすと大きくなり、溶けると小さくなるので、毎回の大きさに合わせる
      if (obj.userData.scaleWithSize && Array.isArray(entity.size)) obj.scale.set(entity.size[0], entity.size[1], entity.size[2])

      obj.position.set(entity.position[0], entity.position[1], entity.position[2])
      if (entity.rotation) obj.quaternion.copy(rotationToQuaternion(entity.rotation))
      else obj.quaternion.identity()
      obj.visible = !(entity.render && entity.render.visible === false)
      applyEntityAppearance(obj, entity)
      syncColliderDebug(entity, obj.visible)

      const prev = obj.userData.prevPos
      let speed = 0
      if (prev) {
        const dx = entity.position[0] - prev[0]
        const dz = entity.position[2] - prev[2]
        speed = Math.sqrt(dx * dx + dz * dz) / Math.max(dt, 0.001)
      }
      obj.userData.prevPos = [entity.position[0], entity.position[1], entity.position[2]]

      if (obj.userData && obj.userData.isModelEntity) {
        const modelUrl = resolveEntityModelUrl(entity)
        if (modelUrl) {
          void modelController.upsert({
            entityId: entity.id,
            root: obj,
            modelUrl,
            size: entity.size || [2, 5, 2],
            yawOffsetDeg: entity.model_yaw_offset_deg,
          })
          modelController.update(entity.id, {
            dt,
            speed,
            humanoidState: stateByRootPartId.get(entity.id) || null,
          })
          // 生成モデルは金属度 1.0 の PBR 素材で、庭の光だと黒く沈む。金属感を消して布や肌の質感にする
          obj.traverse((child) => {
            if (!child.isMesh || !child.material || !child.material.isMeshStandardMaterial) return
            if (child.material.metalness !== 0 || child.material.roughness !== 1) {
              child.material.metalness = 0
              child.material.roughness = 1
              if (child.material.map) {
                // 庭の光は影が緑になるよう草の照り返しを強くしてあり、体にそのまま当てると肌が灰緑に沈む。
                // 光の分を減らし、元の絵の色を自分で光らせる分を増やしてイラストの色に寄せる
                child.material.color.setRGB(0.55, 0.55, 0.55)
                child.material.emissiveMap = child.material.map
                child.material.emissive.setRGB(1, 1, 1)
                child.material.emissiveIntensity = 0.78
              }
              child.material.needsUpdate = true
            }
            child.castShadow = true
            child.receiveShadow = true
          })
        }
      }
    }

    for (const [id, obj] of entityObjects.entries()) {
      if (!activeIds.has(id)) {
        scene.remove(obj)
        modelController.remove(id)
        entityObjects.delete(id)
      }
    }
    for (const [id, obj] of colliderDebugObjects.entries()) {
      if (!activeIds.has(id)) {
        scene.remove(obj)
        colliderDebugObjects.delete(id)
      }
    }

    const players = obs.players || []
    const selectedId = obs && obs.selected_player_id ? String(obs.selected_player_id) : null
    const selectedTarget = selectedId
      ? players.find((player) => String(player?.id || '') === selectedId)
      : null
    const followTarget = selectedTarget || null
    const cameraTarget = followTarget && Array.isArray(followTarget.position)
      ? new THREE.Vector3(followTarget.position[0], followTarget.position[1], followTarget.position[2])
      : computeAnchorPosition(obs)
    const cameraMode = followTarget ? 'follow' : 'spectator'

    anchorPos.copy(cameraTarget)
    cameraModes.update({
      mode: cameraMode,
      targetPosition: cameraTarget,
      targetForward: tmpForward,
      dt,
    })

    applySkyTime(cameraTarget)
    applyGardenView(obs)
    updateYuzukiSplat(obs)
  }

  // garden_lab: 引いた視点。front は 3/4 の斜め前から体ごと、behind は後ろの上から体と前方を写す。
  // 間に家や木があれば、ぶつかる手前までカメラを寄せる（体が隠れないように）
  // 後ろがふさがって体のすぐ後ろまで寄せたときに、体を半透明にする（ゲームでよくある形。2026-11-07 カノン）。
  // 'fade' … 寄せて体を透かす／'lift' … 寄せる前に壁の手前の高い所から見下ろす
  const BEHIND_BLOCKED = 'fade'
  let bodyFade = false // このコマで体を透かすか（applyGardenView が決め、updateBodyGlb が素材に写す）

  function applyGardenView(obs) {
    bodyFade = false
    if (!gardenAttach) return
    const player = (obs.players || []).find((p) => String(p?.id || '') === gardenAttach.playerId)
    if (!player) return
    const rootId = player.root_part_id
    const root = rootId != null ? (obs.entities || []).find((e) => String(e?.id) === String(rootId)) : null
    const mode = root?.attributes?.CameraView || 'eyes'
    const base = root && Array.isArray(root.position) ? root.position : player.position
    if (!Array.isArray(base)) return
    const rot = root?.rotation
    let fx = 0
    let fz = -1
    if (Array.isArray(rot) && rot.length === 3) {
      const ax = -(rot[0]?.[2] ?? 0)
      const az = -(rot[2]?.[2] ?? 0)
      const mag = Math.hypot(ax, az)
      if (mag > 1e-4) { fx = ax / mag; fz = az / mag }
    }

    // 体の大きさ（モデルの外接箱）から、どれだけ引くかを決める
    const bodyObj = entityObjects.get(String(rootId)) || entityObjects.get(rootId)
    let bottom = base[1] - 2.5
    let height = 5
    if (bodyObj) {
      viewBox.setFromObject(bodyObj)
      if (!viewBox.isEmpty()) {
        viewBox.getSize(viewSize)
        bottom = viewBox.min.y
        height = Math.max(1, viewSize.y)
      }
    }
    const forward = new THREE.Vector3(fx, 0, fz)
    const right = new THREE.Vector3(-fz, 0, fx)
    if (mode !== 'front' && mode !== 'behind') {
      // 自分の目: エンジンの一人称と同じ置き方（体の中心＋目の高さ・向いている方）を、最新の状態で描く
      const eye = new THREE.Vector3(base[0], base[1] + gardenAttach.eyeHeight, base[2])
      camera.position.copy(eye)
      // 目線の上下（Look で見た先の高さ。main.lua が体の属性 LookPitch に度で書く。下が負）
      const pitch = Number(root?.attributes?.LookPitch) || 0
      const pr = Math.max(-60, Math.min(45, pitch)) * Math.PI / 180
      camera.lookAt(eye.clone().add(forward.clone().multiplyScalar(Math.cos(pr))).add(new THREE.Vector3(0, Math.sin(pr), 0)))
      if (Number.isFinite(gardenAttach.fovDeg) && camera.fov !== gardenAttach.fovDeg) {
        camera.fov = gardenAttach.fovDeg
        camera.updateProjectionMatrix()
      }
      return
    }
    let target
    let desired
    let fov
    if (mode === 'front') {
      // 斜め前（右 30 度）・目線より少し上から、全身と後ろの景色が入る距離
      const dir = forward.clone().multiplyScalar(Math.cos(Math.PI / 6)).add(right.clone().multiplyScalar(Math.sin(Math.PI / 6)))
      target = new THREE.Vector3(base[0], bottom + height * 0.5, base[2])
      desired = target.clone().add(dir.multiplyScalar(height * 2.6)).add(new THREE.Vector3(0, height * 0.45, 0))
      fov = 45
    } else {
      target = new THREE.Vector3(base[0], bottom + height * 0.6, base[2]).add(forward.clone().multiplyScalar(height * 1.2))
      desired = new THREE.Vector3(base[0], bottom + height * 1.5, base[2]).add(forward.clone().multiplyScalar(-height * 2.4))
      fov = 55
    }

    // カメラと見る所の間を物がふさいでいるか（ふさいでいれば、その物までの距離。体と見えない物は数えない）
    const blockedAt = (from, to) => {
      const d = to.clone().sub(from)
      const len = d.length()
      viewRaycaster.set(from, d.normalize())
      viewRaycaster.far = len
      for (const hit of viewRaycaster.intersectObjects(scene.children, true)) {
        let o = hit.object
        let skip = !o.visible || o.isSprite || o.userData?.gardenNoBlockView
        while (o && !skip) {
          if (o === bodyObj) skip = true
          o = o.parent
        }
        if (!skip) return hit.distance
      }
      return null
    }
    let hitDist = blockedAt(target, desired)
    if (hitDist != null && mode === 'behind' && BEHIND_BLOCKED === 'lift') {
      // 後ろが家や木でふさがっているときは、手前へ寄せて髪の中に入る前に（絵が髪で埋まった。家の前に出た直後に
      // behind にすると起きていた。2026-11-07）、近く高い所から見下ろす。見る所と自分の頭の両方が見える所だけ選ぶ
      // （屋根越しまで上げると、屋根の陰で自分が写らなかった）
      const head = new THREE.Vector3(base[0], bottom + height * 0.9, base[2])
      // まず真後ろの壁までの距離を測り、壁の手前（家の上に乗らない所）で高く上げる。だめなら近く高い所を順に試す
      const wall = blockedAt(head, head.clone().add(forward.clone().multiplyScalar(-height * 2.4)))
      const tries = []
      if (wall != null) {
        const back = Math.max(height * 0.3, wall - 0.6) / height
        for (const up of [2.4, 2.9, 3.4]) tries.push([back, up])
      }
      tries.push([2.4, 2.4], [1.6, 2.2], [1.1, 2.1], [0.7, 2.0], [0.4, 1.9])
      for (const [back, up] of tries) {
        const lifted = new THREE.Vector3(base[0], bottom + height * up, base[2]).add(forward.clone().multiplyScalar(-height * back))
        if (blockedAt(target, lifted) == null && blockedAt(head, lifted) == null) {
          desired = lifted
          hitDist = null
          break
        }
      }
    }
    if (hitDist != null) {
      const toCam = desired.clone().sub(target)
      desired = target.clone().add(toCam.normalize().multiplyScalar(Math.max(height * 0.6, hitDist - 0.4)))
      // 寄せた結果、カメラが体のすぐ近くなら体を透かす（髪や背中で絵が埋まらないように）
      const headPos = new THREE.Vector3(base[0], bottom + height * 0.75, base[2])
      if (desired.distanceTo(headPos) < height * 1.1) bodyFade = true
    }

    camera.position.copy(desired)
    camera.lookAt(target)
    if (camera.fov !== fov) {
      camera.fov = fov
      camera.updateProjectionMatrix()
    }
  }

  return {
    onResize({ width, height }) {
      camera.aspect = width / Math.max(1, height)
      camera.updateProjectionMatrix()
      renderer.setSize(width, height, false)
      composer.setSize(width, height)
    },

    onState(state) {
      const captureMeta = state && typeof state === 'object' && state.__mesaCaptureMeta && typeof state.__mesaCaptureMeta === 'object'
        ? state.__mesaCaptureMeta
        : null
      const obsState = captureMeta ? { ...state } : state
      if (captureMeta) delete obsState.__mesaCaptureMeta

      if (captureMeta?.resetBuffer) stateBuffer.clear()
      if (captureMeta?.push !== false) {
        const pushNowMs = Number.isFinite(captureMeta?.pushNowMs)
          ? Number(captureMeta.pushNowMs)
          : undefined
        stateBuffer.push(obsState, pushNowMs)
      }
      const renderNowMs = Number.isFinite(captureMeta?.renderNowMs)
        ? Number(captureMeta.renderNowMs)
        : undefined
      // garden_lab: 撮影中は補間しない。撮影用ページは撮るとき以外ほとんど描かないので、補間すると
      // 少し前の状態（振り向く前の向き）が写る。静止画に補間は要らないので、届いている最新の状態を描く
      const obs = (gardenAttach ? stateBuffer.latest() : stateBuffer.interpolated(renderNowMs)) || obsState
      const dt = Number.isFinite(captureMeta?.dt)
        ? Math.max(0, Number(captureMeta.dt))
        : Math.min(clock.getDelta(), 0.05)
      updateClouds(clouds, dt)
      updateScene(obs, dt)
      sky.position.copy(camera.position)
      composer.render()
    },

    unmount() {
      if (ctx.runtime?.internal?.remove) ctx.runtime.internal.remove('camera')
      if (cameraModes?.dispose) cameraModes.dispose()
      for (const obj of entityObjects.values()) scene.remove(obj)
      for (const obj of colliderDebugObjects.values()) scene.remove(obj)
      entityObjects.clear()
      colliderDebugObjects.clear()
      modelController.clear()
      renderer.dispose()
    },
  }
}
