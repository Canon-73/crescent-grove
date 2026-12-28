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

function paintedBlockMaterial(color) {
  const mat = softMaterial({ color, roughness: 0.6 })
  mat.userData.own = true // 積み木ごとの塗り（色を替えるため）。外すときに返す
  mat.userData.snowShare = { value: 1 } // 雪の載り具合（0 は無し。動かした積み木は無しから始まる: updateBlockSnow）
  addSnowCover(mat, 1, { grain: 0.14, share: mat.userData.snowShare }) // 上の面だけ白くなる。横の面は色が残る
  return mat
}
function createRockLikeMaterial(color) {
  return softMaterial({ color, gradientMap: TOON_GRADIENT_EARLY, flatShading: true })
}

// 模型風の素材（2026-12-23）: 段々の陰（トゥーン）をやめて、本物の素材のなめらかな陰で描く
function softMaterial({ gradientMap, ...params } = {}) {
  return new THREE.MeshStandardMaterial({ roughness: 0.86, metalness: 0, ...params })
}
// 描く力の弱い環境（グラフィックボードの無いパソコン）では、草の数と細かさを減らす
const SOFT_GPU = (() => {
  try {
    const gl = document.createElement('canvas').getContext('webgl2')
    const info = gl?.getExtension('WEBGL_debug_renderer_info')
    const name = info ? String(gl.getParameter(info.UNMASKED_RENDERER_WEBGL)) : ''
    gl?.getExtension('WEBGL_lose_context')?.loseContext()
    return /swiftshader|software|basic render/i.test(name)
  } catch (err) {
    return false
  }
})()
// 仕上げの明るさの丸め: 白く飛ばさず、色あいを保ったまま明るい所だけをなめらかに抑える（Khronos PBR Neutral と同じ考え方）
THREE.ShaderChunk.tonemapping_pars_fragment = THREE.ShaderChunk.tonemapping_pars_fragment.replace(
  /vec3 ReinhardToneMapping\( vec3 color \) \{[\s\S]*?\n\}/,
  `vec3 ReinhardToneMapping( vec3 color ) {
  color *= toneMappingExposure;
  float startC = 0.70;
  float peak = max( color.r, max( color.g, color.b ) );
  if ( peak < startC ) return color;
  float d = 1.0 - startC;
  float newPeak = 1.0 - d * d / ( peak + d - startC );
  color *= newPeak / peak;
  float g = 1.0 - 1.0 / ( 0.12 * ( peak - newPeak ) + 1.0 );
  return mix( color, vec3( newPeak ), g );
}`)
const TOON_GRADIENT_EARLY = (() => {
  const data = new Uint8Array([90, 170, 255])
  const tex = new THREE.DataTexture(data, data.length, 1, THREE.RedFormat)
  tex.minFilter = THREE.NearestFilter
  tex.magFilter = THREE.NearestFilter
  tex.generateMipmaps = false
  tex.needsUpdate = true
  return tex
})()

// 面取りした箱（2026-11-13 カノン「カラーブロックを面取りして」）。
// 6 つの面は平らなまま、12 本の辺を 45 度で落とし、8 つの角は小さな三角になる。c は辺から削る幅。
// 同じ大きさの形は使い回す（積み木はどれも同じ大きさ）。
const BLOCK_CHAMFER = 0.09 // 積み木の一辺に対する、面取りの幅の割合
const chamferBoxCache = new Map()
function chamferedBoxGeometry(w, h, d, c) {
  const key = `${w}|${h}|${d}|${c}`
  const cached = chamferBoxCache.get(key)
  if (cached) return cached
  const half = [w / 2, h / 2, d / 2]
  // 角（符号 s）のそばの 3 点のうち、axis の面に載る点
  const P = (s, axis) => [0, 1, 2].map((i) => s[i] * (half[i] - (i === axis ? 0 : c)))
  const pos = []
  // 形は原点を囲む凸なので、三角の向きは「外向き」になるようにそろえる
  const tri = (a, b, e) => {
    const u = [b[0] - a[0], b[1] - a[1], b[2] - a[2]]
    const v = [e[0] - a[0], e[1] - a[1], e[2] - a[2]]
    const n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
    const out = n[0] * (a[0] + b[0] + e[0]) + n[1] * (a[1] + b[1] + e[1]) + n[2] * (a[2] + b[2] + e[2])
    if (out >= 0) pos.push(...a, ...b, ...e)
    else pos.push(...a, ...e, ...b)
  }
  const quad = (a, b, e, f) => {
    tri(a, b, e)
    tri(a, e, f)
  }
  const corner = (axis, sa, sb, sc) => {
    const s = [0, 0, 0]
    s[axis] = sa
    s[(axis + 1) % 3] = sb
    s[(axis + 2) % 3] = sc
    return s
  }
  for (let axis = 0; axis < 3; axis++) {
    for (const sa of [1, -1]) {
      // 面
      quad(P(corner(axis, sa, 1, 1), axis), P(corner(axis, sa, -1, 1), axis), P(corner(axis, sa, -1, -1), axis), P(corner(axis, sa, 1, -1), axis))
      // この軸と次の軸の間の辺（残りの軸に沿って伸びる）
      const next = (axis + 1) % 3
      for (const sb of [1, -1]) {
        quad(P(corner(axis, sa, sb, 1), axis), P(corner(axis, sa, sb, -1), axis), P(corner(axis, sa, sb, -1), next), P(corner(axis, sa, sb, 1), next))
      }
    }
  }
  for (const sx of [1, -1]) for (const sy of [1, -1]) for (const sz of [1, -1]) {
    const s = [sx, sy, sz]
    tri(P(s, 0), P(s, 1), P(s, 2))
  }
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.computeVertexNormals()
  chamferBoxCache.set(key, geo)
  return geo
}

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
  const rand2 = seededRandom('clouds:puff')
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
      for (let n = 0; n < 9; n += 1) {
        const a = rand2() * Math.PI * 2
        const up = rand2() * 0.95
        const flat = Math.sqrt(1 - up * up)
        const small = new THREE.Mesh(puff, cloudMat)
        const rr = r * (0.26 + rand2() * 0.26)
        small.scale.set(rr, rr * 0.86, rr)
        small.position.set(p.position.x + Math.cos(a) * flat * r * 0.86, p.position.y + up * r * 0.52, p.position.z + Math.sin(a) * flat * r * 0.86)
        cg.add(small)
      }
    }
    {
      const parts = [...cg.children]
      const lump = new THREE.InstancedMesh(puff, cloudMat, parts.length)
      parts.forEach((p, n) => { p.updateMatrix(); lump.setMatrixAt(n, p.matrix) })
      lump.computeBoundingSphere()
      cg.clear()
      cg.add(lump)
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
// 消える物（火の消えたろうそくなど）に付いていた夜の光を、登録から外す
function dropNightLamps(obj) {
  obj.traverse((child) => {
    if (child.isLight) NIGHT_LAMPS.delete(child)
  })
}

// 月の絵の大きさ。写真（Photo）で寄せても粗くならないよう、大きめに持つ
const MOON_TEX = 512
const MOON_DISC = 215 // 絵の中の月の半径（まわりは、にじみの分の余白）
const MOON_SIZE = 58 // 空の球の上での絵の一辺（月の差し渡しは 0.84 倍。目の絵の真ん中で 40 ピクセルほど）
// 新月の前後（太陽からの離れがこの度数より小さい間）は、月は太陽のそばにあって見えない。描かない。
// main.lua の snowHooks.MOON_NEW_DEG と同じ数字（空の一行・Look・Photo が「見えている」と言う区切り）
const MOON_NEW_DEG = 12
function moonIsNew(phase) {
  const p = ((phase % 360) + 360) % 360
  return p < MOON_NEW_DEG || p > 360 - MOON_NEW_DEG
}
function makeMoonTexture() {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = MOON_TEX
  const tex = new THREE.CanvasTexture(canvas)
  tex.colorSpace = THREE.SRGBColorSpace
  tex.userData.phase = null
  return tex
}

// 月の海（暗い模様）。月の北を上・明るくなり始める側（危難の海の側）を右にした向きで、月の半径を 1 として [x, y, 横の半径, 縦の半径]。
// 本物の並びをおおまかに写す: 左上に雨の海・左に嵐の大洋・右上に晴れの海と静かの海・右の端に危難の海・左下に雲の海と湿りの海
const MOON_MARIA = [
  [-0.28, 0.5, 0.27, 0.25], // 雨の海
  [-0.64, 0.26, 0.2, 0.36], [-0.56, -0.06, 0.2, 0.2], [-0.34, 0.14, 0.14, 0.13], [-0.32, -0.12, 0.15, 0.13], // 嵐の大洋と、その東へ続く海
  [0.22, 0.43, 0.17, 0.16], // 晴れの海
  [0.42, 0.15, 0.2, 0.16], [0.26, 0.24, 0.1, 0.1], // 静かの海
  [0.05, 0.2, 0.08, 0.07], // 蒸気の海
  [0.72, 0.28, 0.08, 0.105], // 危難の海
  [0.62, -0.09, 0.105, 0.15], // 豊かの海
  [0.42, -0.27, 0.08, 0.08], // 神酒の海
  [-0.2, -0.37, 0.2, 0.15], // 雲の海
  [-0.5, -0.41, 0.1, 0.1], // 湿りの海
]
// 海の模様を 1 枚の絵にしておく（重なった所が濃くならないよう、ひとつながりの形にして、ふちを少しぼかす）
let moonMariaMask = null
function moonMaria() {
  if (moonMariaMask) return moonMariaMask
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = MOON_TEX
  const ctx = canvas.getContext('2d')
  const c = MOON_TEX / 2
  const r = MOON_DISC
  ctx.filter = `blur(${MOON_TEX / 128}px)`
  ctx.fillStyle = '#848aa2'
  for (const [x, y, sx, sy] of MOON_MARIA) {
    ctx.beginPath()
    ctx.ellipse(c + x * r, c - y * r, sx * r, sy * r, 0, 0, Math.PI * 2)
    ctx.fill()
  }
  moonMariaMask = canvas
  return canvas
}

// 月の満ち欠けを描く。phase は 0 新月・90 上弦・180 満月・270 下弦。
// 絵の中では、明るい側をいつも右に描く。空の上での傾き（明るい側が太陽のほうを向く）は、絵を回して付ける（applySkyTime）。
// だから欠けていく月（明るいのは月の左側）は、海の模様のほうを半回転させて描く
// night は夜の度合い（0 昼〜1 夜）。昼の月は、欠けた側が空の色に溶けて見えず、明るい側は白く、海の模様は薄い
function drawMoon(tex, phase, night = 1) {
  const q = Math.round(phase / 2) * 2
  const nq = Math.round(Math.min(1, Math.max(0, night)) * 4) / 4
  if (tex.userData.phase === q && tex.userData.night === nq) return
  tex.userData.phase = q
  tex.userData.night = nq
  const ctx = tex.image.getContext('2d')
  const c = MOON_TEX / 2
  const r = MOON_DISC
  ctx.clearRect(0, 0, MOON_TEX, MOON_TEX)
  if (nq > 0) {
    ctx.fillStyle = `rgba(150, 165, 200, ${0.2 * nq})` // 夜は、欠けた側もうっすら見せる
    ctx.beginPath()
    ctx.arc(c, c, r, 0, Math.PI * 2)
    ctx.fill()
  }
  // 細い月も、絵に写る太さで描く（明るい所の幅を、月の半径の 12% より細くしない。最初の 6% では、寄せない絵で見えなかった）
  const k = Math.min(0.88, Math.cos(q * DEG))
  const litPath = () => {
    ctx.beginPath()
    ctx.arc(c, c, r, -Math.PI / 2, Math.PI / 2, false)
    ctx.ellipse(c, c, Math.max(0.01, Math.abs(k) * r), r, 0, Math.PI / 2, -Math.PI / 2, k > 0)
  }
  ctx.save()
  ctx.fillStyle = nq >= 0.5 ? '#fff6d8' : '#ffffff'
  if (nq > 0) {
    ctx.shadowColor = `rgba(255, 240, 200, ${0.9 * nq})`
    ctx.shadowBlur = MOON_TEX / 16
  }
  litPath()
  ctx.fill()
  ctx.restore()
  // 海の模様は、明るい所の中だけに描く
  ctx.save()
  litPath()
  ctx.clip()
  ctx.translate(c, c)
  if (q > 180) ctx.rotate(Math.PI)
  // 昼は、海の所から空の色が透ける（destination-out で、明るい側の絵を薄くする）
  if (nq < 0.5) ctx.globalCompositeOperation = 'destination-out'
  ctx.globalAlpha = nq < 0.5 ? 0.45 : 0.3 + 0.2 * nq
  ctx.drawImage(moonMaria(), -c, -c)
  // 南の明るい所の、光の筋の真ん中（ティコ）
  ctx.globalCompositeOperation = 'source-over'
  ctx.globalAlpha = 0.8
  ctx.fillStyle = '#fffffa'
  ctx.beginPath()
  ctx.arc(-0.12 * r, 0.66 * r, 0.045 * r, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()
  tex.needsUpdate = true
}

// 月のまわりの、ぼんやりした明るみ（夜だけ。月が明るいほど強い）
function makeMoonHaloTexture() {
  // 外へ向かって、なだらかに消える。写真で寄せても、濃さの段や端の輪が見えないよう、1 点ずつ濃さを決めて、細かいむらを混ぜる
  const N = 512
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = N
  const ctx = canvas.getContext('2d')
  const img = ctx.createImageData(N, N)
  const rand = seededRandom('moon-halo')
  for (let y = 0; y < N; y += 1) {
    for (let x = 0; x < N; x += 1) {
      const d = Math.hypot(x + 0.5 - N / 2, y + 0.5 - N / 2) / (N / 2) // 真ん中 0 〜 端 1
      const fall = Math.max(0, 1 - d / 0.92)
      const a = 0.5 * fall * fall * fall // 端へ向かって、傾きも 0 になる
      const i = (y * N + x) * 4
      img.data[i] = 232
      img.data[i + 1] = 230
      img.data[i + 2] = 220
      img.data[i + 3] = Math.max(0, Math.min(255, Math.round(a * 255 + (a > 0 ? (rand() - 0.5) * 2.4 : 0))))
    }
  }
  ctx.putImageData(img, 0, 0)
  const tex = new THREE.CanvasTexture(canvas)
  tex.colorSpace = THREE.SRGBColorSpace
  return tex
}

// 月の明るい側が、空の上でどちらを向くか（絵を回す角度。0 で右・左回りが正）。
// 月を正面に見て、天頂のほうを上にしたときの、太陽の向き。月の傾き（夕方の三日月が舟の形に寝る、など）がこれで決まる
const moonTiltTmp = { u: new THREE.Vector3(), r: new THREE.Vector3() }
function moonTilt(moonDir, sunDir) {
  const { u, r } = moonTiltTmp
  u.set(0, 1, 0).addScaledVector(moonDir, -moonDir.y)
  if (u.lengthSq() < 1e-8) return 0 // 月が真上（この庭の場所では起きない）
  u.normalize()
  r.crossVectors(moonDir, u)
  return Math.atan2(sunDir.dot(u), sunDir.dot(r))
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

// 空の球に太陽・月・星を足す（どれも空の球の子なので、カメラに付いて回る）。
// 透ける物の中でいちばん先に描き、その次に遠くの山並みを描く（山の後ろから昇り、山の後ろに沈む。「遠くの山並み」）
const SKY_BODY_ORDER = -0.5
const MOUNTAIN_ORDER = -0.4
function buildSkyBodies(sky) {
  const noPick = (o) => { o.raycast = () => {}; o.userData.gardenNoAO = true; o.userData.gardenNoBlockView = true; return o }
  const sun = noPick(new THREE.Sprite(new THREE.SpriteMaterial({ map: makeSunTexture(), fog: false, depthWrite: false, transparent: true })))
  sun.scale.set(70, 70, 1)
  sun.renderOrder = SKY_BODY_ORDER
  sky.add(sun)
  const moonTex = makeMoonTexture()
  const moon = noPick(new THREE.Sprite(new THREE.SpriteMaterial({ map: moonTex, fog: false, depthWrite: false, transparent: true })))
  moon.scale.set(MOON_SIZE, MOON_SIZE, 1)
  moon.renderOrder = SKY_BODY_ORDER
  const moonHalo = noPick(new THREE.Sprite(new THREE.SpriteMaterial({ map: makeMoonHaloTexture(), fog: false, depthWrite: false, transparent: true, opacity: 0 })))
  moonHalo.scale.set(MOON_SIZE * 3.4, MOON_SIZE * 3.4, 1)
  moonHalo.renderOrder = SKY_BODY_ORDER
  sky.add(moonHalo) // 月より先に足す（同じ順番の物は、足した順に描かれる。明るみの上に月を描く）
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
  stars.renderOrder = SKY_BODY_ORDER
  sky.add(stars)
  return { sun, moon, moonTex, moonHalo, stars }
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
    mat = softMaterial({ color, gradientMap: TOON_GRADIENT, ...matExtra })
    if (!extra.transparent && !noSnow) addSnowCover(mat) // 水（池）には積もらせない
    toonCache.set(key, mat)
  }
  return mat
}

// 積雪: 上を向いた面（地面・屋根・木の茂みのてっぺん）ほど白くする。SNOW_COVER.value は 0（なし）〜1（一面）。
// 薄く積もっているときは、場所ごとのむらで白い所と緑の所がまだらになる
const SNOW_COVER = { value: 0 }
// 霜（「空と地面に起きること」）: 雪の無い冷えた間、上を向いた面に薄い白を細かいむらで重ねる。0（なし）か 1
const FROST_COVER = { value: 0 }
// 雪が積もっているあいだは隠す物（花・芽・つぼみ・枯れた茎）と、それを見せる「花の季節」の段階。
// 段階は本体（main.lua の「花の季節」の節）が決めて GardenSky の属性 FlowerStage に載せる:
// 0 花が無い（冬の雪で終わった・春の芽の前）／1 芽／2 つぼみ／3 花。雪が解けても、段階が合わない物は出さない
const SNOW_HIDDEN = new Map() // 物 → 見せる段階の並び
const SNOW_HIDE_FROM = 0.5 // SNOW_COVER がこれ以上（積雪 2.5cm ほど）で隠す
const STAGE_BLOOM = [3]
// 芝と野原の一年（本体が GardenSky の属性 GrassTone に載せる。main.lua「芝と野原の一年」の節）。
//   0 枯れ色・1 若草・2 今までの緑・3 夏の深い緑・4 黄ばんだ緑・5 枯れ色（0 と同じ）。間の値は、隣どうしの色を混ぜる
// 属性が数で届かない庭（古い本体）は、今までの緑のまま。
// 色は、今までの緑（物ごとに違う）から作る: 色あいを hue へ pull だけ寄せ、鮮やかさと明るさに sat・light を掛ける
// （芝生・野原・すき間の土台・遠くの丘の、もとの色の違いがそのまま残る）
const GRASS_LOOKS = [
  { hue: 0.15, pull: 0.9, sat: 0.5, light: 1 }, // 黄みを強くすると、砂地に見えた（試しの庭の絵で見た）。少し緑を残す
  { hue: 0.2, pull: 0.75, sat: 0.95, light: 1.06 },
  null,
  { hue: 0.29, pull: 0.5, sat: 0.95, light: 0.92 },
  { hue: 0.17, pull: 0.7, sat: 0.8, light: 1 },
]
const GRASS = new Map() // 草の色を持つ物 → 塗り直す関数（tone を受け取る）
const grassHsl = { h: 0, s: 0, l: 0 }
const grassTmp = new THREE.Color()
function grassLook(out, base, n) {
  const look = GRASS_LOOKS[n % GRASS_LOOKS.length]
  if (!look) return out.copy(base)
  base.getHSL(grassHsl, THREE.SRGBColorSpace)
  return out.setHSL(grassHsl.h + (look.hue - grassHsl.h) * look.pull, Math.min(1, grassHsl.s * look.sat), Math.min(1, grassHsl.l * look.light), THREE.SRGBColorSpace)
}
// 今までの緑 base から、tone の色を out に作る（out と base は別の物にすること）
function grassColor(out, base, tone) {
  if (typeof tone !== 'number' || !Number.isFinite(tone)) return out.copy(base)
  const t = Math.min(5, Math.max(0, tone))
  const i = Math.min(4, Math.floor(t))
  grassLook(out, base, i)
  const f = t - i
  return f > 0 ? out.lerp(grassLook(grassTmp, base, i + 1), f) : out
}
function grassTone() {
  const o = globalThis.__gardenGrassTone // 撮影の確かめ用
  return typeof o === 'number' && Number.isFinite(o) ? o : SEASON.grass
}
// 草の色を持つ物を登録して、いまの色で塗る
function growGrass(obj, paint) {
  GRASS.set(obj, paint)
  obj.userData.grassShown = grassTone()
  paint(obj.userData.grassShown)
  return obj
}
// 色が替わった物だけ塗り直す（空を塗り直すたびに呼ぶ。替わるのは 1 日に 1 回ほど）
function paintGrass() {
  const tone = grassTone()
  for (const [obj, paint] of GRASS) {
    if (obj.userData.grassShown === tone) continue
    obj.userData.grassShown = tone
    paint(tone)
  }
}
// 草の色の物だけが持つ塗り（toon() の塗りは、同じ色のほかの物と使い回しているので、色を替えられない）
// 木の素材: 物の長い向き（axis）に沿った木目と、少しの色むら
const woodCache = new Map()
function woodMaterial(color, axis = 'x', extra = {}) {
  const key = `${color}|${axis}|${JSON.stringify(extra)}`
  if (woodCache.has(key)) return woodCache.get(key)
  const mat = softMaterial({ color, ...extra })
  addSnowCover(mat, { x: 1, y: 2, z: 3 }[axis])
  woodCache.set(key, mat)
  return mat
}
// 瓦: 釉薬のかすかなつや。雪の面（roofSnow）が出ている間は、瓦そのものは薄く粉をかぶるだけにする
let tileMat = null
function tileMaterial() {
  if (!tileMat) {
    tileMat = softMaterial({ color: 0xffffff, roughness: 0.62 })
    addSnowCover(tileMat, 0, { tile: true })
  }
  return tileMat
}
// 塗った木（家の壁・扉）: 木目がうっすら透ける
function paintMaterial(color, axis = 'y', grain = 0.35) {
  const key = `paint|${color}|${axis}|${grain}`
  if (woodCache.has(key)) return woodCache.get(key)
  const mat = softMaterial({ color, roughness: 0.78 })
  addSnowCover(mat, { x: 1, y: 2, z: 3 }[axis], { grain })
  woodCache.set(key, mat)
  return mat
}
// 家の素材。kind: boards 細い溝の板壁／stone 不揃いな石積み／blocks 四角い石積み／grain 塗った木
function houseMaterial(kind, color) {
  if (kind === 'grain') return paintMaterial(color, 'y', 0.4)
  const key = `house|${kind}|${color}`
  if (woodCache.has(key)) return woodCache.get(key)
  const mat = softMaterial({ color, roughness: kind === 'boards' ? 0.85 : 0.95 })
  addSnowCover(mat, 0, { surface: kind })
  woodCache.set(key, mat)
  return mat
}
// 塗った木材（柱・梁・枠・破風板）。1 本ごとの座標（vT: x が長い向き）で、木目・角の光・継ぎ目の影を描く。
// vInfo: x 種（1 本ごとに違う）・y 明るさ・z / w 両端が継ぎ目か（1 なら影を落とす）
const TIMBER_GLSL = `{
  vec3 td = max(vHalf - abs(vT), 0.0);
  float tMin = min(td.x, min(td.y, td.z));
  float tEdge = td.x + td.y + td.z - tMin - max(td.x, max(td.y, td.z)); // いちばん近い角までの距離
  float across = vT.y + vT.z * 0.83 + vInfo.x * 17.0;
  float near = 1.0 - smoothstep(9.0, 26.0, length(vViewPosition)); // 遠くでは細かい模様を消す（ちらつき防止）
  float wave = snowNoise(vec2(vT.x * 1.1 + vInfo.x * 9.0, across * 3.0));
  float grainA = snowNoise(vec2(across * 34.0 + wave * 2.5, vT.x * 1.5 + vInfo.x * 5.0));
  float grainB = snowNoise(vec2(across * 95.0, vT.x * 4.0 + vInfo.x * 3.0));
  float g = grainA * 0.62 + grainB * 0.38;
  float worn = snowNoise(vec2(vT.x * 5.0 + vInfo.x * 31.0, across * 1.3));
  float px = fwidth(tEdge);
  float rim = 1.0 - smoothstep(0.018, 0.046 + 0.010 * worn + px * 0.8, tEdge); // 細くなりすぎる遠さでも 1 画素は残す
  diffuseColor.rgb *= vInfo.y;
  diffuseColor.rgb *= mix(vec3(0.985, 0.965, 0.93), vec3(1.02, 1.01, 0.99), wave);
  diffuseColor.rgb *= 1.0 - near * 0.05 * smoothstep(0.46, 0.80, g);
  // 角のすぐ内側は少し沈み、角そのものは光を拾う
  diffuseColor.rgb *= 1.0 - 0.15 * (smoothstep(0.024, 0.05, tEdge) - smoothstep(0.05, 0.13, tEdge));
  diffuseColor.rgb *= 1.0 + 0.30 * rim;
  float joint = vT.x < 0.0 ? vInfo.z : vInfo.w;
  diffuseColor.rgb *= mix(vec3(1.0), vec3(0.34, 0.27, 0.21), joint * (1.0 - smoothstep(0.004, 0.045, td.x)));
  diffuseColor.rgb *= 1.0 - joint * 0.24 * (1.0 - smoothstep(0.03, 0.26, td.x));
  roughnessFactor = mix(0.56 + 0.22 * g, 0.36, rim);
  // 木目の浅い溝
  float th = g * 0.0012 * near;
  vec3 tpx = dFdx(-vViewPosition);
  vec3 tpy = dFdy(-vViewPosition);
  vec3 tr1 = cross(tpy, normal);
  vec3 tr2 = cross(normal, tpx);
  float tdet = dot(tpx, tr1) * faceDirection;
  normal = normalize(abs(tdet) * normal - sign(tdet) * (dFdx(th) * tr1 + dFdy(th) * tr2));
}`
const HOUSE_SURFACES = {
  land: `
  float lv = length(vViewPosition);
  diffuseColor.rgb *= 0.90 + 0.12 * snowNoise(vLocalP.xz * 0.045) + 0.09 * snowNoise(vLocalP.xz * 0.21 + 5.0) * (1.0 - smoothstep(200.0, 500.0, lv));`,
  field: `
  // 庭から奥へ走るうね。画面で細かくなりすぎる所は消す（ちらつきと縞の濁りを防ぐ）
  float fa = atan(vLocalP.z, vLocalP.x) * 57.29578 / 0.36;
  float fw = fwidth(fa);
  float fr = length(vLocalP.xz);
  float wob = snowNoise(vLocalP.xz * 0.12) * 0.25;
  float rowS = smoothstep(0.18, 0.5, abs(fract(fa + wob) - 0.5));
  float rowK = 1.0 - smoothstep(0.25, 0.7, fw);
  diffuseColor.rgb *= mix(1.0, 0.80 + 0.30 * rowS, rowK);
  float clumps = snowNoise(vec2(fa * 2.6, fr * 0.55));
  diffuseColor.rgb *= mix(1.0, 0.88 + 0.24 * clumps, rowK);
  diffuseColor.rgb *= 0.92 + 0.16 * snowNoise(vLocalP.xz * 0.035 + 3.0);`,
  boards: `
  float bw = 0.40;
  float id = floor(hp.x / bw);
  float fx = abs(fract(hp.x / bw) - 0.5) * bw; // 板の真ん中からの距離
  float aa = fwidth(hp.x) + 0.004;
  float groove = smoothstep(bw * 0.5 - 0.022 - aa, bw * 0.5 - 0.004, fx);
  float board = snowHash(vec2(id, 3.7));
  float gr = snowNoise(vec2(hp.x * 24.0 + board * 40.0, hp.y * 0.9)) * 0.6 + snowNoise(vec2(hp.x * 70.0, hp.y * 2.5 + board * 9.0)) * 0.4;
  float wash = snowNoise(hp * 0.55 + 3.0) * 0.6 + snowNoise(hp * 1.7) * 0.4;
  diffuseColor.rgb *= 0.93 + 0.08 * board;
  diffuseColor.rgb *= 0.95 + 0.09 * gr;
  diffuseColor.rgb *= mix(vec3(0.95, 0.91, 0.84), vec3(1.05, 1.04, 1.02), wash);
  diffuseColor.rgb *= mix(vec3(1.0), vec3(0.70, 0.60, 0.46), groove * 0.75);`,
  stone: `
  vec2 sp = hp * vec2(1.9, 3.3);
  vec2 ip = floor(sp);
  float d1 = 9.0; float d2 = 9.0; vec2 cid = vec2(0.0);
  for (int a = -1; a <= 1; a++) for (int b = -1; b <= 1; b++) {
    vec2 c = ip + vec2(float(a), float(b));
    vec2 o = c + 0.5 + (vec2(snowHash(c), snowHash(c + 19.7)) - 0.5) * 0.78;
    vec2 dv = abs(sp - o);
    float dd = pow(pow(dv.x, 2.6) + pow(dv.y, 2.6), 1.0 / 2.6);
    if (dd < d1) { d2 = d1; d1 = dd; cid = c; } else if (dd < d2) d2 = dd;
  }
  float edge = d2 - d1;
  float tone = snowHash(cid + 5.3);
  vec3 sc = mix(vec3(0.80, 0.78, 0.76), vec3(1.14, 1.08, 0.98), tone);
  sc *= mix(vec3(1.0), vec3(1.05, 0.95, 0.86), step(0.7, snowHash(cid + 11.1)));
  sc *= 0.88 + 0.24 * snowNoise(hp * 9.0);
  sc *= 0.84 + 0.2 * smoothstep(0.0, 0.42, edge);
  diffuseColor.rgb *= mix(vec3(0.60, 0.55, 0.50), sc, smoothstep(0.03, 0.12, edge));`,
  blocks: `
  float rowH = 0.36;
  float rid = floor(hp.y / rowH);
  float off = snowHash(vec2(rid, 1.0));
  float bw2 = 0.48 + 0.16 * snowHash(vec2(rid, 8.0));
  float cx = hp.x / bw2 + off * 3.0 + 0.10 * (snowNoise(hp * 5.0) - 0.5);
  float cy = hp.y / rowH + 0.14 * (snowNoise(hp * 4.0 + 7.0) - 0.5);
  vec2 cell2 = vec2(floor(cx), rid);
  float e2 = min(min(fract(cx), 1.0 - fract(cx)) * bw2, min(fract(cy), 1.0 - fract(cy)) * rowH);
  float tone2 = snowHash(cell2 + 2.0);
  vec3 bc = mix(vec3(0.80, 0.76, 0.73), vec3(1.16, 1.10, 1.0), tone2);
  bc *= 0.88 + 0.24 * snowNoise(hp * 8.0);
  bc *= 0.86 + 0.16 * smoothstep(0.0, 0.08, e2);
  diffuseColor.rgb *= mix(vec3(0.62, 0.56, 0.50), bc, smoothstep(0.008, 0.03, e2));`,
}
// 灯りのともった室内の絵（元デザイン: 昼も暖かく灯っていて、白いレースのカーテンと、窓辺の鉢植えが見える）。
// cols は窓の割り数（0 は扉の小窓＝灯りだけ）
function roomPane(w, hh, cols, seed) {
  const key = `room:${w.toFixed(2)}x${hh.toFixed(2)}:${cols}`
  if (paneMatCache.has(key)) return paneMatCache.get(key)
  const k = 220
  const W = Math.round(w * k)
  const H = Math.round(hh * k)
  const c = document.createElement('canvas')
  c.width = W
  c.height = H
  const g = c.getContext('2d')
  const rand = seededRandom(key)
  const base = g.createLinearGradient(0, 0, 0, H)
  base.addColorStop(0, '#c9772c')
  base.addColorStop(0.45, '#eda63a')
  base.addColorStop(1, '#fbd05e')
  g.fillStyle = base
  g.fillRect(0, 0, W, H)
  for (let i = 0; i < 26; i += 1) { // 壁の明暗のむら
    const x = rand() * W; const y = rand() * H; const r = (0.12 + rand() * 0.25) * W
    const s = g.createRadialGradient(x, y, 0, x, y, r)
    s.addColorStop(0, rand() < 0.5 ? 'rgba(255,214,110,0.28)' : 'rgba(190,96,30,0.2)')
    s.addColorStop(1, 'rgba(0,0,0,0)')
    g.fillStyle = s
    g.fillRect(0, 0, W, H)
  }
  for (const u of cols === 3 ? [0.3, 0.7] : [0.5]) { // 灯り
    const s = g.createRadialGradient(W * u, H * 0.66, 0, W * u, H * 0.66, W * 0.42)
    s.addColorStop(0, 'rgba(255,250,205,1)')
    s.addColorStop(0.3, 'rgba(255,234,140,0.75)')
    s.addColorStop(1, 'rgba(255,220,120,0)')
    g.fillStyle = s
    g.fillRect(0, 0, W, H)
  }
  if (cols > 0) {
    const cw = (cols === 3 ? 0.27 : 0.36) * W
    for (const side of [0, 1]) { // 白いカーテン: 上は広く、下へ細くなる。ひだを縦に入れる
      const X = (u) => (side ? W - u * cw : u * cw)
      g.beginPath()
      g.moveTo(X(-0.1), 0)
      g.lineTo(X(1), 0)
      g.bezierCurveTo(X(0.96), H * 0.4, X(0.7), H * 0.62, X(0.42), H * 0.84)
      g.lineTo(X(0.4), H)
      g.lineTo(X(-0.1), H)
      g.closePath()
      const cl = g.createLinearGradient(0, 0, 0, H)
      cl.addColorStop(0, 'rgba(246,234,222,0.97)')
      cl.addColorStop(1, 'rgba(255,240,205,0.93)')
      g.fillStyle = cl
      g.fill()
      g.save()
      g.clip()
      for (let i = 0; i < 9; i += 1) {
        const u = 0.06 + i * 0.11
        g.strokeStyle = i % 2 ? 'rgba(178,140,128,0.42)' : 'rgba(255,255,250,0.7)'
        g.lineWidth = cw * (0.02 + rand() * 0.035)
        g.beginPath()
        g.moveTo(X(u), 0)
        g.bezierCurveTo(X(u * 0.97), H * 0.4, X(u * 0.75), H * 0.65, X(u * 0.45), H)
        g.stroke()
      }
      g.restore()
    }
    // 窓辺の鉢植え: 割りごとに 1 つ
    for (let n = 0; n < cols; n += 1) {
      const px = W * ((n + 0.5) / cols) + (rand() - 0.5) * 6
      const pw = Math.min(W / cols * 0.5, 0.4 * k)
      const ph = 0.2 * k
      const py = H - 0.07 * k
      const greens = ['#4f7d2c', '#6c9a38', '#86b048', '#3f6a28', '#9fc35a']
      for (let i = 0; i < 46; i += 1) {
        const a = rand() * Math.PI
        const r = Math.sqrt(rand()) * pw * 0.72
        g.save()
        g.translate(px + Math.cos(a) * r, py - ph - Math.sin(a) * r * 0.85)
        g.rotate(rand() * 6.28)
        g.fillStyle = greens[Math.floor(rand() * greens.length)]
        g.beginPath()
        g.ellipse(0, 0, pw * 0.15, pw * 0.085, 0, 0, 6.29)
        g.fill()
        g.restore()
      }
      g.fillStyle = '#b5653a'
      g.beginPath()
      g.moveTo(px - pw * 0.48, py - ph)
      g.lineTo(px + pw * 0.48, py - ph)
      g.lineTo(px + pw * 0.36, py)
      g.lineTo(px - pw * 0.36, py)
      g.closePath()
      g.fill()
      g.fillStyle = '#cf7e4c'
      g.fillRect(px - pw * 0.52, py - ph - 5, pw * 1.04, ph * 0.28)
    }
  }
  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  tex.anisotropy = 8
  const mat = softMaterial({ map: tex, emissive: 0xffffff, emissiveMap: tex, roughness: 0.14 })
  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uSkyTop = WATER_SKY.top
    shader.uniforms.uSkyLow = WATER_SKY.low
    shader.fragmentShader = shader.fragmentShader.replace('#include <common>', '#include <common>\nuniform vec3 uSkyTop;\nuniform vec3 uSkyLow;')
      .replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
{
  vec3 gn = inverseTransformDirection(normal, viewMatrix);
  vec3 gv = inverseTransformDirection(normalize(vViewPosition), viewMatrix);
  vec3 gr = reflect(-gv, gn);
  float gf = 0.03 + 0.97 * pow(1.0 - max(0.0, dot(gv, gn)), 4.0);
  totalEmissiveRadiance += mix(uSkyLow, uSkyTop, smoothstep(0.0, 0.6, gr.y)) * gf * 0.6;
}`)
  }
  nightGlow(mat, 0.42, 1.0)
  paneMatCache.set(key, mat)
  return mat
}
function grassMaterial(hex, extra = {}) {
  const mat = softMaterial({ color: hex, gradientMap: TOON_GRADIENT, ...extra })
  addSnowCover(mat)
  return mat
}
// 物を外す・作り直すときに、その中の「雪で隠す物」の登録を消す（登録が残ると、外した物が丸ごと残り続け、
// 空を塗り直すたびに古い物まで見て回る。花壇は花の種類が替わるたびに作り直す。Codex 2 巡目）。草の色の登録も同じ
function forgetSnowHidden(obj) {
  obj.traverse((child) => { SNOW_HIDDEN.delete(child); GRASS.delete(child) })
}
function hideInSnow(obj, stages = STAGE_BLOOM) {
  SNOW_HIDDEN.set(obj, stages)
  return obj
}
function addSnowCover(mat, woodAxis = 0, { grain = 1, tile = false, surface = '', up = [0.3, 0.65], share = null, timber = false } = {}) {
  mat.customProgramCacheKey = () => `${timber ? 'timber:' : ''}snow:${woodAxis}:${grain}:${tile}:${surface}:${up}:${share ? 1 : 0}`
  mat.onBeforeCompile = (shader) => {
    shader.vertexShader = shader.vertexShader.replace('#include <common>', `#include <common>\nvarying vec3 vLocalP;${timber ? '\nattribute vec3 aT;\nattribute vec3 aHalf;\nattribute vec4 aInfo;\nvarying vec3 vT;\nvarying vec3 vHalf;\nvarying vec4 vInfo;' : ''}`)
      .replace('#include <begin_vertex>', `#include <begin_vertex>
${timber ? 'vT = aT; vHalf = aHalf; vInfo = aInfo;' : ''}
#ifdef USE_INSTANCING
vLocalP = (instanceMatrix * vec4(position, 1.0)).xyz;
#else
vLocalP = position;
#endif`)
    shader.uniforms.uSnow = SNOW_COVER
    shader.uniforms.uFrost = FROST_COVER
    if (share) shader.uniforms.uShare = share
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>
uniform float uSnow;
uniform float uFrost;
${share ? 'uniform float uShare;' : ''}
${timber ? 'varying vec3 vT;\nvarying vec3 vHalf;\nvarying vec4 vInfo;' : ''}
varying vec3 vLocalP;
float snowHash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float snowNoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(snowHash(i), snowHash(i + vec2(1.0, 0.0)), f.x), mix(snowHash(i + vec2(0.0, 1.0)), snowHash(i + vec2(1.0, 1.0)), f.x), f.y);
}`)
      .replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
{
  // 素材のむら: どの物にも、ごく薄い色の揺らぎ
  float mott = snowNoise(vLocalP.xy * 2.7 + vLocalP.z * 1.9) * 0.6 + snowNoise(vLocalP.zy * 9.0 + vLocalP.x * 7.0) * 0.4;
  // 遠くでは消す（細かいむらが粗く拾われて、丘に格子の模様が出た）
  diffuseColor.rgb *= mix(0.93 + 0.14 * mott, 1.0, smoothstep(25.0, 80.0, length(vViewPosition)));
  ${timber ? TIMBER_GLSL : ''}
  ${surface ? `{
  vec3 fn = abs(normalize(cross(dFdx(vLocalP), dFdy(vLocalP))));
  vec2 hp = fn.y > 0.8 ? vLocalP.xz : (fn.x > fn.z ? vLocalP.zy : vLocalP.xy);
  hp += 100.0;
  ${HOUSE_SURFACES[surface]}
  }` : ''}
#if defined(USE_COLOR) && ${surface ? 0 : 1}
  { // 小物の形（頂点の色）の茶色い所は、樹皮
    float bark = smoothstep(1.12, 1.4, vColor.r / max(vColor.g, 0.001));
    float ridge = snowNoise(vec2(atan(vLocalP.z, vLocalP.x) * 7.0 + snowNoise(vLocalP.xy * 1.7) * 1.6, vLocalP.y * 0.9)) * 0.65 + snowNoise(vec2(atan(vLocalP.z, vLocalP.x) * 21.0, vLocalP.y * 2.6)) * 0.35;
    diffuseColor.rgb *= mix(1.0, 0.55 + 0.72 * ridge, bark);
  }
#endif
  ${woodAxis ? `vec3 wp = ${woodAxis === 1 ? 'vLocalP.xyz' : woodAxis === 2 ? 'vLocalP.yxz' : 'vLocalP.zyx'};
  vec2 across = vec2(wp.y + wp.z * 0.7, wp.x);
  float ring = snowNoise(vec2(across.x * 13.0 + snowNoise(across.yx * vec2(1.1, 3.0)) * 2.4, across.y * 0.55));
  float fibre = snowNoise(vec2(across.x * 46.0, across.y * 1.6));
  diffuseColor.rgb *= mix(1.0, 0.70 + 0.36 * ring + 0.18 * fibre, ${grain.toFixed(2)});` : ''}
}
if (uSnow > 0.0) {
  vec3 snowN = inverseTransformDirection(normal, viewMatrix);
  vec3 snowP = (inverse(viewMatrix) * vec4(-vViewPosition, 1.0)).xyz;
  float n = snowNoise(snowP.xz * 0.6) * 0.7 + snowNoise(snowP.xz * 2.3) * 0.3;
  float cover = smoothstep(n - 0.08, n + 0.08, uSnow * 1.15 - 0.05);
  float up = smoothstep(${up[0].toFixed(2)}, ${up[1].toFixed(2)}, snowN.y);
  ${tile ? 'cover *= uSnow > 0.69 ? 0.12 + 0.5 * smoothstep(0.62, 0.8, n) : 1.0;' : ''}
  diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.95, 0.97, 1.0), up * cover${share ? ' * uShare' : ''});
}
if (uFrost > 0.0) {
  vec3 frostN = inverseTransformDirection(normal, viewMatrix);
  vec3 frostP = (inverse(viewMatrix) * vec4(-vViewPosition, 1.0)).xyz;
  float fine = snowNoise(frostP.xz * 5.0) * 0.6 + snowNoise(frostP.xz * 17.0) * 0.4;
  float frostUp = smoothstep(0.3, 0.65, frostN.y);
  diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.9, 0.95, 1.0), frostUp * uFrost * (0.28 + 0.34 * fine)${share ? ' * uShare' : ''});
}`)
  }
}

// 冬の庭の氷（つらら・氷の殻）と、ろうそくの炎。灯った氷の殻は、夜ほど明るく光る
const WINTER_ICE = toon(0xd8ebf8, { noSnow: true, side: THREE.DoubleSide, emissive: 0x7fa9cc, emissiveIntensity: 0.16 })
const WINTER_ICE_LIT = nightGlow(toon(0xffe7b8, { noSnow: true, side: THREE.DoubleSide, emissive: 0xffa93f, emissiveIntensity: 0.45 }), 0.45, 1.7)
const WINTER_FLAME = new THREE.MeshBasicMaterial({ color: 0xffc552 })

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
    if (!gltf || group.userData.gone) return
    const model = gltf.scene.clone(true)
    model.traverse((child) => {
      if (!child.isMesh) return
      child.material = toon(0xffffff, { vertexColors: true })
      child.castShadow = true
      child.receiveShadow = true
    })
    model.rotation.y = yaw
    forgetSnowHidden(group)
    disposeYuzuBlossoms(group) // 差し替える前の木に付けた柚子の花
    releaseParts(group)
    group.clear()
    group.add(model)
    if (onReady) onReady(group, model)
  })
  return group
}

// 庭に来る動物（main.lua「庭に来る動物」の節。役 "Animal"・属性 Kind と Pose）。
// 形は assets/animals/<名前>.glb（garden_lab の blender/prep_animal.py が整える: 足もとが原点・正面は +Z・庭の寸法）。
// 形のファイルが無い家では、単純な形で描く。
// リスは、ふだん四つ足（run）・こちらを見るとき後ろ足で立つ（sit）・幹につかまるとき四つ足の形を立てる（cling）。
const ANIMAL_MODELS = {
  squirrel: { sit: 'squirrel_sit', run: 'squirrel_run', cling: 'squirrel_run' },
  shimaenaga: { stand: 'shimaenaga', fly: 'shimaenaga' },
  shijukara: { stand: 'shijukara', fly: 'shijukara' },
  // キツネは、歩く・立つが四つ足の形（run）、寄ってきて落ち着いたときがおすわりの形（sit）
  fox: { run: 'fox_stand', sit: 'fox_sit' },
}
// まれに来る鳥（main.lua の表 RARE。2026-11-16）。小鳥と同じ動きで、形は 1 つ（立つ・飛ぶとも同じ）。
// 値は、形の無い家で描く単純な形の色（体・頭）
const RARE_BIRDS = {
  suzume: [0xd9cfc4, 0x8a4a32],
  yamagara: [0xc9763a, 0x2a2a30],
  gojukara: [0xf2f2f0, 0x8094b0],
  kakesu: [0xa89088, 0xb06a48],
  tsugumi: [0xe8ddd0, 0x4a3a34],
  uso: [0xa9adb5, 0x2a2a30],
  mahiwa: [0xe6d94a, 0x2a2a30],
  atori: [0xe08a3c, 0x2a2a30],
  kirenjaku: [0xb9a79c, 0xc79a80],
  kibitaki: [0xf2c21e, 0x1e1e22],
  ooruri: [0xf2f2f0, 0x1f45c8],
  benimashiko: [0xd9566e, 0xe8a8b4],
  nobitaki: [0xe08a3c, 0x1e1e22],
}
for (const name of Object.keys(RARE_BIRDS)) ANIMAL_MODELS[name] = { stand: name, fly: name }
// まれに来る動物（main.lua の表 RARE。2026-11-17）。動きは前からいる動物の型を借りるので、姿勢の名前もその型と同じ。
//   シマリス … リスの型（sit・run・cling）。 ウサギ・シカ・子ギツネ … キツネの型（run・sit。ウサギとシカは形が 1 つ）。
//   アマガエル … 池の型（sit だけ）
// color は、形の無い家で描く単純な形の色
const RARE_BEASTS = {
  shimarisu: { color: 0xc98a4a, poses: { sit: 'shimarisu_sit', run: 'shimarisu_run', cling: 'shimarisu_run' } },
  yukiusagi: { color: 0xf6f6f2, poses: { run: 'yukiusagi', sit: 'yukiusagi' } },
  ezoshika: { color: 0xa9774f, poses: { run: 'ezoshika', sit: 'ezoshika' } },
  kogitsune: { color: 0xe08a3c, poses: { run: 'kogitsune_stand', sit: 'kogitsune_sit' } },
  amagaeru: { color: 0x7cc242, poses: { sit: 'amagaeru' } },
}
for (const name of Object.keys(RARE_BEASTS)) ANIMAL_MODELS[name] = RARE_BEASTS[name].poses
const ANIMAL_CLING_GAP = 0.2 // 幹につかまるとき、物の真ん中から足の裏までの幅
const animalCache = new Map()
function loadAnimal(name) {
  if (!animalCache.has(name)) {
    animalCache.set(name, propLoader.loadAsync(`/assets/animals/${name}.glb`).then((gltf) => {
      // 塗りは、読み込んだときに 1 回だけ作る。姿勢が変わるたびに絵を作り直すので、そのたびに作ると溜まっていく
      // （写しは形と塗りを元の物と共有する）。
      // 庭の木や柵と同じ塗り（段のある明るさ）にする。生成モデルの素材のままだと、木陰で黒く沈む
      gltf.scene.traverse((child) => {
        if (!child.isMesh) return
        child.castShadow = true
        child.receiveShadow = true
        const map = child.material && child.material.map
        if (map) child.material = softMaterial({ map, gradientMap: TOON_GRADIENT })
      })
      return gltf
    }).catch(() => null))
  }
  return animalCache.get(name)
}

// 単純な形の球も、同じ大きさなら 1 つを使い回す（作り直しのたびに溜めない）
const animalSphereCache = new Map()
function animalSphere(radius, w, h) {
  const key = `${radius.toFixed(4)}|${w}|${h}`
  if (!animalSphereCache.has(key)) animalSphereCache.set(key, sharedGeo(new THREE.SphereGeometry(radius, w, h)))
  return animalSphereCache.get(key)
}

function buildAnimalFallback(kind, size) {
  const group = new THREE.Group()
  const h = size[1]
  const rare = RARE_BIRDS[kind]
  const bird = kind === 'shimaenaga' || kind === 'shijukara' || rare !== undefined
  const beast = RARE_BEASTS[kind]
  const bodyColor = rare ? rare[0] : beast ? beast.color : kind === 'squirrel' ? 0x9a7b62 : kind === 'fox' ? 0xe08a3c : kind === 'shimaenaga' ? 0xfaf6f0 : 0x8f9bb0
  const body = shadowed(new THREE.Mesh(animalSphere(h * 0.32, 12, 10), toon(bodyColor, { noSnow: true })))
  body.scale.set(1, bird ? 1 : 0.8, bird ? 1.1 : 1.5)
  body.position.y = h * (bird ? 0.42 : 0.32)
  group.add(body)
  const head = shadowed(new THREE.Mesh(animalSphere(h * 0.22, 12, 10), toon(rare ? rare[1] : kind === 'shijukara' ? 0x2a2a30 : bodyColor, { noSnow: true })))
  head.position.set(0, h * (bird ? 0.72 : 0.6), h * (bird ? 0.2 : 0.42))
  group.add(head)
  const tail = shadowed(new THREE.Mesh(animalSphere(h * 0.2, 10, 8), toon(bird ? 0x3a3030 : 0x7d6250, { noSnow: true })))
  tail.scale.set(bird ? 0.35 : 0.8, bird ? 0.25 : 1.6, bird ? 1.8 : 0.8)
  tail.position.set(0, h * (bird ? 0.42 : 0.62), -h * (bird ? 0.5 : 0.48))
  group.add(tail)
  return group
}

function buildAnimal(entity, size) {
  const group = new THREE.Group()
  group.userData.dynamicRole = 'Animal'
  const kind = String(entity.attributes?.Kind || 'squirrel')
  const pose = String(entity.attributes?.Pose || '')
  // 物の向き（-Z）へ形の正面（+Z）を向け、足もとを物の下の面に合わせる
  const pitch = new THREE.Group()
  const holder = new THREE.Group()
  holder.rotation.y = Math.PI
  if (pose === 'cling') {
    pitch.rotation.x = Math.PI / 2 // 頭を上に、腹を幹（物の向いている先）へ
    holder.position.y = -ANIMAL_CLING_GAP
  } else {
    holder.position.y = -size[1] / 2
  }
  pitch.add(holder)
  group.add(pitch)
  holder.add(buildAnimalFallback(kind, size))
  const name = (ANIMAL_MODELS[kind] || {})[pose] || Object.values(ANIMAL_MODELS[kind] || {})[0]
  if (name) {
    void loadAnimal(name).then((gltf) => {
      if (!gltf) return
      holder.clear()
      holder.add(gltf.scene.clone(true)) // 写しは、形と塗りを元の物と共有する（loadAnimal で 1 回だけ作った物）
    })
  }
  return group
}

// 巣箱（main.lua の「巣箱」の節）。正面（丸い穴）は物の向き（-Z）で、背中（+Z）の板が幹に付く。
// 小鳥とひなは、本体の属性で描く（絵と説明が同じ値を見る）:
//   NestStage … look / build / sit / feed / peek / fledge（使っていない間は空）
//   NestScene … hole 穴のふちにつかまる・roof 屋根の上・face 穴の奥に顔・chick ひなが穴から顔を出す・
//               chick_parent ひなと、屋根の上の親鳥・fledge 巣立ったひなが屋根に並ぶ・none 姿が見えない
//   NestKind  … 鳥の種類（庭に来る小鳥と同じ形を、巣箱に合わせて小さく置く）
const NEST_BIRD_SCALE = 0.62
const NEST_CHICK_SCALE = 0.5
// 足もとが原点・正面が +Z の小鳥。carry は、くちばしの先に付ける物（moss 苔・bug 虫・gape ひなの黄色いくちばし）
function nestBird(kind, scale, carry) {
  const bird = new THREE.Group()
  bird.scale.setScalar(scale)
  const body = new THREE.Group()
  bird.add(body)
  body.add(buildAnimalFallback(kind, [0.75, 0.75, 0.75]))
  const name = (ANIMAL_MODELS[kind] || {}).stand
  if (name) {
    void loadAnimal(name).then((gltf) => {
      if (!gltf) return
      body.clear()
      body.add(gltf.scene.clone(true)) // 写しは、形と塗りを元の物と共有する
    })
  }
  if (carry) {
    const color = carry === 'moss' ? 0x6f9a3a : carry === 'bug' ? 0xa8cc4e : 0xf2c63c
    const item = shadowed(new THREE.Mesh(new THREE.SphereGeometry(0.07, 8, 6), toon(color, { noSnow: true })))
    if (carry === 'moss') item.scale.set(1.7, 0.9, 1.1)
    else if (carry === 'bug') item.scale.set(2.6, 0.55, 0.55) // くちばしに、横向きにくわえる
    else item.scale.set(0.9, 0.5, 0.9)
    item.position.set(0, 0.54, carry === 'gape' ? 0.4 : 0.45)
    bird.add(item)
  }
  return bird
}

function buildNestBox(entity, size) {
  const group = new THREE.Group()
  group.userData.dynamicRole = 'NestBox'
  const [sx, sy, sz] = size
  const a = entity.attributes || {}
  const wood = woodMaterial(resolveEntityColorHex(entity), 'y')
  const dark = woodMaterial(0xa87443, 'x')
  const bottom = -sy / 2
  const zBack = sz / 2 - 0.06 // 背中の板の手前
  const zFront = zBack - sz * 0.64 // 正面の板
  const topFront = bottom + sy * 0.615
  const topBack = topFront + 0.12
  const bodyW = sx * 0.78
  // 背中の板（箱より上へ出る。ここで幹に留める）
  const board = shadowed(new THREE.Mesh(new RoundedBoxGeometry(sx * 0.6, sy, 0.06, 2, 0.02), dark))
  board.position.set(0, 0, sz / 2 - 0.03)
  group.add(board)
  // 箱（横から見ると、上が後ろへ高くなる台形）。形は (z, y) で描いて、横へ押し出す
  const side = new THREE.Shape()
  side.moveTo(zFront, bottom)
  side.lineTo(zBack, bottom)
  side.lineTo(zBack, topBack)
  side.lineTo(zFront, topFront)
  side.closePath()
  const bodyGeo = new THREE.ExtrudeGeometry(side, { depth: bodyW, bevelEnabled: false })
  bodyGeo.translate(0, 0, -bodyW / 2)
  const body = shadowed(new THREE.Mesh(bodyGeo, wood))
  body.rotation.y = -Math.PI / 2 // 形の x を、物の z へ向ける
  group.add(body)
  // 屋根（前へ下がる板。前に少し張り出す）
  const roofFrontZ = -sz / 2 + 0.02
  const slope = (topBack - topFront) / (zBack - zFront)
  const roofFrontY = topFront - (zFront - roofFrontZ) * slope
  const roofLen = Math.hypot(zBack - roofFrontZ, topBack - roofFrontY)
  const roof = shadowed(new THREE.Mesh(new RoundedBoxGeometry(sx, 0.07, roofLen, 2, 0.022), dark))
  roof.position.set(0, (topBack + roofFrontY) / 2 + 0.035, (zBack + roofFrontZ) / 2)
  roof.rotation.x = -Math.atan(slope)
  const roofCap = snowCap(sx - 0.02, roofLen - 0.02, `nest:${entity.name}`, { k: 0.6, over: 0.015 })
  roofCap.position.y = 0.03
  roof.add(roofCap)
  group.add(roof)
  // 正面の板（丸い穴をくり抜く）。穴の奥は暗い色。中の小鳥は、この板の厚みの分だけ奥に見える
  const holeY = bottom + sy * 0.4
  const holeR = 0.115
  const plateT = 0.06
  const face = new THREE.Shape()
  face.moveTo(-bodyW / 2, bottom)
  face.lineTo(bodyW / 2, bottom)
  face.lineTo(bodyW / 2, topFront)
  face.lineTo(-bodyW / 2, topFront)
  face.closePath()
  const cut = new THREE.Path()
  cut.absarc(0, holeY, holeR, 0, Math.PI * 2, true)
  face.holes.push(cut)
  const plate = shadowed(new THREE.Mesh(new THREE.ExtrudeGeometry(face, { depth: plateT, bevelEnabled: false, curveSegments: 20 }), wood))
  plate.position.z = zFront - plateT
  group.add(plate)
  const hole = new THREE.Mesh(new THREE.CircleGeometry(holeR, 20), new THREE.MeshBasicMaterial({ color: 0x241b15 }))
  hole.rotation.y = Math.PI
  hole.position.set(0, holeY, zFront - 0.004)
  group.add(hole)
  const rim = new THREE.Mesh(new THREE.TorusGeometry(holeR + 0.012, 0.018, 6, 20), dark)
  rim.position.set(0, holeY, zFront - plateT - 0.002)
  group.add(rim)

  const stage = String(a.NestStage || '')
  const scene = String(a.NestScene || 'none')
  const kind = String(a.NestKind || 'shijukara')
  if (!stage || scene === 'none') return group
  const carry = stage === 'build' ? 'moss' : (stage === 'feed' || stage === 'peek') ? 'bug' : null
  const roofY = (zAt) => roofFrontY + (zAt - roofFrontZ) * slope + 0.07
  // 屋根の上にとまる（外を向いて、少し横を向く）
  const onRoof = (bird, x, turn) => {
    const z = (zBack + roofFrontZ) / 2
    bird.position.set(x, roofY(z), z)
    bird.rotation.y = Math.PI + turn
    group.add(bird)
  }
  // 穴から顔を出す（体は箱の中。顔だけ、穴の前に出る）
  const inHole = (bird, scale, out) => {
    bird.rotation.y = Math.PI
    bird.position.set(0, holeY - 0.55 * scale, zFront + 0.33 * scale - out)
    group.add(bird)
  }
  if (scene === 'hole') {
    // 穴の下につかまって、頭を穴へ向ける（腹を板へ・頭を上へ）
    const bird = nestBird(kind, NEST_BIRD_SCALE, carry)
    bird.rotation.x = -0.9
    bird.position.set(0, holeY - 0.4, zFront - plateT + 0.03)
    group.add(bird)
  } else if (scene === 'roof') {
    onRoof(nestBird(kind, NEST_BIRD_SCALE, carry), 0, 0.7)
  } else if (scene === 'face') {
    inHole(nestBird(kind, NEST_BIRD_SCALE, null), NEST_BIRD_SCALE, 0.0)
  } else if (scene === 'chick' || scene === 'chick_parent') {
    inHole(nestBird(kind, NEST_CHICK_SCALE, 'gape'), NEST_CHICK_SCALE, 0.03) // これより前へ出すと、足の先が板の前に見える
    if (scene === 'chick_parent') onRoof(nestBird(kind, NEST_BIRD_SCALE, 'bug'), 0.05, 0.7)
  } else if (scene === 'fledge') {
    onRoof(nestBird(kind, NEST_CHICK_SCALE, 'gape'), -0.26, 0.5)
    onRoof(nestBird(kind, NEST_CHICK_SCALE, 'gape'), 0.0, -0.2)
    onRoof(nestBird(kind, NEST_CHICK_SCALE, 'gape'), 0.26, -0.6)
  }
  return group
}

// 落ち葉の山（main.lua の「落ち葉の山」の節）。木の下に積もった落ち葉は、木の飾り（dressSeasonTree の addFallenLeaves）が描く。
// 山の葉は、木の下の葉と同じ形・同じ色の表（LEAF_AUTUMN・LEAF_FALLEN）で描く。
// 色（属性 Tone）: 0〜4 もとの木の紅葉の色（LeafTone）・5 茶色くなった葉・9 違う色を重ねた山
const LEAF_MOLD = [0x6b5236, 0x57422c, 0x7a6040] // 朽ちた落ち葉
function pilePalette(tone) {
  if (tone === 5) return LEAF_FALLEN
  if (!(tone >= 0 && tone < LEAF_AUTUMN.length)) return [...LEAF_AUTUMN, LEAF_FALLEN[0], LEAF_FALLEN[2]]
  const main = LEAF_AUTUMN[tone]
  return [main, main, main, LEAF_AUTUMN[2], LEAF_FALLEN[0], LEAF_FALLEN[2]] // 木の下の葉と同じ混ぜ方
}
// 葉を、面に沿わせてまとめて置く。spots は { p: [x, y, z], n: [nx, ny, nz], s: 大きさ, c: 色 } の並び。
// 作った物は group.userData.yuzuBlossoms に入れる（作り直し・片付けのときに disposeYuzuBlossoms が捨てる）
function scatterPileLeaves(group, seed, spots, extra = {}) {
  if (!spots.length) return
  const rand = seededRandom(`${seed}:spin`)
  const mesh = new THREE.InstancedMesh(MAPLE_LEAF_GEO, toon(0xffffff, { side: THREE.DoubleSide, flatShading: true, ...extra }), spots.length)
  const m = new THREE.Matrix4()
  const n = new THREE.Vector3()
  const d = new THREE.Vector3()
  const x = new THREE.Vector3()
  const s = new THREE.Vector3()
  const p = new THREE.Vector3()
  const tone = new THREE.Color()
  spots.forEach((spot, i) => {
    n.set(spot.n[0], spot.n[1], spot.n[2]).normalize()
    // 面の上の、好きな向き（面の向きと直交させる）
    const turn = rand() * Math.PI * 2
    d.set(Math.cos(turn), 0, Math.sin(turn))
    d.addScaledVector(n, -d.dot(n))
    if (d.lengthSq() < 1e-6) d.set(1, 0, 0)
    d.normalize()
    x.crossVectors(d, n)
    const len = (0.3 + rand() * 0.16) * spot.s
    m.makeBasis(x, d, n).scale(s.set(len, len, len)).setPosition(p.set(spot.p[0], spot.p[1], spot.p[2]))
    mesh.setMatrixAt(i, m)
    mesh.setColorAt(i, tone.setHex(spot.c))
  })
  mesh.instanceMatrix.needsUpdate = true
  if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true
  mesh.receiveShadow = true
  mesh.userData.yuzuBlossom = true
  group.add(mesh)
  group.userData.yuzuBlossoms = [...(group.userData.yuzuBlossoms || []), mesh]
}

// 落ち葉の山。当たり判定の箱（size）の中に、丸い山を描く。属性:
//   Amount 重ねた数・Tone 色・Stage（pile / mold 朽ちた落ち葉）・Wet 雨に濡れている・Frost 霜・Bloom 春の花
function buildLeafPile(entity, size) {
  const group = new THREE.Group()
  group.userData.dynamicRole = 'LeafPile'
  const a = entity.attributes || {}
  const [w, h] = size
  const seed = String(a.PropSeed || entity.name || entity.id)
  const rand = seededRandom(`pile:${seed}`)
  const amount = Math.min(40, Math.max(1, Number(a.Amount) || 1))
  const mold = a.Stage === 'mold'
  const wet = a.Wet === true
  const palette = mold ? LEAF_MOLD : pilePalette(Number(a.Tone))
  const shade = (hex, k) => new THREE.Color(hex).multiplyScalar(k).getHex()
  const dim = wet && !mold ? 0.6 : 1
  // 山の高さ: 朽ちると低くなり、濡れるとしんなりする（当たり判定の箱は変えない）
  const high = h * (mold ? 0.55 : wet ? 0.72 : 1)
  const base = -h / 2
  const dome = shadowed(new THREE.Mesh(new THREE.SphereGeometry(0.5, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2),
    toon(shade(palette[palette.length - 1], dim * 0.5))))
  dome.scale.set(w, high / 0.5, w)
  dome.position.y = base
  group.add(dome)
  // すそに、低いこぶを足す（まん丸の山に見えないように）
  for (let i = 0; i < 3; i++) {
    const ang = rand() * Math.PI * 2
    const lump = shadowed(new THREE.Mesh(dome.geometry, toon(shade(palette[i % palette.length], dim * 0.55))))
    const lw = w * (0.36 + rand() * 0.14)
    lump.scale.set(lw, (high * (0.45 + rand() * 0.2)) / 0.5, lw)
    lump.position.set(Math.cos(ang) * w * 0.34, base, Math.sin(ang) * w * 0.34)
    group.add(lump)
  }
  // 山の面の上の一点（下から kMin の割合の高さより上）と、その面の向き
  const onDome = (kMin) => {
    const ang = rand() * Math.PI * 2
    const ny = kMin + rand() * (1 - kMin)
    const nr = Math.sqrt(Math.max(0, 1 - ny * ny))
    const nx = Math.cos(ang) * nr
    const nz = Math.sin(ang) * nr
    return { p: [nx * w / 2, base + ny * high, nz * w / 2], n: [nx / (w / 2), ny / high, nz / (w / 2)] }
  }
  const spots = []
  const count = Math.round((230 + 60 * amount) * (mold ? 0.6 : 1))
  for (let i = 0; i < count; i++) {
    const at = onDome(0.05)
    spots.push({ p: [at.p[0], at.p[1] + 0.01 + rand() * 0.05, at.p[2]], n: [at.n[0] + (rand() - 0.5) * 1.1, at.n[1] + 0.2, at.n[2] + (rand() - 0.5) * 1.1], s: 0.5 + rand() * 0.35,
      c: shade(palette[Math.floor(rand() * palette.length)], dim * (0.82 + rand() * 0.3)) })
  }
  // 山のすそに、こぼれた葉
  for (let i = 0; i < 14 + 3 * amount; i++) {
    const ang = rand() * Math.PI * 2
    const r = w / 2 + 0.1 + rand() * 0.4
    spots.push({ p: [Math.cos(ang) * r, base + 0.03 + rand() * 0.02, Math.sin(ang) * r], n: [0, 1, 0],
      s: 0.55 + rand() * 0.35, c: shade(palette[Math.floor(rand() * palette.length)], dim * (0.85 + rand() * 0.25)) })
  }
  scatterPileLeaves(group, seed, spots)
  if (a.Frost === true && !mold) {
    // 霜: 白い小さな葉を、上の面に重ねる（葉のふちが白くなって見える）
    const frost = []
    for (let i = 0; i < 28 + 10 * amount; i++) {
      const at = onDome(0.3)
      frost.push({ p: [at.p[0], at.p[1] + 0.03, at.p[2]], n: at.n, s: 0.26 + rand() * 0.18, c: 0xf2f7fb })
    }
    scatterPileLeaves(group, `${seed}:frost`, frost, { noSnow: true })
  }
  if (mold && a.Bloom === true) {
    // 春の花: カタクリ（うす紫。うつむいて咲き、花びらが反り返る）とエゾエンゴサク（青い小さな花が房になる）
    const stemMat = toon(0x7f9c52, { noSnow: true })
    const leafMat = toon(0x5f9a4a, { noSnow: true })
    const pink = petalMaterial(0xc583c9)
    const blue = toon(0x5b8fe6, { noSnow: true })
    const n = 3 + Math.floor(amount / 2)
    for (let i = 0; i < n * 2; i++) {
      const at = onDome(0.3)
      const flower = new THREE.Group()
      flower.position.set(at.p[0], at.p[1], at.p[2])
      flower.rotation.y = rand() * Math.PI * 2
      const katakuri = i % 2 === 0
      const tall = katakuri ? 0.34 : 0.26
      const stem = new THREE.Mesh(new THREE.CylinderGeometry(0.014, 0.016, tall, 5), stemMat)
      stem.position.y = tall / 2
      flower.add(stem)
      for (const side of [-1, 1]) {
        const leaf = new THREE.Mesh(FLOWER_LEAF_GEO, leafMat)
        leaf.scale.set(1.1, 0.5, 0.5)
        leaf.position.set(side * 0.1, 0.03, 0)
        leaf.rotation.y = side > 0 ? 0 : Math.PI
        flower.add(leaf)
      }
      if (katakuri) {
        const bloom = shadowed(new THREE.Mesh(KATAKURI_GEO, pink))
        bloom.position.set(0.03, tall + 0.03, 0)
        flower.add(bloom)
        const heart = new THREE.Mesh(new THREE.SphereGeometry(0.026, 6, 5), pink)
        heart.position.set(0.03, tall - 0.045, 0)
        flower.add(heart)
      } else {
        for (let k = 0; k < 4; k++) {
          const bell = new THREE.Mesh(new THREE.SphereGeometry(0.04, 7, 5), blue)
          bell.scale.set(1.5, 0.8, 0.8)
          bell.position.set((k % 2 === 0 ? 1 : -1) * 0.04, tall - 0.03 + k * 0.04, 0)
          flower.add(bell)
        }
      }
      group.add(flower)
    }
  }
  return group
}

// 畑と種まき（main.lua「畑と種まき」の節）。
// 畑（Field）は、木の枠に土を入れた箱。当たり判定の箱の上の面が、土の面。株の育つ場所（4 つ）は、土を少し盛る。
// 場所の並び（FIELD_SLOT_X）と、かぼちゃの実の場所（FIELD_FRUIT_Z）は、main.lua の SLOT_X・FRUIT_Z と同じ値
const FIELD_SLOT_X = [-1.8, -0.6, 0.6, 1.8]
const FIELD_FRUIT_Z = [0.72, -0.72]
function buildField(entity, size) {
  const group = new THREE.Group()
  const [sx, sy, sz] = size
  const wood = toon(resolveEntityColorHex(entity))
  const dark = toon(0x8f6238)
  const top = sy / 2
  const soil = shadowed(new THREE.Mesh(new THREE.BoxGeometry(sx - 0.16, sy - 0.02, sz - 0.16), toon(0x6b4a32)))
  soil.position.y = -0.01
  group.add(soil)
  for (const [w, d, x, z] of [[sx, 0.1, 0, sz / 2 - 0.05], [sx, 0.1, 0, -sz / 2 + 0.05], [0.1, sz - 0.2, sx / 2 - 0.05, 0], [0.1, sz - 0.2, -sx / 2 + 0.05, 0]]) {
    const board = shadowed(new THREE.Mesh(new THREE.BoxGeometry(w, sy + 0.08, d), wood))
    board.position.set(x, 0.04, z)
    group.add(board)
  }
  for (const [x, z] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) {
    const post = shadowed(new THREE.Mesh(new THREE.BoxGeometry(0.16, sy + 0.18, 0.16), dark))
    post.position.set(x * (sx / 2 - 0.04), 0.09, z * (sz / 2 - 0.04))
    group.add(post)
  }
  bedSnow(group, sx, sz, sy + 0.16, top - 0.02, 0.12, 'field')
  const moundMat = toon(0x7a5639)
  for (const x of FIELD_SLOT_X) {
    const mound = new THREE.Mesh(new THREE.SphereGeometry(0.42, 12, 6), moundMat)
    mound.scale.set(1, 0.14, 1.5)
    mound.position.set(x, top - 0.03, 0)
    mound.receiveShadow = true
    group.add(mound)
  }
  return group
}

// 朝顔の種・かぼちゃの種（ひとつかみ分）: ひまわりの種と同じ低い山に、その種の色と形の粒を散らす
function buildCropSeeds(entity, size, role) {
  return seedHeap(size, `seeds:${entity.id}`, role === 'PumpkinSeeds' ? 'pumpkin' : 'asagao')
}

function buildPumpkin(entity, size) {
  const group = pumpkinFruit(size[0], size[1] * 0.92, 0xe8802c)
  group.userData.dynamicRole = 'Pumpkin'
  return group
}

// 畑の株（役 FieldPlant）。属性 Crop: sunflower / asagao / pumpkin、CropStage: 段階。
// 当たり判定の箱の中心が原点、足もと（畑の土の面）は -h/2。箱は細い（幅 0.4 まで）が、絵は箱より広く描く
function buildFieldPlant(entity, size) {
  const crop = entity.attributes?.Crop
  const stage = entity.attributes?.CropStage || 'sprout'
  let group
  if (crop === 'asagao') group = buildAsagao(entity, size, stage)
  else if (crop === 'pumpkin') group = buildPumpkinVine(entity, size, stage)
  // ひまわりは、こぼれた種のひまわりと同じ絵
  else group = buildSpilledSunflower({ ...entity, attributes: { ...(entity.attributes || {}), SunStage: stage } }, size)
  group.userData.dynamicRole = 'FieldPlant'
  return group
}

// 朝顔: 3 本の支柱と輪（あんどん仕立て）に、つるが巻き付いて上がる。花は、家のほう（+Z）に多く付ける。
// 属性 Open が付いている間だけ、花が開く（朝のうち）。Tone は花の色（1 青・2 紫・3 桃色）
const ASAGAO_TONES = [0x4a7fe6, 0x8a52d6, 0xe76aa6]
function buildAsagao(entity, size, stage) {
  const group = new THREE.Group()
  const h = size[1]
  const foot = -h / 2
  const rand = seededRandom(`asagao:${entity.attributes?.PropSeed || entity.name || entity.id}`)
  const dry = stage === 'dry'
  if (stage === 'sprout') {
    const stem = new THREE.Mesh(new THREE.CylinderGeometry(0.02, 0.025, h, 5), toon(0x7fbf5a))
    group.add(stem)
    const turn = rand() * Math.PI
    for (const side of [0, 1]) {
      const a = turn + side * Math.PI
      // 朝顔の双葉は、先が二つに割れた広い葉
      for (const split of [-0.35, 0.35]) {
        const leaf = new THREE.Mesh(FLOWER_LEAF_GEO, toon(0x79c257))
        leaf.scale.set(1.1, 0.28, 0.6)
        leaf.position.set(Math.cos(a + split) * 0.11, h / 2, Math.sin(a + split) * 0.11)
        leaf.rotation.set(0, -(a + split), 0.2)
        group.add(leaf)
      }
    }
    return group
  }
  const R = 0.27
  const H = 1.75
  const cane = toon(0xb99a5b)
  for (let i = 0; i < 3; i += 1) {
    const a = (i / 3) * Math.PI * 2 + 0.5
    const pole = shadowed(new THREE.Mesh(new THREE.CylinderGeometry(0.018, 0.02, H, 5), cane), true, false)
    pole.position.set(Math.cos(a) * R, foot + H / 2, Math.sin(a) * R)
    group.add(pole)
  }
  for (const y of [0.55, 1.1, 1.66]) {
    const ring = new THREE.Mesh(new THREE.TorusGeometry(R, 0.012, 5, 20), cane)
    ring.rotation.x = Math.PI / 2
    ring.position.y = foot + y
    group.add(ring)
  }
  // つる: 支柱のまわりを回りながら上がる
  const reach = stage === 'vine' ? 0.85 : 1.68
  const turns = stage === 'vine' ? 2.2 : 4.6
  const start = rand() * Math.PI * 2
  const at = (t) => {
    const a = start + t * turns * Math.PI * 2
    const r = 0.06 + (R + 0.02 - 0.06) * Math.min(1, t * 5)
    return new THREE.Vector3(Math.cos(a) * r, foot + 0.02 + t * reach, Math.sin(a) * r)
  }
  const pts = []
  for (let i = 0; i <= 60; i += 1) pts.push(at(i / 60))
  const vineMat = toon(dry ? 0x7d6540 : 0x5a9c3e)
  const vine = shadowed(new THREE.Mesh(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(pts), 90, dry ? 0.011 : 0.015, 5, false), vineMat), true, false)
  group.add(vine)
  // 葉: つるに沿って外向きに付く
  const leaves = stage === 'vine' ? 10 : dry ? 9 : stage === 'seed' ? 20 : 26
  const leafMats = dry ? [petalMaterial(0x7a633c), petalMaterial(0x6d5836)]
    : stage === 'seed' ? [petalMaterial(0x9ab352), petalMaterial(0xb8b755), petalMaterial(0x7aad4e)]
      : [petalMaterial(0x58a545), petalMaterial(0x64b24e), petalMaterial(0x4d973f)]
  for (let i = 0; i < leaves; i += 1) {
    const t = (i + 0.6 + rand() * 0.5) / (leaves + 0.6)
    const p = at(t)
    const a = Math.atan2(p.z, p.x) + (rand() - 0.5) * 0.5
    const len = (dry ? 0.75 : 1.0) * (0.85 + rand() * 0.4)
    const leaf = shadowed(new THREE.Mesh(ASAGAO_LEAF_GEO, leafMats[i % leafMats.length]), true, false)
    leaf.scale.set(1.1 * len, 1.1 * len, 1.1 * len)
    leaf.position.set(p.x + Math.cos(a) * 0.1 * len, p.y, p.z + Math.sin(a) * 0.1 * len)
    leaf.rotation.set(0, -a, dry ? -1.1 : -0.5 - rand() * 0.3)
    group.add(leaf)
  }
  if (stage === 'vine') return group
  // 花・つぼみ・実の付く所: 高さをばらして、家のほう（+Z）を中心に付ける
  const tone = ASAGAO_TONES[(Number(entity.attributes?.Tone) || 1) - 1] || ASAGAO_TONES[0]
  const open = entity.attributes?.Open === true
  const spots = stage === 'bud' ? 7 : 9
  const up = new THREE.Vector3(0, -1, 0)
  for (let i = 0; i < spots; i += 1) {
    const y = 0.45 + ((i + 0.5) / spots) * 1.2 + (rand() - 0.5) * 0.08
    const a = Math.PI / 2 + (((i * 0.62) % 1) - 0.5) * 3.6 + (rand() - 0.5) * 0.3
    const dir = new THREE.Vector3(Math.cos(a), 0.28, Math.sin(a)).normalize()
    const base = new THREE.Vector3(Math.cos(a) * (R + 0.04), foot + y, Math.sin(a) * (R + 0.04))
    if (stage === 'bud') {
      const bud = new THREE.Mesh(new THREE.ConeGeometry(0.03, 0.13, 6), toon(0xd9e6c0, { noSnow: true }))
      bud.position.copy(base).addScaledVector(dir, 0.06)
      bud.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir)
      group.add(bud)
    } else if (stage === 'bloom' && open) {
      // 開いた花: 浅いじょうご（外が広い）。のどは白い
      const flower = new THREE.Group()
      const cup = new THREE.Mesh(ASAGAO_FLOWER_GEO, asagaoMaterial(tone))
      cup.castShadow = true
      flower.add(cup)
      flower.position.copy(base).addScaledVector(dir, 0.1)
      flower.quaternion.setFromUnitVectors(up, dir)
      flower.scale.setScalar(0.9 + ((i * 0.37) % 1) * 0.25) // 乱数を使わない（開いても閉じても、花の場所が同じになるように）
      group.add(flower)
    } else if (stage === 'bloom') {
      // しぼんだ花: 細くねじれて、少し垂れる
      const shut = new THREE.Mesh(new THREE.ConeGeometry(0.035, 0.16, 6), toon(tone, { noSnow: true }))
      const droop = new THREE.Vector3(dir.x, -0.35, dir.z).normalize()
      shut.position.copy(base).addScaledVector(droop, 0.07)
      shut.quaternion.setFromUnitVectors(up, droop)
      group.add(shut)
    } else {
      // 丸い実（種のさや）
      const pod = new THREE.Mesh(FLOWER_CENTER_GEO, toon(dry ? 0x6a5237 : 0xb39a5c, { noSnow: true }))
      pod.scale.setScalar(dry ? 0.6 : 0.7)
      pod.position.copy(base).addScaledVector(dir, 0.04)
      group.add(pod)
    }
  }
  return group
}

// かぼちゃ: 土の上をはうつると、大きな丸い葉。花は黄色い星の形。実は、株から畑の短い向き（±Z）に付く。
// 属性 Fruits（実の数）・FruitsMade（つるから離れて、持てる物になった数）。離れた実は、この絵には描かない
function buildPumpkinVine(entity, size, stage) {
  const group = new THREE.Group()
  const h = size[1]
  const foot = -h / 2
  const rand = seededRandom(`pumpkin:${entity.attributes?.PropSeed || entity.name || entity.id}`)
  const dry = stage === 'dry'
  if (stage === 'sprout') {
    const stem = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.03, h, 5), toon(0x86c060))
    group.add(stem)
    const turn = rand() * Math.PI
    for (const side of [0, 1]) {
      const a = turn + side * Math.PI
      const leaf = new THREE.Mesh(FLOWER_LEAF_GEO, toon(0x6fbf52))
      leaf.scale.set(1.5, 0.4, 0.95)
      leaf.position.set(Math.cos(a) * 0.14, h / 2, Math.sin(a) * 0.14)
      leaf.rotation.set(0, -a, 0.2)
      group.add(leaf)
    }
    return group
  }
  const reach = stage === 'vine' ? 0.55 : 1.0
  const vineMat = toon(dry ? 0x7d6540 : 0x5f9a44)
  // つる: 手前（+Z）と奥（-Z）へ 1 本ずつ、横へ短いのを 1 本
  const runners = [
    [[0, 0.03, 0], [0.16, 0.05, 0.3], [0.04, 0.04, 0.62], [-0.14, 0.03, 0.95]],
    [[0, 0.03, 0], [-0.14, 0.05, -0.28], [0.02, 0.04, -0.6], [0.16, 0.03, -0.92]],
    [[0, 0.03, 0], [0.22, 0.05, 0.08], [0.42, 0.03, -0.06]],
  ]
  const along = []
  for (const r of runners) {
    const pts = r.map(([x, y, z]) => new THREE.Vector3(x * reach, foot + y, z * reach))
    const curve = new THREE.CatmullRomCurve3(pts)
    group.add(shadowed(new THREE.Mesh(new THREE.TubeGeometry(curve, 24, dry ? 0.018 : 0.028, 5, false), vineMat), true, false))
    along.push(curve)
  }
  // 葉: つるに沿って、短い柄の先に、広い丸い葉
  const leaves = stage === 'vine' ? 7 : dry ? 7 : 13
  const leafMats = dry ? [petalMaterial(0x77603a), petalMaterial(0x6a5534)]
    : stage === 'ripe' ? [petalMaterial(0x8fae50), petalMaterial(0xb8b455), petalMaterial(0x679c46)]
      : [petalMaterial(0x4a9a44), petalMaterial(0x56a64a), petalMaterial(0x418c3e)]
  for (let i = 0; i < leaves; i += 1) {
    const curve = along[i % along.length]
    const t = 0.12 + (((i * 0.37) % 1) * 0.85)
    const p = curve.getPoint(Math.min(1, t))
    const a = rand() * Math.PI * 2
    const big = (stage === 'vine' ? 0.8 : 1.0) * (0.8 + rand() * 0.45)
    const stalk = dry ? 0.02 : 0.1 + rand() * 0.16
    const lx = p.x + Math.cos(a) * 0.1
    const lz = p.z + Math.sin(a) * 0.1
    if (!dry) {
      const st = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.014, stalk, 4), vineMat)
      st.position.set(lx, p.y + stalk / 2, lz)
      group.add(st)
    }
    const leaf = shadowed(new THREE.Mesh(PUMPKIN_LEAF_GEO, leafMats[i % leafMats.length]), true, false)
    leaf.scale.set(2.7 * big, dry ? 0.5 : 1.8 * big, 2.5 * big)
    leaf.position.set(lx, p.y + stalk, lz)
    leaf.rotation.set((rand() - 0.5) * (dry ? 0.2 : 0.5), rand() * Math.PI, (rand() - 0.5) * (dry ? 0.2 : 0.5))
    group.add(leaf)
  }
  // 花（花の時期と、小さな実の時期に少し）
  const flowers = stage === 'flower' ? 3 : stage === 'fruit' ? 1 : 0
  for (let i = 0; i < flowers; i += 1) {
    const p = along[i % along.length].getPoint(0.45 + i * 0.2)
    const flower = new THREE.Group()
    const petalMat = petalMaterial(0xfbbd1e)
    for (let k = 0; k < 5; k += 1) {
      const a = (k / 5) * Math.PI * 2
      const petal = new THREE.Mesh(FLOWER_PETAL_GEO, petalMat)
      petal.scale.set(1.35, 1, 1.05)
      petal.position.set(Math.cos(a) * 0.1, 0, Math.sin(a) * 0.1)
      petal.rotation.set(0, -a, 0.35)
      flower.add(petal)
    }
    const center = new THREE.Mesh(FLOWER_CENTER_GEO, toon(0xe19a12, { noSnow: true }))
    center.scale.setScalar(0.8)
    flower.add(center)
    flower.position.set(p.x + 0.12, foot + 0.34, p.z + (i % 2 ? -0.1 : 0.12))
    flower.rotation.set((rand() - 0.5) * 0.5, rand() * Math.PI, (rand() - 0.5) * 0.5)
    group.add(flower)
  }
  // 実: まだつるに付いている分だけ
  const total = Math.max(0, Math.min(2, Number(entity.attributes?.Fruits) || 0))
  const made = Math.max(0, Number(entity.attributes?.FruitsMade) || 0)
  if (stage === 'fruit' || stage === 'grown' || stage === 'ripe' || dry) {
    for (let i = made; i < total; i += 1) {
      const small = stage === 'fruit'
      const w = small ? 0.26 : stage === 'grown' ? 0.56 : 0.7
      const hh = small ? 0.2 : stage === 'grown' ? 0.42 : 0.5
      const color = small ? 0x4f8f3a : stage === 'grown' ? 0xb99a34 : 0xe8802c
      const fruit = pumpkinFruit(w, hh, color)
      fruit.position.set(0, foot + hh / 2, FIELD_FRUIT_Z[i] ?? 0)
      group.add(fruit)
    }
  }
  return group
}

function shadowed(mesh, cast = true, receive = true) {
  mesh.castShadow = cast
  mesh.receiveShadow = receive
  return mesh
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

// ---- 模型風の地面と雪（2026-12-23）----
// 地面は、なだらかな一枚の芝と、草の葉。雪は、その上に載る厚みのある一枚の面と、物の上の「雪の帽子」。
// どちらも上から見た一枚の絵 GROUND_MAP（世界の座標 ±GROUND_HALF）を読む: 赤＝足あとの深さ、緑＝草も雪も載せない所（池・家）、
// 青＝草だけ載せない所（花壇・飛び石など）
const GROUND_HALF = 62
const GROUND_PX = 4096
const GROUND_MAP = { canvas: null, ctx: null, tex: null, value: null, key: '', marks: [], holes: [], nests: [] }
const SNOW_UNITS = { value: 0 } // 雪の厚み（庭の長さの単位）。0 は雪なし
const SNOW_SPARK = { value: 0 } // きらめきの強さ（日差しがあるときだけ）
const SNOW_PIECES = new Set() // 雪の帽子（厚みに合わせて高さを変える）
const GRASS_BLADES = new Set()
function groundMap() {
  if (!GROUND_MAP.canvas) {
    GROUND_MAP.canvas = document.createElement('canvas')
    GROUND_MAP.canvas.width = GROUND_MAP.canvas.height = GROUND_PX
    GROUND_MAP.ctx = GROUND_MAP.canvas.getContext('2d')
    GROUND_MAP.ctx.fillStyle = '#000'
    GROUND_MAP.ctx.fillRect(0, 0, GROUND_PX, GROUND_PX)
    const tex = new THREE.CanvasTexture(GROUND_MAP.canvas)
    tex.flipY = false
    tex.colorSpace = THREE.NoColorSpace
    tex.anisotropy = 8
    GROUND_MAP.tex = tex
    GROUND_MAP.value = tex
  }
  return GROUND_MAP
}
const onLawnAt = (x, z) => x > -20 && x < 20 && z > -24 && z < 10
// 積雪（cm）→ 雪の厚み。本物の比率だと積み木が埋まるので、深い雪ほど詰めて描く
function snowUnitsFor(cm) {
  return cm > 0 ? 0.045 + 0.3 * Math.min(1, cm / 60) ** 0.75 : 0
}
const snowWave = makeNoise('snow:wave')
const snowFine = makeNoise('snow:fine')
// その場所の雪の面の高さ（世界の座標）。物の置いてある所は少しくぼみ、池と家の所には無い
function snowSurfaceAt(x, z) {
  const d = SNOW_UNITS.value
  const ground = onLawnAt(x, z) ? 0.05 : -0.05
  if (d <= 0) return ground
  // 芝生は、まわりの地面より 0.1 高い。雪の面は段にせず、芝生の縁から外へ 2.5 かけてなだらかに下ろす
  const out = Math.hypot(Math.max(0, Math.abs(x) - 20), Math.max(0, Math.abs(z + 7) - 17))
  const base = 0.05 - 0.1 * THREE.MathUtils.smoothstep(out, 0, 2.5)
  let k = 0.78 + 0.5 * snowWave(x * 0.16, z * 0.16) + 0.1 * (snowFine(x * 0.9, z * 0.9) - 0.5)
  for (const h of GROUND_MAP.holes) {
    const dx = x - h.x
    const dz = z - h.z
    const lx = dx * h.c - dz * h.s
    const lz = dx * h.s + dz * h.c
    // 縁からの距離（だいたい）。中は 0、外へ 0.7 で元の厚み
    const e = h.round
      ? (Math.hypot(lx / h.rx, lz / h.rz) - 1) * Math.min(h.rx, h.rz)
      : Math.hypot(Math.max(0, Math.abs(lx) - h.rx), Math.max(0, Math.abs(lz) - h.rz)) - (Math.abs(lx) < h.rx && Math.abs(lz) < h.rz ? 0.5 : 0)
    if (e < 0.75) k *= THREE.MathUtils.smoothstep(e, -0.05, 0.75) ** 0.6
  }
  for (const n of GROUND_MAP.nests) {
    if (n.soft) {
      const d = Math.hypot(Math.max(0, Math.abs(x - n.x) - n.hx), Math.max(0, Math.abs(z - n.z) - n.hz)) + (snowFine(x * 0.8 + 5, z * 0.8) - 0.5) * 0.9
      k *= 0.3 + 0.7 * THREE.MathUtils.smoothstep(d, 0, n.soft)
      continue
    }
    const e = Math.hypot(x - n.x, z - n.z) - n.r
    if (e < 0.5) k *= 0.3 + 0.7 * THREE.MathUtils.smoothstep(e, -0.02, 0.5)
  }
  // 雪の面の外の端は、野原の板へなめらかに下ろす
  const edge = Math.max(Math.abs(x), Math.abs(z))
  if (edge > 52) k *= 1 - THREE.MathUtils.smoothstep(edge, 52, 59)
  return base + d * k + 0.004
}
// 動く物の雪の面の上への持ち上げ（鳥や落ちた柚子が、雪に沈んで見えなくならないように）
const SNOW_LIFT_ROLES = new Set(['Animal', 'Yuzu', 'Seeds', 'AsagaoSeeds', 'PumpkinSeeds', 'Snowball', 'Candle', 'Icicle', 'Ring'])
const SNOW_NEST_ROLES = new Set(['PickupObject', 'Ball', 'Crate', 'Bucket', 'IceLantern', 'Pumpkin', 'LeafPile'])
function snowLift(entity, role) {
  if (SNOW_UNITS.value <= 0 || !SNOW_LIFT_ROLES.has(role) || !Array.isArray(entity.size)) return 0
  const [x, y, z] = entity.position
  const ground = onLawnAt(x, z) ? 0.05 : -0.05
  const foot = y - entity.size[1] / 2
  if (foot > ground + 0.12) return 0 // 何かの上に載っている
  return Math.max(0, snowSurfaceAt(x, z) - ground - (role === 'Snowball' ? 0.05 : 0.015))
}
// 雪だるまの頭は、胴と同じだけ持ち上げる（胴だけが雪の面へ上がって、頭が沈まないように）
function snowmanLifts(entities) {
  const lifts = new Map()
  for (const e of entities) {
    const a = e.attributes
    if (a?.SnowmanPart === 'base' && a.SnowmanId != null) lifts.set(a.SnowmanId, snowLift(e, 'Snowball'))
  }
  return lifts
}

// 足あとの形ひとつずつ（[x, z, 幅, 長さ, 向き]）
function trackMarks(entity) {
  const pts = String(entity.attributes?.Points || '').split(';').map((s) => s.split(',').map(Number))
    .filter((p) => p.length === 2 && Number.isFinite(p[0]) && Number.isFinite(p[1]))
  if (pts.length < 2) return []
  const shape = TRACK_SHAPES[String(entity.attributes?.Maker || 'self')] || TRACK_SHAPES.self
  const list = []
  let carry = shape.stride * 0.5
  let k = 0
  for (let i = 0; i + 1 < pts.length; i += 1) {
    const [ax, az] = pts[i]
    const [bx, bz] = pts[i + 1]
    const len = Math.hypot(bx - ax, bz - az)
    if (len < 1e-4) continue
    const ux = (bx - ax) / len
    const uz = (bz - az) / len
    const yaw = Math.atan2(ux, uz)
    let d = carry
    while (d <= len && list.length < 8000) {
      const cx = ax + ux * d
      const cz = az + uz * d
      for (const [fwd, side, w, l, turn] of shape.marks(k)) {
        list.push([cx + ux * fwd + uz * side, cz + uz * fwd - ux * side, w, l, yaw + (turn || 0)])
      }
      k += 1
      d += shape.stride
    }
    carry = d - len
  }
  return list
}
const TRACK_SHAPES = {
  self: { stride: 0.8, marks: (k) => [[0, k % 2 === 0 ? 0.24 : -0.24, 0.26, 0.42]] },
  fox: { stride: 0.55, marks: (k) => [[0, k % 2 === 0 ? 0.03 : -0.03, 0.14, 0.17]] },
  hare: { stride: 1.5, marks: () => [[0.22, 0.13, 0.11, 0.3], [0.22, -0.13, 0.11, 0.3], [-0.12, 0.02, 0.1, 0.12], [-0.34, -0.02, 0.1, 0.12]] },
  squirrel: { stride: 0.85, marks: () => [[0.09, 0.09, 0.07, 0.12], [0.09, -0.09, 0.07, 0.12], [-0.07, 0.045, 0.055, 0.07], [-0.07, -0.045, 0.055, 0.07]] },
  bear: {
    stride: 1.25,
    marks: (k) => {
      const s = k % 2 === 0 ? 0.36 : -0.36
      return [[0, s, 0.5, 0.56],
        [0.4, s - 0.22, 0.11, 0.15, -0.35], [0.45, s - 0.11, 0.11, 0.15, -0.18], [0.47, s, 0.11, 0.15],
        [0.45, s + 0.11, 0.11, 0.15, 0.18], [0.4, s + 0.22, 0.11, 0.15, 0.35]]
    },
  },
  bird: { stride: 0.2, marks: (k) => [[0, k % 2 === 0 ? 0.05 : -0.05, 0.022, 0.11], [0.01, (k % 2 === 0 ? 0.05 : -0.05) + 0.03, 0.02, 0.09, 0.6], [0.01, (k % 2 === 0 ? 0.05 : -0.05) - 0.03, 0.02, 0.09, -0.6]] },
}

// 庭の物の並びから、地面の絵と雪の面を作り直す（替わったときだけ）
function yawOf(entity) {
  const r = entity.rotation
  return Array.isArray(r) && r.length === 3 ? Math.atan2(r[0]?.[2] ?? 0, r[2]?.[2] ?? 1) : 0
}
function updateGround(entities, snowCm) {
  const units = snowUnitsFor(snowCm)
  const parts = [String(units)] // 雪の面の形を決める物
  const marks = [] // 足あと（雪の面の形は変えない）
  const holes = []
  const nests = []
  const tracks = []
  const bare = []
  for (const e of entities) {
    const role = e.render?.role || e.attributes?.RenderRole
    if (!Array.isArray(e.size) || !Array.isArray(e.position)) continue
    const [x, y, z] = e.position
    const yaw = yawOf(e)
    const box = { x, z, c: Math.cos(yaw), s: Math.sin(yaw), rx: e.size[0] / 2, rz: e.size[2] / 2, yaw }
    if (role === 'Pond') holes.push({ ...box, round: true, rx: box.rx + 0.15, rz: box.rz + 0.15 })
    else if (role === 'House') {
      holes.push(box)
      // 玄関の石段（buildHouse の PX・pz1 と同じ場所）。草は生やさず、雪は踏み分けた分だけ低い
      const k = houseScale(e.size)
      const px = x + e.size[0] / 2 - 2.35 * k
      const pz = z - e.size[2] / 2
      bare.push({ ...box, x: px, z: pz - 1.4 * k, rx: 2.15 * k, rz: 1.45 * k })
      nests.push({ x: px, z: pz - 2.2 * k, hx: 1.9 * k, hz: 0.7 * k, soft: 2.1 }) // 階段の前の踏み分け。丸い縁の線が出ないよう、広くなだらかに
    }
    else if (role === 'Shed') holes.push({ ...box, rx: box.rx - 0.2, rz: box.rz - 0.2 })
    else if (role === 'FlowerBed' || role === 'Field' || role === 'PathStone') bare.push({ ...box, round: role === 'PathStone' })
    else if (SNOW_NEST_ROLES.has(role) && y - e.size[1] / 2 < 0.3) nests.push({ x, z, r: Math.max(e.size[0], e.size[2]) * (role === 'Ball' ? 0.32 : 0.52) })
    else if (role === 'Tracks') tracks.push(e)
    else continue
    if (role === 'Tracks') marks.push(`${e.attributes?.Maker ?? ''}:${e.attributes?.Points ?? ''}:${e.attributes?.Fade ?? ''}`)
    else parts.push(`${role}:${x.toFixed(2)},${z.toFixed(2)},${yaw.toFixed(2)}:${e.size[0].toFixed(2)},${e.size[2].toFixed(2)}`)
  }
  const shape = parts.join('|')
  const key = `${shape}#${marks.join('|')}`
  if (key === GROUND_MAP.key) return
  const reshaped = shape !== GROUND_MAP.shape
  GROUND_MAP.key = key
  GROUND_MAP.shape = shape
  SNOW_UNITS.value = units
  GROUND_MAP.holes = holes
  GROUND_MAP.nests = nests
  const { ctx, tex } = groundMap()
  const px = GROUND_PX / (GROUND_HALF * 2)
  ctx.setTransform(1, 0, 0, 1, 0, 0)
  ctx.globalCompositeOperation = 'source-over'
  ctx.fillStyle = '#000'
  ctx.fillRect(0, 0, GROUND_PX, GROUND_PX)
  ctx.globalCompositeOperation = 'lighter'
  const place = (b) => {
    ctx.setTransform(px, 0, 0, px, (b.x + GROUND_HALF) * px, (b.z + GROUND_HALF) * px)
    ctx.rotate(-b.yaw)
  }
  const fill = (b, grow, color) => {
    place(b)
    ctx.fillStyle = color
    ctx.beginPath()
    if (b.round) ctx.ellipse(0, 0, b.rx + grow, b.rz + grow, 0, 0, Math.PI * 2)
    else ctx.rect(-b.rx - grow, -b.rz - grow, (b.rx + grow) * 2, (b.rz + grow) * 2)
    ctx.fill()
  }
  for (const h of holes) { fill(h, h.round ? 0.1 : 0, '#0f0'); fill(h, 0.3, '#00f') }
  for (const b of bare) fill(b, 0.05, '#00f')
  for (const e of tracks) {
    const a = 1 - 0.6 * Math.min(1, Math.max(0, Number(e.attributes?.Fade) || 0))
    for (const [x, z, w, l, yaw] of trackMarks(e)) {
      ctx.setTransform(px, 0, 0, px, (x + GROUND_HALF) * px, (z + GROUND_HALF) * px)
      ctx.rotate(-yaw)
      ctx.scale(w * 0.62, l * 0.62)
      const g = ctx.createRadialGradient(0, 0, 0.45, 0, 0, 1)
      g.addColorStop(0, `rgba(255,0,0,${a})`)
      g.addColorStop(1, 'rgba(255,0,0,0)')
      ctx.fillStyle = g
      ctx.beginPath()
      ctx.arc(0, 0, 1, 0, Math.PI * 2)
      ctx.fill()
    }
  }
  tex.needsUpdate = true
  if (reshaped) for (const fn of SNOW_PIECES) fn(units)
}

// 雪の素材。面の細かい凹凸ときらめき、足あとのくぼみ
const GROUND_GLSL = `
uniform sampler2D uGround;
vec4 groundTex(vec2 p) { return texture2D(uGround, p / ${(GROUND_HALF * 2).toFixed(1)} + 0.5); }`
function snowSurfaceMaterial() {
  const mat = new THREE.MeshStandardMaterial({ color: 0xf5f8ff, roughness: 0.82, metalness: 0 })
  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uGround = groundMap()
    shader.uniforms.uSnow = SNOW_COVER
    shader.uniforms.uSpark = SNOW_SPARK
    shader.vertexShader = shader.vertexShader.replace('#include <common>', '#include <common>\nvarying vec3 vWorldP;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvWorldP = (modelMatrix * vec4(position, 1.0)).xyz;')
    shader.fragmentShader = shader.fragmentShader.replace('#include <common>', `#include <common>
varying vec3 vWorldP;
uniform float uSnow;
uniform float uSpark;
${GROUND_GLSL}
${NOISE_GLSL}`)
      .replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
vec4 gm = groundTex(vWorldP.xz);
if (gm.g > 0.5) discard;
float patchN = snowNoise(vWorldP.xz * 0.6) * 0.7 + snowNoise(vWorldP.xz * 2.3) * 0.3;
if (patchN > uSnow * 1.15 - 0.05 && uSnow < 0.98) discard;
float distV = length(vViewPosition);
// 足あとのくぼみ: 高さの傾きで、縁に明るい側と暗い側ができる
float e = 0.035 + distV * 0.0012;
float hx = groundTex(vWorldP.xz + vec2(e, 0.0)).r - groundTex(vWorldP.xz - vec2(e, 0.0)).r;
float hz = groundTex(vWorldP.xz + vec2(0.0, e)).r - groundTex(vWorldP.xz - vec2(0.0, e)).r;
// 粉雪の細かい凹凸（遠くでは消す）
float nearK = 1.0 - smoothstep(8.0, 34.0, distV);
// 向きを変えながら重ねて、格子の目を消す
vec2 grain = vec2(0.0);
vec2 qp = vWorldP.xz;
float amp = 0.17;
float fr = 1.3;
mat2 turn = mat2(0.80, 0.60, -0.60, 0.80);
for (int k = 0; k < 4; k++) {
  qp = turn * qp;
  vec2 qf = qp * fr + float(k) * 17.3;
  float c0 = snowNoise(qf);
  vec2 dg = vec2(snowNoise(qf + vec2(0.5, 0.0)) - c0, snowNoise(qf + vec2(0.0, 0.5)) - c0) * amp;
  float keep = k < 2 ? 1.0 : nearK;
  for (int b = 0; b <= k; b++) dg = dg * turn;
  grain += dg * keep;
  fr *= 2.7;
  amp *= 0.62;
}
vec3 wn = inverseTransformDirection(normal, viewMatrix);
wn = normalize(wn + vec3(hx, 0.0, hz) * 0.55 - vec3(grain.x, 0.0, grain.y));
normal = normalize((viewMatrix * vec4(wn, 0.0)).xyz);
// くぼみの底は、青い影
diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.40, 0.52, 0.76), clamp(gm.r, 0.0, 1.0) * 0.62);`)
      .replace('#include <lights_fragment_end>', `#include <lights_fragment_end>
// 日なたの粒のきらめき
vec2 cell = floor(vWorldP.xz * 42.0);
float sp = snowHash(cell);
float tw = snowHash(cell + floor(normalize(vViewPosition).xy * 9.0));
reflectedLight.directSpecular += vec3(1.0) * smoothstep(0.25, 0.5, reflectedLight.directDiffuse.g) * step(0.9965, sp) * step(0.55, tw) * nearK * uSpark;`)
  }
  return mat
}
const NOISE_GLSL = `
float snowHash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float snowNoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(snowHash(i), snowHash(i + vec2(1.0, 0.0)), f.x), mix(snowHash(i + vec2(0.0, 1.0)), snowHash(i + vec2(1.0, 1.0)), f.x), f.y);
}`
// 雪の面: 庭の中は細かく、外は粗い格子
function buildSnowSurface(scene) {
  const line = (a, b, step) => { const o = []; for (let v = a; v < b - 1e-6; v += step) o.push(v); return o }
  const xs = [...line(-60, -26, 0.8), ...line(-26, 26, 0.16), ...line(26, 60.01, 0.8)]
  const zs = [...line(-60, -30, 0.8), ...line(-30, 14, 0.16), ...line(14, 60.01, 0.8)]
  const pos = new Float32Array(xs.length * zs.length * 3)
  const index = []
  let i = 0
  for (const z of zs) for (const x of xs) { pos[i] = x; pos[i + 1] = 0; pos[i + 2] = z; i += 3 }
  const w = xs.length
  for (let r = 0; r + 1 < zs.length; r += 1) {
    for (let c = 0; c + 1 < w; c += 1) {
      const p = r * w + c
      index.push(p, p + w, p + 1, p + 1, p + w, p + w + 1)
    }
  }
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3))
  geo.setIndex(index)
  const mesh = new THREE.Mesh(geo, snowSurfaceMaterial())
  mesh.receiveShadow = true
  mesh.frustumCulled = false
  mesh.raycast = () => {}
  mesh.visible = false
  scene.add(mesh)
  SNOW_PIECES.add((units) => {
    mesh.visible = units > 0
    if (units <= 0) return
    for (let n = 0; n < pos.length; n += 3) pos[n + 1] = snowSurfaceAt(pos[n], pos[n + 2])
    geo.attributes.position.needsUpdate = true
    geo.computeVertexNormals()
  })
  return mesh
}

// 雪の帽子（平らな上の面に載る、ふちの丸い雪）。w × d の面の真ん中に、底を y = 0 にして返す
const SNOW_CAP_MAT = new THREE.MeshStandardMaterial({ color: 0xf5f8ff, roughness: 0.82, metalness: 0 })
function registerCap(mesh, k = 1, max = 0.34) {
  const show = (units) => {
    mesh.visible = units > 0.09 // うっすらの雪は、塗りの白だけで見せる
    mesh.scale.y = Math.max(0.001, Math.min(max, units * k))
  }
  show(SNOW_UNITS.value)
  mesh.userData.snowCap = show
  mesh.userData.yuzuBlossom = true // 葉や花を付ける相手にしない
  SNOW_PIECES.add(show)
  return mesh
}
function snowCap(w, d, seed, { k = 1, max = 0.34, over = 0.04, round = false } = {}) {
  const long = Math.max(w, d)
  const nx = Math.min(120, Math.max(8, Math.round(w / Math.min(0.3, w / 8))))
  const nz = Math.min(120, Math.max(8, Math.round(d / Math.min(0.3, d / 8))))
  const geo = new THREE.PlaneGeometry(2, 2, nx, nz)
  geo.rotateX(-Math.PI / 2)
  const p = geo.attributes.position
  const noise = makeNoise(`${seed}:cap`)
  // 端ほど点を寄せて、丸い縁をきれいに出す
  const ease = (t) => Math.sign(t) * (1 - (1 - Math.abs(t)) ** 1.7)
  for (let i = 0; i < p.count; i += 1) {
    let u = ease(p.getX(i))
    let v = ease(p.getZ(i))
    if (round) { const uu = u * Math.sqrt(1 - v * v / 2); const vv = v * Math.sqrt(1 - u * u / 2); u = uu; v = vv }
    const x = u * (w / 2 + over)
    const z = v * (d / 2 + over)
    const ex = round ? 1 - Math.hypot(u, v) : 1 - Math.abs(u)
    const ez = round ? 1 : 1 - Math.abs(v)
    const edge = Math.min(1, Math.max(0, ex) * (w / 2) / Math.min(0.22, w / 2)) * 1
    const edgeZ = round ? 1 : Math.min(1, Math.max(0, ez) * (d / 2) / Math.min(0.22, d / 2))
    const dome = Math.sqrt(Math.max(0, 1 - (1 - edge) ** 2)) * Math.sqrt(Math.max(0, 1 - (1 - edgeZ) ** 2))
    p.setXYZ(i, x, dome * (0.72 + 0.56 * noise(x * 1.1 + 7, z * 1.1 + 3)) - (dome === 0 ? 0.12 : 0), z)
  }
  geo.computeVertexNormals()
  const mesh = new THREE.Mesh(geo, SNOW_CAP_MAT)
  mesh.castShadow = long > 0.5
  mesh.receiveShadow = true
  return registerCap(mesh, k, max)
}
// 置いてある積み木の上に載る雪（2026-12-23 カノン「何でブロックの上に雪がないんだろ」）。
// どの面が上でも、上の面に帽子を載せる。傾いている・手に持っている・上に物がある・屋根の下の積み木には載せない。
// 動かした積み木は雪なしから始まり、置いて BLOCK_SNOW_WAIT 秒たつと、BLOCK_SNOW_GROW 秒かけて元の厚みまで載る。
// 画面を開いたときから置いてあった積み木は、はじめから載せておく
const BLOCK_SNOW_WAIT = 120
const BLOCK_SNOW_GROW = 1200
const BLOCK_FACES = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]].map((v) => new THREE.Vector3(...v))
const BLOCK_UP = new THREE.Vector3(0, 1, 0)
const blockTmp = new THREE.Vector3()
function addBlockSnow(mesh, size, seed) {
  const flat = Math.min(...size) * (1 - BLOCK_CHAMFER * 0.8) // 丸めた縁の内側
  const cap = snowCap(flat, flat, seed, { k: 0.75, max: Math.min(...size) * 0.3, over: 0.01 })
  const showAll = cap.userData.snowCap
  const state = { cap, size, share: 1, face: -1, at: null, quat: new THREE.Quaternion(), since: null }
  SNOW_PIECES.delete(showAll)
  cap.userData.snowCap = (units) => { showAll(units * state.share); if (state.face < 0) cap.visible = false }
  SNOW_PIECES.add(cap.userData.snowCap)
  cap.userData.snowCap(SNOW_UNITS.value)
  mesh.add(cap)
  mesh.userData.blockSnow = state
}
function blockCovered(entity, bottom, top, entities, players) {
  const [x, y, z] = entity.position
  const r = Math.min(entity.size[0], entity.size[2]) / 2
  let held = false
  for (const p of players) {
    if (Array.isArray(p?.position) && Math.hypot(p.position[0] - x, p.position[2] - z) < 4 && Math.abs(p.position[1] - y) < 5) held = true
  }
  if (bottom <= (onLawnAt(x, z) ? 0.05 : -0.05) + 0.12) held = false // 地面に置いてある
  for (const e of entities) {
    if (e === entity || !Array.isArray(e.size) || !Array.isArray(e.position)) continue
    const role = e.render?.role || e.attributes?.RenderRole
    if (role === 'Animal' || role === 'Tracks') continue
    const dx = Math.abs(e.position[0] - x)
    const dz = Math.abs(e.position[2] - z)
    const eTop = e.position[1] + e.size[1] / 2
    if (role === 'House') { // 家の中と、玄関の屋根の下（updateGround の石段と同じ場所）
      const k = houseScale(e.size)
      const px = e.position[0] + e.size[0] / 2 - 2.35 * k
      const pz = e.position[2] - e.size[2] / 2
      if (y < eTop && ((dx < e.size[0] / 2 && dz < e.size[2] / 2) || (Math.abs(px - x) < 2.15 * k && z < pz && z > pz - 2.9 * k))) return true
      continue
    }
    const ox = Math.min(r * 2, e.size[0] / 2 + r - dx)
    const oz = Math.min(r * 2, e.size[2] / 2 + r - dz)
    if (ox <= 0.02 || oz <= 0.02) continue
    if (Math.abs(eTop - bottom) < 0.15) held = false // 何かの上に載っている
    if (Math.abs(e.position[1] - e.size[1] / 2 - top) > 0.2) continue
    // 上に物がある。別の積み木や木箱が端にだけ掛かっているときは、空いた所の雪を残す（重なった分は箱の中に隠れる）
    if ((role !== 'PickupObject' && role !== 'Crate') || ox * oz > r * r * 2) return true
  }
  return held
}
function updateBlockSnow(obj, entity, entities, players, opening) {
  const s = obj.userData.blockSnow
  if (!s) return
  const now = performance.now() / 1000
  let face = -1
  for (let i = 0; i < BLOCK_FACES.length; i += 1) {
    if (blockTmp.copy(BLOCK_FACES[i]).applyQuaternion(obj.quaternion).y > 0.985) face = i
  }
  const moved = !s.at || s.at.distanceTo(obj.position) > 0.04 || Math.abs(s.quat.dot(obj.quaternion)) < 0.9995
  const bare = face < 0 || blockCovered(entity, entity.position[1] - s.size[1] / 2, entity.position[1] + s.size[1] / 2, entities, players)
  if (moved) { s.at = (s.at || new THREE.Vector3()).copy(obj.position); s.quat.copy(obj.quaternion) }
  if (bare || moved || s.since == null) s.since = opening && !bare ? -Infinity : now
  const share = bare ? 0 : Math.min(1, Math.max(0, (now - s.since - BLOCK_SNOW_WAIT) / BLOCK_SNOW_GROW))
  if (face !== s.face && face >= 0) {
    s.cap.quaternion.setFromUnitVectors(BLOCK_UP, BLOCK_FACES[face])
    s.cap.position.copy(BLOCK_FACES[face]).multiplyScalar(s.size[Math.floor(face / 2)] / 2 - 0.02)
  }
  if (face === s.face && share === s.share) return
  s.face = face
  s.share = share
  obj.material.userData.snowShare.value = share
  s.cap.userData.snowCap(SNOW_UNITS.value)
}
// 丸い物（岩・茂み・石）に載る雪: 元の形の上向きの面だけを写して、上へふくらませる。まだらに残す
function snowShell(source, seed, { height = 0.3, from = 0.25, to = 0.75, patch = 0.35, scale = 1.1, matrix = null } = {}) {
  let geo = source.index ? source.toNonIndexed() : source.clone()
  if (matrix) geo.applyMatrix4(matrix)
  for (const name of Object.keys(geo.attributes)) if (name !== 'position') geo.deleteAttribute(name)
  // 同じ場所の点の向きをならす（面ごとに割れないように）
  const p = geo.attributes.position
  const sums = new Map()
  const keys = []
  const A = new THREE.Vector3(); const B = new THREE.Vector3(); const C = new THREE.Vector3(); const N = new THREE.Vector3()
  for (let i = 0; i < p.count; i += 3) {
    A.fromBufferAttribute(p, i); B.fromBufferAttribute(p, i + 1); C.fromBufferAttribute(p, i + 2)
    N.crossVectors(B.clone().sub(A), C.clone().sub(A))
    for (const v of [A, B, C]) {
      const key = `${v.x.toFixed(2)},${v.y.toFixed(2)},${v.z.toFixed(2)}`
      keys.push(key)
      const s = sums.get(key)
      if (s) s.add(N); else sums.set(key, N.clone())
    }
  }
  for (const s of sums.values()) s.normalize()
  const noise = makeNoise(`${seed}:shell`)
  const lift = (x, z, ny) => {
    const up = THREE.MathUtils.smoothstep(ny, from, to)
    const n = noise(x * scale + 5, z * scale + 9)
    return up * THREE.MathUtils.smoothstep(n, patch - 0.12, patch + 0.12)
  }
  const out = []
  const nrm = []
  for (let i = 0; i < p.count; i += 3) {
    const ls = [0, 1, 2].map((k) => lift(p.getX(i + k), p.getZ(i + k), sums.get(keys[i + k]).y))
    if (ls[0] + ls[1] + ls[2] < 0.02) continue
    for (let k = 0; k < 3; k += 1) {
      const n = sums.get(keys[i + k])
      const l = ls[k]
      out.push(p.getX(i + k) + n.x * (l * 0.08 - 0.02), p.getY(i + k) + l * height - 0.03, p.getZ(i + k) + n.z * (l * 0.08 - 0.02))
      nrm.push(n.x, n.y + 0.25, n.z)
    }
  }
  geo.dispose()
  if (!out.length) return null
  geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(out, 3))
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(nrm, 3))
  geo.normalizeNormals()
  const mesh = new THREE.Mesh(geo, SNOW_CAP_MAT)
  mesh.castShadow = true
  mesh.receiveShadow = true
  const show = (units) => { mesh.visible = units > 0.09 }
  show(SNOW_UNITS.value)
  mesh.userData.snowCap = show
  mesh.userData.yuzuBlossom = true
  SNOW_PIECES.add(show)
  return mesh
}

// 芝と野原の地面: なだらかな一枚の面。草の色（芝と野原の一年）で塗る
function buildGrassGround({ x0, x1, z0, z1, topY, color, seed, step = 1 }) {
  const group = new THREE.Group()
  const nx = Math.round((x1 - x0) / step)
  const nz = Math.round((z1 - z0) / step)
  const geo = new THREE.PlaneGeometry(x1 - x0, z1 - z0, nx, nz)
  geo.rotateX(-Math.PI / 2)
  geo.translate((x0 + x1) / 2, topY, (z0 + z1) / 2)
  const p = geo.attributes.position
  const tint = makeNoise(`${seed}:tint`)
  const col = new Float32Array(p.count * 3).fill(1)
  geo.setAttribute('color', new THREE.BufferAttribute(col, 3))
  const mat = grassMaterial(color, { vertexColors: true })
  const ground = new THREE.Mesh(geo, mat)
  ground.receiveShadow = true
  for (let i = 0; i < p.count; i += 1) {
    const k = 0.62 + 0.3 * tint(p.getX(i) * 0.22, p.getZ(i) * 0.22)
    col[i * 3] = col[i * 3 + 1] = col[i * 3 + 2] = k
  }
  group.add(ground)
  const base = new THREE.Color(color)
  return growGrass(group, (tone) => { grassColor(mat.color, base, tone) })
}
// 草の葉: 細い三角を数枚束ねた株を、まとめて描く
const TUFT_GEO = (() => {
  const pos = []
  const nor = []
  const tip = []
  const rand = seededRandom('tuft')
  for (let i = 0; i < 6; i += 1) {
    const a = (i / 6) * Math.PI * 2 + rand()
    const c = Math.cos(a)
    const s = Math.sin(a)
    const ox = c * 0.07 * rand()
    const oz = s * 0.07 * rand()
    const h = 0.65 + rand() * 0.45
    const lean = 0.12 + rand() * 0.3
    const w = 0.035
    const mid = [ox + c * lean * 0.3, h * 0.55, oz + s * lean * 0.3]
    const end = [ox + c * lean, h, oz + s * lean]
    const L0 = [ox - s * w, 0, oz + c * w]; const R0 = [ox + s * w, 0, oz - c * w]
    const L1 = [mid[0] - s * w * 0.75, mid[1], mid[2] + c * w * 0.75]; const R1 = [mid[0] + s * w * 0.75, mid[1], mid[2] - c * w * 0.75]
    for (const [v, t] of [[L0, 0], [R0, 0], [R1, 0.55], [L0, 0], [R1, 0.55], [L1, 0.55], [L1, 0.55], [R1, 0.55], [end, 1]]) {
      pos.push(...v); nor.push(c * 0.25, 1, s * 0.25); tip.push(t)
    }
  }
  const g = new THREE.BufferGeometry()
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  g.setAttribute('normal', new THREE.Float32BufferAttribute(nor, 3))
  g.setAttribute('tip', new THREE.Float32BufferAttribute(tip, 1))
  g.normalizeNormals()
  return g
})()
function buildGrassBlades({ seed, count, spot, height, color, wide = 1 }) {
  const mat = new THREE.MeshStandardMaterial({ color, roughness: 0.9, side: THREE.DoubleSide })
  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uGround = groundMap()
    shader.uniforms.uFrost = FROST_COVER
    shader.vertexShader = shader.vertexShader.replace('#include <common>', `#include <common>
attribute float tip;
varying float vTip;
${GROUND_GLSL}`)
      .replace('#include <begin_vertex>', `#include <begin_vertex>
vTip = tip;
vec4 rootP = modelMatrix * instanceMatrix * vec4(0.0, 0.0, 0.0, 1.0);
vec4 gmv = groundTex(rootP.xz);
transformed *= 1.0 - step(0.3, max(gmv.g, gmv.b));`)
    shader.fragmentShader = shader.fragmentShader.replace('#include <common>', '#include <common>\nvarying float vTip;\nuniform float uFrost;')
      .replace('#include <color_fragment>', `#include <color_fragment>
diffuseColor.rgb *= mix(0.55, 1.18, vTip);
diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.9, 0.95, 1.0), uFrost * vTip * 0.6);`)
      .replace('#include <normal_fragment_begin>', '#include <normal_fragment_begin>\nnormal = normalize(vNormal);')
  }
  const mesh = new THREE.InstancedMesh(TUFT_GEO, mat, count)
  const rand = seededRandom(`${seed}:blades`)
  const clump = makeNoise(`${seed}:clump`)
  const m = new THREE.Matrix4()
  const q = new THREE.Quaternion()
  const s = new THREE.Vector3()
  const v = new THREE.Vector3()
  const c = new THREE.Color()
  for (let i = 0; i < count; i += 1) {
    const [x, z] = spot(rand)
    const n = clump(x * 0.35, z * 0.35)
    const h = height * (0.6 + 0.8 * n) * (0.75 + rand() * 0.5)
    m.compose(v.set(x, onLawnAt(x, z) ? 0.03 : -0.07, z), q.setFromAxisAngle(BRANCH_UP_EARLY, rand() * 6.283), s.set((0.9 + rand() * 0.5) * wide, h, (0.9 + rand() * 0.5) * wide))
    mesh.setMatrixAt(i, m)
    mesh.setColorAt(i, c.setScalar(0.72 + n * 0.4 + (rand() - 0.5) * 0.16))
  }
  mesh.receiveShadow = true
  mesh.frustumCulled = false
  mesh.raycast = () => {}
  const show = (units) => { mesh.visible = units < 0.125 } // 積雪 10cm ほどで、草は雪の下に隠れる
  show(SNOW_UNITS.value)
  mesh.userData.snowCap = show // 外すときに登録を消す印
  SNOW_PIECES.add(show)
  const base = new THREE.Color(color)
  return growGrass(mesh, (tone) => { grassColor(mat.color, base, tone) })
}
const BRANCH_UP_EARLY = new THREE.Vector3(0, 1, 0)
// 外した物の中の、雪の帽子の登録を消す
// 物を作り、その物だけのために作られた形を控える（使い回す形は sharedGeo で印を付けてあり、控えない）
function sharedGeo(geo) {
  geo.userData.shared = true
  return geo
}
function createOwnedVisual(entity) {
  const from = new THREE.BufferGeometry().id
  const obj = createEntityVisual(entity)
  const own = new Set()
  obj.traverse((child) => { if (child.geometry && child.geometry.id > from && !child.geometry.userData.shared) own.add(child.geometry) })
  obj.userData.bornGeos = own
  return obj
}
// 外した物に、あとから届いた形を付けないための印も付ける
function forgetSnowPieces(obj) {
  releaseParts(obj)
  obj.userData.gone = true
}
function releaseParts(obj) {
  for (const geo of obj.userData.bornGeos || []) geo.dispose()
  obj.userData.bornGeos = null
  obj.traverse((child) => {
    if (child.isInstancedMesh) child.dispose() // 並べる場所と色の領域（形と塗りは使い回しなので残る）
    if (child.material?.userData?.own) child.material.dispose()
  })
  obj.traverse((child) => {
    if (!child.userData.snowCap) return
    SNOW_PIECES.delete(child.userData.snowCap)
    if (!child.isInstancedMesh) child.geometry.dispose() // 並べて描く物の形は使い回し
  })
}

function buildLawnTiles(size, seed) {
  const [w, h, d] = size
  const group = new THREE.Group()
  group.add(buildGrassGround({ x0: -w / 2, x1: w / 2, z0: -d / 2, z1: d / 2, topY: h / 2, color: 0x7cc246, seed, step: 0.5 }))
  // 葉は世界の座標で置く（芝生は動かない）。芝生の真ん中は z = -7
  const blades = buildGrassBlades({ seed, count: SOFT_GPU ? 9000 : 62000, height: 0.3, color: 0x86cc4a, spot: (r) => [-19.9 + r() * 39.8, -23.9 + r() * 33.8] })
  blades.position.set(0, 0, 7)
  group.add(blades)
  return group
}

function buildMeadow(size, seed) {
  const group = new THREE.Group()
  const baseColor = new THREE.Color(0x6cbf45)
  const base = new THREE.Mesh(new THREE.BoxGeometry(size[0], size[1], size[2]), grassMaterial(0x6cbf45))
  base.position.y = -0.06
  base.receiveShadow = true
  growGrass(base, (tone) => { grassColor(base.material.color, baseColor, tone) })
  group.add(base)
  const ground = buildGrassGround({ x0: -60, x1: 60, z0: -60, z1: 60, topY: size[1] / 2 - 0.004, color: 0x74b840, seed, step: 1 })
  group.add(ground)
  const spot = (r) => {
    for (;;) {
      const x = (r() * 2 - 1) * 48
      const z = (r() * 2 - 1) * 48 - 4
      if (!onLawnAt(x, z)) return [x, z]
    }
  }
  const blades = buildGrassBlades({ seed, count: SOFT_GPU ? 9000 : 70000, height: 0.62, color: 0x7cc246, spot })
  blades.position.y = size[1] / 2 + 0.05 // 野原の板の真ん中は地面の下にある。葉は世界の高さで置く
  blades.userData.meadow = true
  group.add(blades)
  const outer = (r) => {
    for (;;) {
      const x = (r() * 2 - 1) * 117
      const z = (r() * 2 - 1) * 117
      const far = Math.max(Math.abs(x), Math.abs(z + 4))
      if (far > 45 && r() < 1.15 - far / 160) return [x, z]
    }
  }
  const edge = buildGrassBlades({ seed: `${seed}:edge`, count: SOFT_GPU ? 3000 : 42000, height: 0.75, color: 0x7cc246, spot: outer, wide: 3.2 })
  edge.position.y = blades.position.y
  edge.receiveShadow = false
  group.add(edge)
  return group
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

// ---- 空と地面に起きること（main.lua「空と地面に起きること」の節）----
// 本体が GardenSky の属性に載せた値で描く: GroundFrost（霜）・GroundPuddles（水たまりの大きさ 0〜1）・GroundIce（水たまりの氷）・
// Rainbow（虹）・MorningMist（朝もや）・DiamondDust（ダイヤモンドダスト）・RimeIce（霧氷）。属性が届かない庭（古い本体）では、どれも描かない。
// 霧氷は、葉の落ちた庭の木の枝（木の属性 Rime。addBareBranches）と、遠くの林の枝（buildDistantLand）を白くする。
// 霜の白さは、雪と同じ塗り（addSnowCover）の中で、上を向いた面に薄く重ねる（FROST_COVER）
const RIME_BRANCH = 0xe6eef6 // 霧氷の付いた枝の色
const GROUND_NOW = { frost: false, puddles: 0, ice: false, rainbow: false, mist: false, dust: false, rime: false }
function groundNow() {
  const o = globalThis.__gardenGround // 撮影の確かめ用（{ frost, puddles, ice, rainbow, mist, dust, rime }）
  return o && typeof o === 'object' ? { ...GROUND_NOW, ...o } : GROUND_NOW
}
// 水たまりの場所（x・z・半径）。芝生の上と、柵の外の野原。もとの据え付けの物（花壇・池・ベンチ・飛び石）を外してある。
// 柚月が物を置いた所に重なっても、物はそのまま（水たまりは地面の絵で、物の下に見える）
const PUDDLE_SPOTS = [
  [-3.2, -8.4, 1.7], [3.8, -1.2, 1.1], [13.2, -9.8, 1.5], [-13.5, -20.5, 1.3], [1.0, -21.0, 1.6], [-15.5, 3.0, 1.1], [14.6, -21.2, 1.2],
  [-27, -13, 2.4], [25, -27, 2.2], [5, -33, 2.6], [-22, -34, 2.0], [30, 2, 2.3],
]
const PUDDLE_WATER = 0x8ccbef
const PUDDLE_ICE = 0xdfedf6
const RAINBOW_INNER = 39.6 // 太陽の反対側の点から測った角度（度）。本物は 40〜42 度。絵で読めるよう、少し太くしてある
const RAINBOW_OUTER = 42.6
const RAINBOW_ORDER = -0.3 // 遠くの山並み（MOUNTAIN_ORDER）の次に描く（山の前に架かる）
function buildGroundWeather(scene, sky) {
  const noPick = (o) => { o.raycast = () => {}; o.userData.gardenNoAO = true; o.userData.gardenNoBlockView = true; return o }

  // 水たまり: ふちのゆがんだ平たい形。芝生（上面 0.05）と野原（上面 -0.05）の、すぐ上に置く
  const puddleMat = softMaterial({ color: PUDDLE_WATER, gradientMap: TOON_GRADIENT, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 })
  const puddles = PUDDLE_SPOTS.map(([x, z, r], n) => {
    const rand = seededRandom(`puddle:${n}`)
    const shape = new THREE.Shape()
    const pts = 22
    const lobes = [rand() * 6.28, rand() * 6.28]
    for (let i = 0; i <= pts; i += 1) {
      const a = (i / pts) * Math.PI * 2
      const k = 0.78 + 0.16 * Math.sin(a * 2 + lobes[0]) + 0.1 * Math.sin(a * 3 + lobes[1])
      const px = Math.cos(a) * r * k * 1.15
      const py = Math.sin(a) * r * k * 0.85
      if (i === 0) shape.moveTo(px, py)
      else shape.lineTo(px, py)
    }
    const geo = new THREE.ShapeGeometry(shape)
    geo.rotateX(-Math.PI / 2) // 上を向かせる
    const mesh = noPick(new THREE.Mesh(geo, puddleMat))
    const onLawn = x > -20 && x < 20 && z > -24 && z < 10
    mesh.position.set(x, (onLawn ? 0.05 : -0.05) + 0.04, z)
    mesh.rotation.y = rand() * Math.PI
    mesh.receiveShadow = true
    mesh.visible = false
    scene.add(mesh)
    return mesh
  })

  // 虹: 太陽の反対側の点を中心にした輪の帯。空の球の子（カメラに付いて回る）。色と、ふちの透け方は絵で持つ
  const band = document.createElement('canvas')
  band.width = 4
  band.height = 64
  const bctx = band.getContext('2d')
  const bgrad = bctx.createLinearGradient(0, 0, 0, 64)
  // 内側（紫）から外側（赤）へ
  for (const [at, rgba] of [[0, 'rgba(150,110,255,0)'], [0.12, 'rgba(150,110,255,0.85)'], [0.28, 'rgba(80,150,255,1)'], [0.44, 'rgba(90,220,130,1)'],
    [0.6, 'rgba(255,235,90,1)'], [0.75, 'rgba(255,160,70,1)'], [0.9, 'rgba(255,90,90,0.9)'], [1, 'rgba(255,90,90,0)']]) bgrad.addColorStop(at, rgba)
  bctx.fillStyle = bgrad
  bctx.fillRect(0, 0, 4, 64)
  const bandTex = new THREE.CanvasTexture(band)
  bandTex.colorSpace = THREE.SRGBColorSpace
  const segs = 128
  const R = 500
  const rpos = []
  const ruv = []
  const ridx = []
  for (let i = 0; i <= segs; i += 1) {
    const phi = (i / segs) * Math.PI * 2
    for (const [th, v] of [[RAINBOW_INNER, 1], [RAINBOW_OUTER, 0]]) { // 絵の上の端（v = 1）が内側
      const t = th * DEG
      rpos.push(Math.sin(t) * Math.cos(phi) * R, Math.sin(t) * Math.sin(phi) * R, Math.cos(t) * R)
      ruv.push(i / segs, v)
    }
    if (i < segs) ridx.push(i * 2, i * 2 + 1, i * 2 + 2, i * 2 + 1, i * 2 + 3, i * 2 + 2)
  }
  const rgeo = new THREE.BufferGeometry()
  rgeo.setAttribute('position', new THREE.Float32BufferAttribute(rpos, 3))
  rgeo.setAttribute('uv', new THREE.Float32BufferAttribute(ruv, 2))
  rgeo.setIndex(ridx)
  const rainbowMat = new THREE.MeshBasicMaterial({ map: bandTex, transparent: true, opacity: 0.6, depthWrite: false, fog: false, side: THREE.DoubleSide })
  const rainbow = noPick(new THREE.Mesh(rgeo, rainbowMat))
  rainbow.renderOrder = RAINBOW_ORDER
  rainbow.frustumCulled = false
  rainbow.visible = false
  sky.add(rainbow)
  const forward = new THREE.Vector3(0, 0, 1)
  const away = new THREE.Vector3()

  // 朝もや: 野原の上に、低く平たい白い層を 4 枚重ねる。庭の中（柵の内側）は透かし、遠くの丘の手前で消える
  const veil = document.createElement('canvas')
  veil.width = veil.height = 512
  const vctx = veil.getContext('2d')
  const vgrad = vctx.createRadialGradient(256, 256, 0, 256, 256, 256)
  for (const [at, a] of [[0, 0], [0.035, 0], [0.1, 1], [0.3, 1], [0.75, 0], [1, 0]]) vgrad.addColorStop(at, `rgba(255,255,255,${a})`)
  vctx.fillStyle = vgrad
  vctx.fillRect(0, 0, 512, 512)
  // むらを付ける（一面の白い板に見えないよう、ところどころを薄くする）
  const vrand = seededRandom('mist')
  vctx.globalCompositeOperation = 'destination-out'
  for (let i = 0; i < 70; i += 1) {
    const a = vrand() * Math.PI * 2
    const d = 20 + vrand() * 220
    const hx = 256 + Math.cos(a) * d
    const hy = 256 + Math.sin(a) * d
    const hr = 10 + vrand() * 34
    const hole = vctx.createRadialGradient(hx, hy, 0, hx, hy, hr)
    hole.addColorStop(0, `rgba(0,0,0,${0.25 + vrand() * 0.4})`)
    hole.addColorStop(1, 'rgba(0,0,0,0)')
    vctx.fillStyle = hole
    vctx.fillRect(hx - hr, hy - hr, hr * 2, hr * 2)
  }
  vctx.globalCompositeOperation = 'source-over'
  const veilTex = new THREE.CanvasTexture(veil)
  const mistGeo = new THREE.PlaneGeometry(1500, 1500)
  mistGeo.rotateX(-Math.PI / 2)
  const mists = [[0.6, 0.32], [1.2, 0.26], [1.9, 0.2], [2.7, 0.14]].map(([y, opacity]) => {
    const mat = new THREE.MeshBasicMaterial({ map: veilTex, transparent: true, opacity, depthWrite: false })
    mat.userData.full = opacity
    const mesh = noPick(new THREE.Mesh(mistGeo, mat))
    mesh.rotation.y = y * 1.7 // 層ごとに回して、むらの場所をずらす
    mesh.position.set(0, y, -7) // 芝生の真ん中
    mesh.visible = false
    scene.add(mesh)
    return mesh
  })

  // ダイヤモンドダスト: 空気の中の、細かい氷の粒のきらめき。空の球の子（カメラに付いて回る）。
  // 細かい粒（一面に）・大きめのきらめき（まばらに）・太陽のほうに集まるきらめき、の 3 つの点の集まり
  const glint = document.createElement('canvas')
  glint.width = glint.height = 32
  const gctx = glint.getContext('2d')
  const core = gctx.createRadialGradient(16, 16, 0, 16, 16, 7)
  core.addColorStop(0, 'rgba(255,255,255,1)')
  core.addColorStop(1, 'rgba(255,255,255,0)')
  gctx.fillStyle = core
  gctx.fillRect(0, 0, 32, 32)
  gctx.strokeStyle = 'rgba(255,255,255,0.9)'
  gctx.lineWidth = 1.6
  gctx.beginPath()
  gctx.moveTo(16, 1); gctx.lineTo(16, 31) // 十字の光の筋
  gctx.moveTo(1, 16); gctx.lineTo(31, 16)
  gctx.stroke()
  const glintTex = new THREE.CanvasTexture(glint)
  const dustPoints = (seed, count, place, size, opacity) => {
    const rand = seededRandom(seed)
    const pos = new Float32Array(count * 3)
    for (let i = 0; i < count; i += 1) {
      const p = place(rand)
      pos[i * 3] = p[0]
      pos[i * 3 + 1] = p[1]
      pos[i * 3 + 2] = p[2]
    }
    const geo = new THREE.BufferGeometry()
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3))
    const mat = new THREE.PointsMaterial({ color: 0xfffaf0, map: glintTex, size, sizeAttenuation: false, transparent: true, opacity,
      depthWrite: false, fog: false, blending: THREE.AdditiveBlending })
    mat.userData.full = opacity
    const pts = noPick(new THREE.Points(geo, mat))
    pts.frustumCulled = false
    pts.visible = false
    sky.add(pts)
    return pts
  }
  // まわり一面: カメラから 4〜45 の、低い所から頭の上まで
  const around = (rand) => {
    const a = rand() * Math.PI * 2
    const d = 4 + rand() ** 0.7 * 41
    return [Math.cos(a) * d, -3 + rand() * 16, Math.sin(a) * d]
  }
  // 太陽のほう: +Z を太陽の向きに合わせて回す。向きから 28 度までの円すいの中
  const towardSun = (rand) => {
    const off = rand() ** 0.8 * 28 * DEG
    const roll = rand() * Math.PI * 2
    const d = 6 + rand() * 50
    return [Math.sin(off) * Math.cos(roll) * d, Math.sin(off) * Math.sin(roll) * d, Math.cos(off) * d]
  }
  const dustFine = dustPoints('dust:fine', 900, around, 4, 0.8)
  const dustBright = dustPoints('dust:bright', 90, around, 13, 1)
  const dustSun = dustPoints('dust:sun', 420, towardSun, 8, 1)
  const white = new THREE.Color(0xffffff)

  // 空を塗り直すたびに呼ぶ。look は空の色・night は夜の度合い（0〜1）・sunDir は太陽の向き・overcast は空の灰色っぽさ
  return ({ look, night, sunDir, overcast }) => {
    const g = groundNow()
    FROST_COVER.value = g.frost && SNOW_COVER.value <= 0 ? 1 : 0
    const level = typeof g.puddles === 'number' && Number.isFinite(g.puddles) ? Math.min(1, Math.max(0, g.puddles)) : 0
    const size = 0.5 + 0.5 * THREE.MathUtils.smoothstep(level, 0.12, 0.8)
    puddleMat.color.setHex(g.ice ? PUDDLE_ICE : PUDDLE_WATER)
    for (const mesh of puddles) {
      mesh.visible = level > 0 && SNOW_COVER.value < SNOW_HIDE_FROM
      mesh.scale.set(size, 1, size)
    }
    rainbow.visible = g.rainbow === true && night < 0.5 && sunDir.y > 0
    if (rainbow.visible) {
      rainbow.quaternion.setFromUnitVectors(forward, away.copy(sunDir).multiplyScalar(-1).normalize())
      rainbowMat.opacity = 0.62 * (1 - night) * (1 - 0.4 * overcast)
    }
    const dusty = g.dust === true && night < 0.5 && sunDir.y > 0
    for (const pts of [dustFine, dustBright, dustSun]) {
      pts.visible = dusty
      pts.material.opacity = pts.material.userData.full * (1 - night)
    }
    if (dusty) dustSun.quaternion.setFromUnitVectors(forward, away.copy(sunDir).normalize())
    for (const mesh of mists) {
      mesh.visible = g.mist === true
      mesh.material.color.copy(look.horizon).lerp(white, 0.55)
      mesh.material.opacity = mesh.material.userData.full
    }
  }
}

// ---- 虫と渡り鳥（main.lua「虫と渡り鳥」の節）----
// 本体が庭の物の属性に載せた値で描く: 花壇の Butterfly（"white:2" の形）・池の Dragonfly（"blue"）と Fireflies（0〜1）・
// 芝生と柵の柱の Dragonfly（"red"）・GardenSky の Flock / FlockKind / FlockCount / FlockAt（渡り鳥の群れ）。
// 属性が届かない庭（古い本体）では、どれも描かない。どれも、物としては数えない（選べない・視界をふさがない）
const PASSERS = { beds: [], posts: [], pond: null, lawn: null, flock: null }
const FLOCK_HEIGHT = 260 // 群れの高さ（main.lua の PASS.flock.height と同じ数字）
const FLOCK_MAX = 15
// 届いた物の一覧から、虫の来ている物と、群れの場所を拾う（updateScene が毎回呼ぶ）
function notePassers(entities) {
  const next = { beds: [], posts: [], pond: null, lawn: null, flock: PASSERS.flock }
  for (const e of entities) {
    const a = e?.attributes
    if (!a) continue
    // 群れは、物の場所を見る前に読む（空の物の場所が欠けた回にも、来た群れを出し、去った群れを消す）
    if (typeof a.Flock === 'string') { // GardenSky。届いた回ごとに決め直す（場所が読めなければ、描かない）
      const m = /^(-?\d+),(-?\d+)$/.exec(typeof a.FlockAt === 'string' ? a.FlockAt : '')
      next.flock = (a.Flock === 'north' || a.Flock === 'south') && m
        ? { heading: a.Flock, kind: a.FlockKind === 'goose' ? 'goose' : 'swan', count: Math.min(FLOCK_MAX, Math.max(1, Math.round(Number(a.FlockCount) || 9))), x: Number(m[1]), z: Number(m[2]) }
        : null
    }
    const p = e.position
    if (!Array.isArray(p) || ![0, 1, 2].every((i) => Number.isFinite(p[i]))) continue // 場所の数字がそろわない物は拾わない
    if (a.AtHome) continue
    const role = a.RenderRole
    const size = Array.isArray(e.size) ? e.size : [1, 1, 1]
    if (role === 'FlowerBed' && typeof a.Butterfly === 'string' && a.Butterfly) {
      const [kind, count] = a.Butterfly.split(':')
      if (!Object.prototype.hasOwnProperty.call(BUTTERFLY_LOOKS, kind)) continue // 絵の表に無い種類は描かない
      next.beds.push({ x: p[0], y: p[1], z: p[2], size, rotation: e.rotation, kind, count: Math.min(3, Math.max(1, Number(count) || 1)), flower: a.FlowerKind })
    } else if (role === 'Pond') {
      const fire = Number(a.Fireflies)
      next.pond = { x: p[0], y: p[1], z: p[2], size, blue: a.Dragonfly === 'blue', fire: Number.isFinite(fire) ? Math.min(1, Math.max(0, fire)) : 0 }
    } else if (role === 'Lawn' && a.Dragonfly === 'red') {
      next.lawn = { x: p[0], y: p[1], z: p[2], size }
    } else if (role === 'FencePost' && a.Dragonfly === 'red') {
      next.posts.push({ x: p[0], top: p[1] + size[1] / 2, z: p[2] })
    }
  }
  Object.assign(PASSERS, next)
}
// 蝶の羽の絵（右の羽。左の端が付け根・上が前）
const BUTTERFLY_LOOKS = {
  white: { wing: 0.36, base: '#ffffff', edge: 'rgba(130,130,130,0.5)', edgeW: 3, tip: true, dots: [[38, 26, 3.4, '#3c3c3c']] },
  yellow: { wing: 0.36, base: '#f6d83e', edge: 'rgba(60,45,20,0.85)', edgeW: 5, dots: [[38, 26, 3, '#4a3a1a'], [26, 46, 3, '#f0a030']] },
  swallowtail: { wing: 0.5, base: '#f5e886', edge: 'rgba(20,20,20,0.95)', edgeW: 9, veins: true, tail: true, dots: [[36, 52, 3, '#3a6fe0'], [22, 54, 3, '#e0503a']] },
  peacock: { wing: 0.42, base: '#b0442a', edge: 'rgba(50,25,20,0.9)', edgeW: 5, dots: [[46, 17, 7, '#20242c'], [46, 17, 4.6, '#6aa0e8'], [46, 17, 2, '#f4e08a'], [34, 47, 6, '#20242c'], [34, 47, 3.8, '#6aa0e8']] },
}
function butterflyWingTexture(look) {
  const c = document.createElement('canvas')
  c.width = c.height = 64
  const g = c.getContext('2d')
  const outline = () => {
    g.beginPath()
    g.moveTo(1, 31)
    g.quadraticCurveTo(26, 2, 58, 5) // 前の羽の前のふち
    g.quadraticCurveTo(64, 16, 54, 30)
    g.lineTo(40, 35)
    g.quadraticCurveTo(54, 46, 46, 56) // 後ろの羽
    if (look.tail) { g.lineTo(44, 63); g.lineTo(39, 57) } // 尾の突起
    g.quadraticCurveTo(22, 62, 6, 42)
    g.closePath()
  }
  outline()
  g.fillStyle = look.base
  g.fill()
  g.save()
  outline()
  g.clip()
  g.strokeStyle = look.edge
  g.lineWidth = look.edgeW
  outline()
  g.stroke()
  if (look.tip) { // 前の羽の先の、黒っぽい所
    g.fillStyle = 'rgba(60,60,60,0.9)'
    g.beginPath(); g.moveTo(44, 0); g.lineTo(64, 0); g.lineTo(64, 20); g.closePath(); g.fill()
  }
  if (look.veins) {
    g.lineWidth = 1.6
    for (const [tx, ty] of [[52, 8], [58, 20], [44, 32], [48, 50], [28, 58]]) {
      g.beginPath(); g.moveTo(1, 31); g.lineTo(tx, ty); g.stroke()
    }
  }
  for (const [x, y, r, col] of look.dots || []) {
    g.fillStyle = col
    g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fill()
  }
  g.restore()
  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  return tex
}
function buildPassers(scene) {
  const noPick = (o) => { o.raycast = () => {}; o.userData.gardenNoAO = true; o.userData.gardenNoBlockView = true; return o }
  const root = noPick(new THREE.Group())
  scene.add(root)
  const tmpQ = new THREE.Quaternion()
  const tmpV = new THREE.Vector3()

  // 蝶: 胴と、付け根で折れる 2 枚の羽。頭は -Z。3 匹まで（1 匹目は花にとまり、あとは花の上を飛ぶ）
  const wingGeo = new THREE.PlaneGeometry(1, 1)
  wingGeo.translate(0.5, 0, 0)
  wingGeo.rotateX(-Math.PI / 2)
  const wingMats = {}
  for (const [kind, look] of Object.entries(BUTTERFLY_LOOKS)) {
    wingMats[kind] = new THREE.MeshBasicMaterial({ map: butterflyWingTexture(look), alphaTest: 0.5, side: THREE.DoubleSide })
  }
  const bodyMat = new THREE.MeshBasicMaterial({ color: 0x2a2622 })
  const bodyGeo = new THREE.BoxGeometry(0.05, 0.05, 0.36)
  const butterflies = [0, 1, 2].map((i) => {
    const g = new THREE.Group()
    g.add(noPick(new THREE.Mesh(bodyGeo, bodyMat)))
    const right = noPick(new THREE.Mesh(wingGeo, wingMats.white))
    const left = noPick(new THREE.Mesh(wingGeo, wingMats.white))
    g.add(right, left)
    g.visible = false
    root.add(g)
    const r = seededRandom(`butterfly:${i}`)
    return { g, right, left, ph: [r() * 6.28, r() * 6.28, r() * 6.28], at: [r() - 0.5, r() - 0.5], speed: 0.8 + r() * 0.5 }
  })

  // とんぼ: 頭は -Z・尾は +Z。大きな複眼・太い胸・節のある細い腹・脚 6 本を一つの形にまとめ（色は頂点に持つ）、羽 4 枚は別に付ける
  // （前の羽と後ろの羽で形が違う。透ける膜に、羽の筋と、先のほうの小さな色の付いた所＝縁紋）。
  // 赤いとんぼ（アキアカネ）は、柱の先に止まる分と、芝生の上を飛ぶ分。青くて細いとんぼ（イトトンボ）は、池の上の分
  const flyBodyMat = softMaterial({ vertexColors: true, gradientMap: TOON_GRADIENT })
  const flyParts = (parts) => { // [形, 色, 場所, 回し方, 大きさ] の並びを、一つの形にまとめる
    const pos = []
    const col = []
    const m = new THREE.Matrix4()
    const c = new THREE.Color()
    for (const [geo, hex, p, r = [0, 0, 0], s = [1, 1, 1]] of parts) {
      const g = geo.index ? geo.toNonIndexed() : geo.clone()
      m.compose(new THREE.Vector3(...p), new THREE.Quaternion().setFromEuler(new THREE.Euler(...r)), new THREE.Vector3(...s))
      g.applyMatrix4(m)
      c.set(hex)
      const a = g.attributes.position.array
      for (let i = 0; i < a.length; i += 3) {
        pos.push(a[i], a[i + 1], a[i + 2])
        col.push(c.r, c.g, c.b)
      }
      g.dispose()
    }
    const out = new THREE.BufferGeometry()
    out.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
    out.setAttribute('color', new THREE.Float32BufferAttribute(col, 3))
    out.computeVertexNormals() // 面ごとの向き（角ばった見た目）
    return out
  }
  const flyBall = new THREE.SphereGeometry(1, 7, 5)
  const flySeg = new THREE.CylinderGeometry(1, 1, 1, 6)
  flySeg.rotateX(Math.PI / 2) // 筒を前後（Z）に寝かせる
  const flyLeg = new THREE.BoxGeometry(1, 1, 1)
  const FLY_LOOKS = {
    // アキアカネ: 赤い腹・茶色がかった胸・赤茶色の複眼
    red: { eye: 0x8a2c1c, eyeR: 0.052, eyeX: 0.04, face: 0xe2b070, thorax: 0xb5602c, stripe: 0x4a2a1c, belly: [0xde3320, 0xc7291b], tip: 0x6a2418,
      r0: 0.03, r1: 0.017, segs: 7, len: 0.5, fore: [0.52, 0.19], hind: [0.5, 0.2], membrane: 'rgba(238,246,255,0.32)', stigma: 'rgba(150,60,30,0.95)', amber: true },
    // イトトンボ: 黒い腹に青い輪・青い胸・左右に離れた青い複眼。羽は 4 枚とも細い
    blue: { eye: 0x3fa4dc, eyeR: 0.036, eyeX: 0.056, face: 0x2a3038, thorax: 0x3a98e6, stripe: 0x1e232a, belly: [0x23272e, 0x3a98e6], tip: 0x3a98e6,
      r0: 0.016, r1: 0.011, segs: 8, len: 0.52, fore: [0.42, 0.12], hind: [0.41, 0.12], membrane: 'rgba(235,246,255,0.3)', stigma: 'rgba(40,44,52,0.95)', amber: false },
  }
  const flyBodyGeo = (look) => {
    const parts = [
      [flyBall, look.eye, [look.eyeX, 0.02, -0.135], [0, 0, 0], [look.eyeR, look.eyeR, look.eyeR * 1.1]],
      [flyBall, look.eye, [-look.eyeX, 0.02, -0.135], [0, 0, 0], [look.eyeR, look.eyeR, look.eyeR * 1.1]],
      [flyBall, look.face, [0, -0.005, -0.15], [0, 0, 0], [0.034, 0.034, 0.03]],
      [flyBall, look.thorax, [0, 0.005, -0.03], [0, 0, 0], [look.r0 * 2.0, look.r0 * 2.2, 0.095]],
      [flyLeg, look.stripe, [0, look.r0 * 2.2, -0.03], [0, 0, 0], [look.r0 * 1.2, 0.012, 0.13]], // 胸の背中の筋（羽の付け根）
    ]
    // 腹: 節ごとに細くなる筒。色を交互に替えて、節を見せる。少しだけ下へ反らせる
    const segLen = look.len / look.segs
    for (let i = 0; i < look.segs; i += 1) {
      const k = i / (look.segs - 1)
      const r = look.r0 + (look.r1 - look.r0) * k
      const z = 0.06 + segLen * (i + 0.5)
      const last = i === look.segs - 1
      parts.push([flySeg, last ? look.tip : look.belly[i % 2], [0, -0.012 * k * k * 4, z], [0.05 * k, 0, 0], [r, r, segLen * 0.94]])
    }
    // 脚 6 本: 胸の下から、外へ開いて下へ
    for (const side of [1, -1]) {
      for (const [z, lean] of [[-0.085, -0.35], [-0.04, 0], [0.01, 0.35]]) {
        parts.push([flyLeg, look.stripe, [side * 0.04, -0.075, z + lean * 0.04], [lean, 0, side * 0.5], [0.011, 0.1, 0.011]])
      }
    }
    return flyParts(parts)
  }
  // 羽の絵（右の羽。左の端が付け根・上が前のふち）。膜は透ける。筋と縁紋を描く
  const flyWingTex = (look, hind) => {
    const cv = document.createElement('canvas')
    cv.width = 128
    cv.height = 48
    const g = cv.getContext('2d')
    const narrow = look.fore[1] < 0.15
    const outline = () => {
      g.beginPath()
      if (hind && !narrow) { // 後ろの羽は、付け根の近くが広い
        g.moveTo(1, 18)
        g.quadraticCurveTo(50, 6, 116, 9)
        g.quadraticCurveTo(128, 14, 124, 24)
        g.quadraticCurveTo(100, 40, 52, 45)
        g.quadraticCurveTo(14, 46, 1, 28)
      } else {
        g.moveTo(1, 20)
        g.quadraticCurveTo(55, 7, 116, 8)
        g.quadraticCurveTo(128, 13, 124, 22)
        g.quadraticCurveTo(96, 37, 50, 38)
        g.quadraticCurveTo(16, 36, 1, 27)
      }
      g.closePath()
    }
    outline()
    g.fillStyle = look.membrane
    g.fill()
    g.save()
    outline()
    g.clip()
    if (look.amber) { // 付け根のほうの、うっすらした橙色
      const grad = g.createLinearGradient(0, 0, 34, 0)
      grad.addColorStop(0, 'rgba(235,150,40,0.6)')
      grad.addColorStop(1, 'rgba(235,150,40,0)')
      g.fillStyle = grad
      g.fillRect(0, 0, 34, 48)
    }
    // 羽の筋: 付け根から先へ伸びる筋と、それをつなぐ短い筋
    g.strokeStyle = 'rgba(45,36,30,0.5)'
    g.lineWidth = 1
    for (const [mx, my, ex, ey] of [[60, 16, 124, 17], [60, 24, 118, 28], [50, 30, 92, 36], [34, 30, 56, hind && !narrow ? 44 : 37]]) {
      g.beginPath(); g.moveTo(1, 23); g.quadraticCurveTo(mx, my, ex, ey); g.stroke()
    }
    g.strokeStyle = 'rgba(45,36,30,0.28)'
    for (let x = 14; x < 122; x += 9) {
      g.beginPath(); g.moveTo(x, 6); g.lineTo(x + 3, 46); g.stroke()
    }
    g.fillStyle = look.stigma // 縁紋（前のふちの、先のほう）
    g.fillRect(100, 8.5, 13, 4.5)
    g.fillStyle = 'rgba(45,36,30,0.8)' // 結節（前のふちの、まんなかの小さな節）
    g.fillRect(57, 8, 3, 4)
    g.restore()
    outline()
    g.strokeStyle = 'rgba(45,36,30,0.6)'
    g.lineWidth = 1.2
    g.stroke()
    g.beginPath() // 前のふちは太い
    g.moveTo(1, hind && !narrow ? 18 : 20)
    g.quadraticCurveTo(52, 6.5, 116, 8.5)
    g.strokeStyle = 'rgba(45,36,30,0.85)'
    g.lineWidth = 2.4
    g.stroke()
    const tex = new THREE.CanvasTexture(cv)
    tex.colorSpace = THREE.SRGBColorSpace
    tex.anisotropy = 4
    return tex
  }
  const flyWingGeo = new THREE.PlaneGeometry(1, 1)
  flyWingGeo.translate(0.5, 0, 0)
  flyWingGeo.rotateX(-Math.PI / 2)
  const flyKinds = {}
  for (const [kind, look] of Object.entries(FLY_LOOKS)) {
    const wingMat = (hind) => new THREE.MeshBasicMaterial({ map: flyWingTex(look, hind), transparent: true, depthWrite: false, side: THREE.DoubleSide })
    flyKinds[kind] = { look, body: flyBodyGeo(look), fore: wingMat(false), hind: wingMat(true) }
  }
  const makeFly = (kind, scale) => {
    const k = flyKinds[kind]
    const g = new THREE.Group()
    g.add(noPick(new THREE.Mesh(k.body, flyBodyMat)))
    // 羽 4 枚: 前の右・前の左・後ろの右・後ろの左。付け根は胸の背中
    const wings = []
    for (const [mat, size, z] of [[k.fore, k.look.fore, -0.075], [k.hind, k.look.hind, 0.0]]) {
      for (const side of [1, -1]) {
        const w = noPick(new THREE.Mesh(flyWingGeo, mat))
        w.scale.set(side * size[0], 1, size[1])
        w.position.set(side * 0.022, k.look.r0 * 2.2 + 0.008, z + size[1] * 0.28)
        w.userData.side = side
        g.add(w)
        wings.push(w)
      }
    }
    g.userData.wings = wings
    g.rotation.order = 'YXZ' // 向き（Y）を決めてから、体の軸で傾ける（X）
    g.scale.setScalar(scale)
    g.visible = false
    root.add(g)
    return g
  }
  // 羽の構え。sweep は前へ（頭のほうへ）振る角度・lift は上げる角度（下げるなら負）。前の羽と後ろの羽で少しずらす
  const poseWings = (g, sweep, liftFore, liftHind) => {
    g.userData.wings.forEach((w, i) => {
      const side = w.userData.side
      const hind = i >= 2
      w.rotation.set(0, side * (hind ? sweep - 0.12 : sweep + 0.06), side * (hind ? liftHind : liftFore))
    })
  }
  const perched = Array.from({ length: 12 }, () => makeFly('red', 1.5)) // 柱の先のとんぼは、離れた所からも分かる大きさに
  const redFlyers = Array.from({ length: 14 }, (_, i) => {
    const r = seededRandom(`dragonfly:red:${i}`)
    return { g: makeFly('red', 1.25), at: [r() - 0.5, r() - 0.5], h: 1.3 + r() * 2.6, yaw: r() * 6.28, ph: r() * 6.28 }
  })
  const blueFlyers = Array.from({ length: 3 }, (_, i) => {
    const r = seededRandom(`dragonfly:blue:${i}`)
    return { g: makeFly('blue', 1.15), at: [r() - 0.5, r() - 0.5], h: 0.3 + r() * 0.45, yaw: r() * 6.28, ph: r() * 6.28 }
  })

  // 蛍: 池のまわりの、黄緑の光の点。明るさは、点ごとにゆっくり点いたり消えたりする
  const FIRE_MAX = 70
  const glow = document.createElement('canvas')
  glow.width = glow.height = 32
  const gctx = glow.getContext('2d')
  const grad = gctx.createRadialGradient(16, 16, 0, 16, 16, 16)
  for (const [at, a] of [[0, 1], [0.22, 0.9], [0.5, 0.28], [1, 0]]) grad.addColorStop(at, `rgba(255,255,255,${a})`)
  gctx.fillStyle = grad
  gctx.fillRect(0, 0, 32, 32)
  const fireGeo = new THREE.BufferGeometry()
  const firePos = new Float32Array(FIRE_MAX * 3)
  const fireCol = new Float32Array(FIRE_MAX * 3)
  fireGeo.setAttribute('position', new THREE.BufferAttribute(firePos, 3))
  fireGeo.setAttribute('color', new THREE.BufferAttribute(fireCol, 3))
  const fireMat = new THREE.PointsMaterial({ map: new THREE.CanvasTexture(glow), size: 0.72, sizeAttenuation: true, vertexColors: true, transparent: true,
    depthWrite: false, fog: false, blending: THREE.AdditiveBlending })
  const fires = noPick(new THREE.Points(fireGeo, fireMat))
  fires.frustumCulled = false
  fires.visible = false
  root.add(fires)
  const fireSeeds = Array.from({ length: FIRE_MAX }, (_, i) => {
    const r = seededRandom(`firefly:${i}`)
    return { a: r() * 6.28, d: r() ** 1.6, h: 0.25 + r() ** 1.5 * 2.3, ph: r() * 6.28, rate: 0.55 + r() * 0.5, drift: r() * 6.28 }
  })
  const FIRE_COLOR = [0.78, 1.0, 0.36]

  // 渡り鳥の群れ: 首を前に伸ばした鳥を、くの字に並べる（頭は +Z。下から見上げる形）。羽ばたきは、羽の高さを変えるだけ
  const birdGeo = new THREE.BufferGeometry()
  const bv = []
  const tri = (a, b, c) => bv.push(...a, ...b, ...c)
  for (const s of [1, -1]) { // 羽（付け根から先へ、少し後ろへ流す）
    tri([s * 0.06, 0, 0.22], [s * 1.0, 1, -0.02], [s * 0.06, 0, -0.2])
    tri([s * 0.06, 0, -0.2], [s * 1.0, 1, -0.02], [s * 0.55, 0.5, -0.3])
  }
  tri([0.07, 0, 0.25], [0, 0, 0.95], [-0.07, 0, 0.25]) // 首
  tri([0.09, 0, 0.25], [-0.09, 0, 0.25], [0, 0, -0.5]) // 胴と尾
  birdGeo.setAttribute('position', new THREE.Float32BufferAttribute(bv, 3))
  const flockMat = new THREE.MeshBasicMaterial({ color: 0xffffff, side: THREE.DoubleSide, fog: false })
  const flock = noPick(new THREE.InstancedMesh(birdGeo, flockMat, FLOCK_MAX))
  flock.frustumCulled = false
  flock.visible = false
  root.add(flock)
  const BIRD_SPAN = 8.5 // 羽の片方の長さ
  const flockSeeds = Array.from({ length: FLOCK_MAX }, (_, i) => {
    const r = seededRandom(`flock:${i}`)
    return { dx: (r() - 0.5) * 0.5, dz: (r() - 0.5) * 0.6, dy: (r() - 0.5) * 6, ph: r() * 6.28 }
  })
  const birdM = new THREE.Matrix4()
  const birdS = new THREE.Vector3()
  const SWAN_SUN = new THREE.Color(0xfbfbf6)
  const SWAN_GREY = new THREE.Color(0x646c78)
  const GOOSE = new THREE.Color(0x4c4238)

  // 空を塗り直すたびに呼ぶ。night は夜の度合い（0〜1）・overcast は空の灰色っぽさ
  return ({ night, overcast }) => {
    const t = performance.now() / 1000

    // 蝶
    const bed = PASSERS.beds[0]
    const look = bed && BUTTERFLY_LOOKS[bed.kind]
    butterflies.forEach((b, i) => {
      b.g.visible = !!look && i < bed.count
      if (!b.g.visible) return
      b.right.material = b.left.material = wingMats[bed.kind]
      b.right.scale.set(look.wing, 1, look.wing * 1.15)
      b.left.scale.set(-look.wing, 1, look.wing * 1.15)
      const hx = Math.max(0.2, bed.size[0] / 2 - 0.6)
      const hz = Math.max(0.2, bed.size[2] / 2 - 0.5)
      const top = bed.size[1] * 0.4 + (bed.flower === 'sunflower' ? 1.25 : 0.62) // 花の高さ
      let flap
      if (i === 0) { // 花にとまって、羽をゆっくり開いたり閉じたりする
        tmpV.set(b.at[0] * 2 * hx, top, b.at[1] * 2 * hz)
        b.g.rotation.set(0, b.ph[0], 0)
        flap = 0.45 + 0.35 * Math.sin(t * 1.4 + b.ph[1])
      } else { // 花の上を、ひらひら飛ぶ
        const u = t * b.speed
        const px = Math.sin(u * 0.61 + b.ph[0]) * hx
        const pz = Math.sin(u * 0.83 + b.ph[1]) * hz
        const vx = Math.cos(u * 0.61 + b.ph[0]) * 0.61 * hx
        const vz = Math.cos(u * 0.83 + b.ph[1]) * 0.83 * hz
        tmpV.set(px, top + 0.7 + 0.25 * Math.sin(u * 2.3 + b.ph[2]) + 0.1 * Math.sin(u * 7.1), pz) // 花より上（芝を背にして見える高さ）
        b.g.rotation.set(0, Math.atan2(-vx, -vz), 0)
        flap = 0.5 + 0.45 * Math.sin(t * 15 + b.ph[2])
      }
      b.right.rotation.z = flap
      b.left.rotation.z = -flap
      if (bed.rotation) {
        tmpQ.copy(rotationToQuaternion(bed.rotation))
        tmpV.applyQuaternion(tmpQ)
        b.g.quaternion.premultiply(tmpQ)
      }
      b.g.position.set(bed.x + tmpV.x, bed.y + tmpV.y, bed.z + tmpV.z)
    })

    // とんぼ（柱の先）: アキアカネは、羽を前へ下げて止まる。尾を少し上げる
    perched.forEach((g, i) => {
      const post = PASSERS.posts[i]
      g.visible = !!post
      if (!post) return
      const r = seededRandom(`perch:${post.x.toFixed(1)}:${post.z.toFixed(1)}`)
      g.position.set(post.x, post.top + 0.125 * g.scale.y, post.z) // 脚の長さの分だけ、柱の先より上
      g.rotation.set(-0.3, r() * 6.28, 0) // 尾を上げる
      const settle = 0.04 * Math.sin(t * 0.8 + i) // ときどき、羽を少し動かす
      poseWings(g, 0.42 + settle, -0.3 - settle, -0.24 - settle)
    })
    // とんぼ（芝生の上）: 羽をほぼ水平に広げて飛ぶ（前の羽と後ろの羽を、互い違いに打つ）
    const lawn = PASSERS.lawn
    redFlyers.forEach((f) => {
      f.g.visible = !!lawn
      if (!lawn) return
      const hx = lawn.size[0] / 2 - 1.5
      const hz = lawn.size[2] / 2 - 1.5
      f.g.position.set(lawn.x + f.at[0] * 2 * hx + Math.sin(t * 0.5 + f.ph) * 0.6, lawn.y + f.h + Math.sin(t * 0.9 + f.ph) * 0.15,
        lawn.z + f.at[1] * 2 * hz + Math.cos(t * 0.4 + f.ph) * 0.6)
      f.g.rotation.set(0.06, f.yaw + Math.sin(t * 0.3 + f.ph) * 0.8, 0)
      const beat = Math.sin(t * 38 + f.ph * 7)
      poseWings(f.g, 0.02, 0.1 + 0.2 * beat, 0.06 - 0.2 * beat)
    })
    // とんぼ（池の上）
    const pond = PASSERS.pond
    blueFlyers.forEach((f) => {
      f.g.visible = !!pond && pond.blue
      if (!f.g.visible) return
      const hx = Math.max(0.3, pond.size[0] / 2 - 1)
      const hz = Math.max(0.3, pond.size[2] / 2 - 1)
      f.g.position.set(pond.x + f.at[0] * 2 * hx + Math.sin(t * 0.7 + f.ph) * 0.4, pond.y + f.h + Math.sin(t * 1.1 + f.ph) * 0.06,
        pond.z + f.at[1] * 2 * hz + Math.cos(t * 0.6 + f.ph) * 0.4)
      f.g.rotation.set(0.04, f.yaw + Math.sin(t * 0.4 + f.ph) * 1.2, 0)
      const beat = Math.sin(t * 30 + f.ph * 7)
      poseWings(f.g, 0.02, 0.14 + 0.22 * beat, 0.1 - 0.22 * beat)
    })

    // 蛍
    const lit = pond ? Math.round(FIRE_MAX * pond.fire) : 0
    fires.visible = lit > 0
    if (fires.visible) {
      const reach = Math.max(pond.size[0], pond.size[2]) / 2
      for (let i = 0; i < FIRE_MAX; i += 1) {
        const s = fireSeeds[i]
        const d = reach * 0.5 + s.d * 13 // 池のふちから、まわりの草の上まで
        firePos[i * 3] = pond.x + Math.cos(s.a) * d + Math.sin(t * 0.21 + s.drift) * 0.7
        firePos[i * 3 + 1] = pond.y + s.h + Math.sin(t * 0.33 + s.drift * 2) * 0.25
        firePos[i * 3 + 2] = pond.z + Math.sin(s.a) * d + Math.cos(t * 0.17 + s.drift) * 0.7
        const k = i < lit ? Math.max(0, Math.sin(t * s.rate + s.ph)) ** 3 : 0
        fireCol[i * 3] = FIRE_COLOR[0] * k
        fireCol[i * 3 + 1] = FIRE_COLOR[1] * k
        fireCol[i * 3 + 2] = FIRE_COLOR[2] * k
      }
      fireGeo.attributes.position.needsUpdate = true
      fireGeo.attributes.color.needsUpdate = true
    }

    // 渡り鳥の群れ
    const fl = PASSERS.flock
    flock.visible = !!fl && night < 0.9
    if (flock.visible) {
      flock.count = fl.count
      flock.position.set(fl.x, FLOCK_HEIGHT, fl.z)
      flock.rotation.set(0, fl.heading === 'north' ? 0 : Math.PI, 0)
      const neck = fl.kind === 'goose' ? 0.7 : 1
      for (let i = 0; i < fl.count; i += 1) {
        const s = flockSeeds[i]
        const row = Math.ceil(i / 2) // 先頭が 0。あとは左右に 1 羽ずつ
        const side = i % 2 ? 1 : -1
        tmpV.set(side * row * BIRD_SPAN * (1.25 + s.dx * 0.3), s.dy, -row * BIRD_SPAN * (1.2 + s.dz * 0.3))
        const up = Math.sin(t * 3.2 + s.ph) // 羽の上げ下げ
        birdS.set(BIRD_SPAN, BIRD_SPAN * (0.12 + 0.3 * up), BIRD_SPAN * neck)
        birdM.compose(tmpV, tmpQ.identity(), birdS)
        flock.setMatrixAt(i, birdM)
      }
      flock.instanceMatrix.needsUpdate = true
      if (fl.kind === 'goose') flockMat.color.copy(GOOSE)
      else flockMat.color.copy(SWAN_SUN).lerp(SWAN_GREY, Math.min(1, overcast * 1.1))
      flockMat.color.multiplyScalar(1 - 0.55 * night)
    }
  }
}

// ---- 丘の畑と遠くの山並み（main.lua「丘の畑と山の雪」の節）----
// 丘の畑: 野原の外の丘に、帯の形の畑を並べる（庭から見て、奥へ伸びる縞に見える向き）。
// 場所は、庭の真ん中から見て手前に林の無い向き（林の切れ目）。何をどの帯に植えるかは、名前から決まる。
// その日の姿は、本体が GardenSky の属性 HillFields に載せる（"wheat:gold,potato:flower,…"）。絵は、姿ごとの色で塗るだけ。
// 表に無い姿・届かない作物の帯は、まわりの丘と同じ草の色（古い本体の庭では、畑は草の丘に見える）
const HILL_SOIL = 0x9c6f4a
const HILL_CROP_LOOKS = {
  // 秋まきの麦: 芽の筋 → 緑 → 色づき → 金色 → 刈り跡 → 土
  wheat: { sprout: 0x8c9a58, green: 0x6fc04e, turning: 0xbccb5a, gold: 0xe9c24f, stubble: 0xddcd90, soil: HILL_SOIL },
  // 春まきの麦: 土 → 緑 → 色づき → 金色 → 刈り跡 → 黄色い花（緑肥のキカラシ）→ 土
  wheat2: { soil: HILL_SOIL, green: 0x82cc58, turning: 0xc6cf5e, gold: 0xecc955, stubble: 0xdccb8c, mustard: 0xf2dc3e },
  // じゃがいも: 土 → 緑 → 白い花 → 緑 → 枯れ色 → 土
  potato: { soil: 0xa3744c, green: 0x4fa846, flower: 0xdcead0, wither: 0xb9a65e },
  // ビート: 土 → 濃い緑 → 土
  beet: { soil: 0x94673f, green: 0x3f9c4c },
  // そば: 土 → 緑 → 白い花 → 赤茶色 → 土
  soba: { soil: HILL_SOIL, green: 0x86c463, flower: 0xf4f2e6, red: 0xb05a42 },
  // ラベンダー: 花の無い間は灰色がかった緑、花は紫
  lavender: { rest: 0x86a37d, flower: 0x9b7fd4 },
}
const HILL_CROPS = Object.keys(HILL_CROP_LOOKS)
const HILL_FARM_NEAR = 170 // これより手前に木のある向きには、畑を置かない
// 畑のまとまり（sectors。林の切れ目ひとつ分）と、その中の帯（strips）。
// 角度は度（地面の輪の刻みと同じ。0 度は +X、90 度は +Z）。a0・a1 は 360 を超えることがある
function makeHillFarms(seedText, trees) {
  // 向き（1 度ごと）に、庭の真ん中から見て、手前に木があるか
  const blocked = new Uint8Array(360)
  for (const t of trees) {
    const r = Math.hypot(t.x, t.z)
    if (r >= HILL_FARM_NEAR) continue
    const d = (Math.atan2(t.z, t.x) * 180) / Math.PI
    const half = (Math.atan2(t.size * 1.2, r) * 180) / Math.PI + 0.5
    for (let a = Math.floor(d - half); a <= Math.ceil(d + half); a += 1) blocked[((a % 360) + 360) % 360] = 1
  }
  // 木の無い向きの続き（start 度から len 度ぶん）を、一周ぐるりと探す
  const runs = []
  const first = Math.max(0, blocked.indexOf(1))
  let start = null
  for (let k = 1; k <= 360; k += 1) {
    if (!blocked[(first + k) % 360]) {
      if (start == null) start = first + k
    } else if (start != null) {
      runs.push({ start, len: first + k - start })
      start = null
    }
  }
  if (start != null) runs.push({ start, len: first + 361 - start })
  const rand = seededRandom(`${seedText}:farms`)
  const strips = []
  const sectors = []
  let deck = []
  let last = null
  for (const run of runs) {
    if (run.len < 12) continue
    const width = Math.min(44, run.len - 2)
    let a = run.start + Math.floor((run.len - width) / 2)
    const end = a + width
    sectors.push({ a0: a, a1: end, wave: rand() * 100 })
    const rIn = 160 + rand() * 12
    const rOut = 412 + rand() * 18
    while (end - a >= 2) {
      // 作物は、山札から順に引く（どの作物も、同じくらいの数になる）。隣と同じ物は後に回す
      if (!deck.length) {
        deck = HILL_CROPS.slice()
        for (let i = deck.length - 1; i > 0; i -= 1) {
          const j = Math.floor(rand() * (i + 1))
          ;[deck[i], deck[j]] = [deck[j], deck[i]]
        }
      }
      let pick = deck.findIndex((name) => name !== last)
      if (pick < 0) pick = 0
      const crop = deck.splice(pick, 1)[0]
      const w = crop === 'lavender' ? 2 + Math.floor(rand() * 2) : 3 + Math.floor(rand() * 4)
      strips.push({ a0: a, a1: Math.min(end, a + w), r0: rIn + rand() * 14, r1: rOut - rand() * 28, crop, shade: 0.95 + rand() * 0.1 })
      a += w + 1 // 帯の間に、草のあぜを 1 度ぶん空ける
      last = crop
    }
  }
  return { strips, sectors }
}
// 畑のまとまりの向きで、丘を持ち上げる高さ（庭に向いた斜面を作る。まとまりの外は 0）。
// 平らな丘のままだと、畑は細い筋にしか見えなかった（2026-11-23 試しの庭の絵で見た）
const HILL_FARM_LIFT = 30
function hillLift(sectors, wave, x, z) {
  const r = Math.hypot(x, z)
  if (r <= 160 || r >= 600) return 0
  const d = ((Math.atan2(z, x) * 180) / Math.PI + 360) % 360
  let lift = 0
  for (const s of sectors) {
    for (const dd of [d, d + 360]) {
      if (dd <= s.a0 - 4 || dd >= s.a1 + 4) continue
      const mask = THREE.MathUtils.smoothstep(dd, s.a0 - 4, s.a0 + 3) * (1 - THREE.MathUtils.smoothstep(dd, s.a1 - 3, s.a1 + 4))
      lift = Math.max(lift, mask * (0.72 + 0.56 * wave(dd / 9 + s.wave, s.wave)))
    }
  }
  if (lift <= 0) return 0
  return HILL_FARM_LIFT * lift * THREE.MathUtils.smoothstep(r, 160, 400) * (1 - THREE.MathUtils.smoothstep(r, 430, 600))
}
function hillStripAt(strips, deg, r) {
  const d = ((deg % 360) + 360) % 360
  for (const s of strips) {
    if (r < s.r0 || r >= s.r1) continue
    if ((d >= s.a0 && d < s.a1) || (d + 360 >= s.a0 && d + 360 < s.a1)) return s
  }
  return null
}
// 本体から届いた畑の姿（"作物:姿,…"）を、作物 → 色 の表にする。読めない物は入れない
function hillLooks(text) {
  const out = {}
  if (typeof text !== 'string') return out
  for (const part of text.split(',')) {
    const [crop, stage] = part.split(':')
    const hex = HILL_CROP_LOOKS[crop]?.[stage]
    if (typeof hex === 'number') out[crop] = hex
  }
  return out
}
function hillFieldsText() {
  const o = globalThis.__gardenHillFields // 撮影の確かめ用
  return typeof o === 'string' ? o : SEASON.fields
}
// 畑の帯を、丘の地面のすぐ上に重ねて描く（帯の境目がにじまないよう、地面とは別の形にする）。
// grassBase(x, y, z, out) は、その場所の丘の草の、もとの色。返すのは、塗り直す関数（tone は草の色。芝と同じ値）
function buildHillFields(scene, strips, landY, grassBase) {
  const pos = []
  const base = [] // 姿が届かないときの色（まわりの丘の草の、もとの色）
  const shade = []
  const cropOf = []
  const c = new THREE.Color()
  const corner = (deg, r) => {
    const a = (deg * Math.PI) / 180
    const x = Math.cos(a) * r
    const z = Math.sin(a) * r
    return [x, landY(x, z) + 0.9, z]
  }
  for (const s of strips) {
    const crop = HILL_CROPS.indexOf(s.crop)
    const nA = Math.max(1, Math.round((s.a1 - s.a0) / 0.5))
    const nR = Math.max(1, Math.round((s.r1 - s.r0) / 10))
    for (let ia = 0; ia < nA; ia += 1) {
      const d0 = s.a0 + ((s.a1 - s.a0) * ia) / nA
      const d1 = s.a0 + ((s.a1 - s.a0) * (ia + 1)) / nA
      const row = s.shade // うねの筋は、塗り（HOUSE_SURFACES.field）で描く
      for (let ir = 0; ir < nR; ir += 1) {
        const ra = s.r0 + ((s.r1 - s.r0) * ir) / nR
        const rb = s.r0 + ((s.r1 - s.r0) * (ir + 1)) / nR
        const p = corner(d0, ra)
        const q = corner(d1, ra)
        const u = corner(d0, rb)
        const v = corner(d1, rb)
        // 上を向く面を表にする（丘の地面の三角形と同じ回り方）
        for (const w of [p, q, u, q, v, u]) {
          pos.push(w[0], w[1], w[2])
          grassBase(w[0], w[1], w[2], c)
          base.push(c.r, c.g, c.b)
          shade.push(row)
          cropOf.push(crop)
        }
      }
    }
  }
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.setAttribute('color', new THREE.Float32BufferAttribute(base.slice(), 3))
  // 面ごとに途切れない、丘のなだらかな向き（四角ごとの向きにすると、格子の模様に見えた）
  const nrm = []
  const nv = new THREE.Vector3()
  for (let i = 0; i < pos.length; i += 3) {
    const x = pos[i]; const z = pos[i + 2]; const e = 7
    nv.set(landY(x - e, z) - landY(x + e, z), e * 2, landY(x, z - e) - landY(x, z + e)).normalize()
    nrm.push(nv.x, nv.y, nv.z)
  }
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(nrm, 3))
  const mat = softMaterial({ color: 0xffffff, vertexColors: true, roughness: 1 })
  addSnowCover(mat, 0, { surface: 'field' })
  const mesh = new THREE.Mesh(geo, mat)
  mesh.receiveShadow = false
  mesh.raycast = () => {}
  scene.add(mesh)
  const color = geo.attributes.color
  const from = new THREE.Color()
  let shown
  return (tone) => {
    const text = hillFieldsText()
    const key = `${tone}|${text}`
    if (key === shown) return
    shown = key
    const looks = hillLooks(text)
    const cropHex = HILL_CROPS.map((name) => looks[name])
    for (let i = 0; i < color.count; i += 1) {
      const hex = cropHex[cropOf[i]]
      if (hex != null) c.setHex(hex).multiplyScalar(shade[i])
      else grassColor(c, from.setRGB(base[i * 3], base[i * 3 + 1], base[i * 3 + 2]), tone)
      color.setXYZ(i, c.r, c.g, c.b)
    }
    color.needsUpdate = true
  }
}

// 遠くの山並み: 東から南南東の空の下に、青い山を並べる（旭川から見える大雪山と十勝岳連峰の向き）。
// 雪は、本体が GardenSky の属性 MountainSnow に載せる（0 無い 〜 1 すそまで白い）。高い所から白くなり、高い所に最後まで残る。
// 属性が届かない庭（古い本体）は、雪の無い山。
// かすみ: 晴れの日は空の色を少し混ぜる（遠くの物の青さ）。雲が厚いほど空の色に溶け、雨・雪・霧の日は見えない。夜は、うっすらした影だけ。
// 太陽・月・星より後に描く（透ける物として、MOUNTAIN_ORDER の順番で）ので、山の後ろから昇り、山の後ろに沈む
function mountainSnow() {
  const o = globalThis.__gardenMountainSnow // 撮影の確かめ用
  const v = typeof o === 'number' ? o : SEASON.mount
  return typeof v === 'number' && Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0
}
const MOUNTAIN_CLEAR_HAZE = 0.34
const MOUNTAIN_NIGHT_HAZE = 0.86
const MOUNTAIN_HAZE = { value: MOUNTAIN_CLEAR_HAZE }
const MOUNTAINS = new Set() // 山並みの形（見えない日は、描かない）
function setMountainHaze(wl, night) {
  // 夜は、空の色にほとんど溶かす（雪の山が、暗い空の前で白く光って見えた。2026-11-23 試しの庭の絵で見た）
  const clear = MOUNTAIN_CLEAR_HAZE + (MOUNTAIN_NIGHT_HAZE - MOUNTAIN_CLEAR_HAZE) * Math.min(1, Math.max(0, night || 0))
  MOUNTAIN_HAZE.value = wl.fogFar >= 650 ? Math.min(1, clear + wl.overcast * 0.78) : 1
  for (const mesh of MOUNTAINS) mesh.visible = MOUNTAIN_HAZE.value < 0.995
}
// 峰: 方位（北 0・東 90・南 180）・高さ（庭から見上げる角度）・すその幅（度）・形（1 より小さいと丸い肩、大きいととがる）
const MOUNTAIN_PEAKS = [
  { at: 92, top: 9.0, wide: 12, sharp: 0.85 },
  { at: 102, top: 11.8, wide: 13, sharp: 0.8 },
  { at: 110, top: 13.2, wide: 9, sharp: 0.9 }, // いちばん高い峰
  { at: 119, top: 10.6, wide: 11, sharp: 0.85 },
  { at: 139, top: 8.8, wide: 8, sharp: 1.15 },
  { at: 148, top: 10.5, wide: 7, sharp: 1.2 },
  { at: 156, top: 9.5, wide: 6, sharp: 1.15 },
  { at: 165, top: 8.2, wide: 9, sharp: 1.1 },
]
const MOUNTAIN_TOP = Math.max(...MOUNTAIN_PEAKS.map((p) => p.top))
const MOUNTAIN_FROM = 76
const MOUNTAIN_TO = 182
const MOUNTAIN_R = 1400
function buildMountains(scene, seedText) {
  const rough = makeNoise(`${seedText}:mountain`)
  const rad = (deg) => (deg * Math.PI) / 180
  // その方位の、稜線の高さ（度）
  const crest = (deg) => {
    let e = 0
    for (const p of MOUNTAIN_PEAKS) {
      const u = Math.abs(deg - p.at) / p.wide
      if (u < 1) e = Math.max(e, p.top * (0.45 * (1 - u) ** p.sharp + 0.55 * (0.5 + 0.5 * Math.cos(Math.PI * u))))
    }
    const edge = THREE.MathUtils.smoothstep(deg, MOUNTAIN_FROM, MOUNTAIN_FROM + 10) * (1 - THREE.MathUtils.smoothstep(deg, MOUNTAIN_TO - 10, MOUNTAIN_TO))
    e = Math.max(e, 6.2) + (rough(deg / 2.2, 3.7) - 0.5) * 2.6 + (rough(deg * 1.3, 9.1) - 0.5) * 0.9
    return e * edge
  }
  const topY = MOUNTAIN_R * Math.tan(rad(MOUNTAIN_TOP))
  const cols = Math.round((MOUNTAIN_TO - MOUNTAIN_FROM) / 0.25)
  const rows = 18
  const grid = []
  for (let i = 0; i <= cols; i += 1) {
    const deg = MOUNTAIN_FROM + ((MOUNTAIN_TO - MOUNTAIN_FROM) * i) / cols
    const peakY = MOUNTAIN_R * Math.tan(rad(crest(deg)))
    for (let k = 0; k <= rows; k += 1) {
      const f = 1 - k / rows // 1 稜線 〜 0 すそ
      const inner = k > 0 && k < rows
      const jitter = inner ? rough(i * 0.375 + k * 1.1, k * 1.1) - 0.5 : 0
      const a = rad(deg + jitter * 0.5)
      const r = MOUNTAIN_R - (1 - f) * 300 * (1 + jitter * 0.35)
      const y = k === rows ? -20 : peakY * f ** 1.2 * (1 + (inner ? (rough(i * 0.155 + k * 0.05, k * 0.4 + 11) - 0.5) * 0.42 : 0))
      const yn = y * (1 + (rough(i * 0.1 + 40, k * 0.27) - 0.5) * 0.36)
      grid.push({ x: -Math.sin(a) * r, y, z: Math.cos(a) * r, snowAt: (1 - yn / topY) / 0.92, high: THREE.MathUtils.clamp(y / topY, 0, 1) })
    }
  }
  const pos = []
  const base = []
  const snowAt = []
  const low = new THREE.Color(0x4f7f78) // すその森
  const high = new THREE.Color(0x5a6f9e) // 上のほうの岩
  const c = new THREE.Color()
  const ab = new THREE.Vector3()
  const ac = new THREE.Vector3()
  const face = new THREE.Vector3()
  const put = (p) => {
    pos.push(p.x, p.y, p.z)
    c.copy(low).lerp(high, THREE.MathUtils.smoothstep(p.high, 0.15, 0.6))
    base.push(c.r, c.g, c.b)
    snowAt.push(p.snowAt)
  }
  const tri = (p, q, s) => {
    // 庭のほう（と上）を向く面を表にする
    ab.set(q.x - p.x, q.y - p.y, q.z - p.z)
    ac.set(s.x - p.x, s.y - p.y, s.z - p.z)
    face.crossVectors(ab, ac)
    const toward = -(face.x * p.x + face.z * p.z) / MOUNTAIN_R + face.y * 0.3
    put(p)
    if (toward >= 0) { put(q); put(s) } else { put(s); put(q) }
  }
  for (let i = 0; i < cols; i += 1) {
    for (let k = 0; k < rows; k += 1) {
      const p = grid[i * (rows + 1) + k]
      const q = grid[(i + 1) * (rows + 1) + k]
      const s = grid[i * (rows + 1) + k + 1]
      const t = grid[(i + 1) * (rows + 1) + k + 1]
      if ((i + k) % 2) { tri(p, q, t); tri(p, t, s) } else { tri(p, q, s); tri(q, t, s) }
    }
  }
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.setAttribute('color', new THREE.Float32BufferAttribute(base, 3))
  geo.computeVertexNormals() // 頂点を分けてあるので、面ごとの向きになる（面の見える低ポリの山）
  const mat = softMaterial({ color: 0xffffff, vertexColors: true, gradientMap: TOON_GRADIENT, transparent: true })
  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uHaze = MOUNTAIN_HAZE
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', '#include <common>\nuniform float uHaze;')
      .replace('#include <fog_fragment>', 'gl_FragColor.rgb = mix(mix(gl_FragColor.rgb, vColor.rgb * fogColor * 1.12, 0.42), fogColor, uHaze);')
  }
  const mesh = new THREE.Mesh(geo, mat)
  mesh.renderOrder = MOUNTAIN_ORDER
  mesh.raycast = () => {}
  mesh.userData.gardenNoAO = true
  mesh.userData.gardenNoBlockView = true
  scene.add(mesh)
  MOUNTAINS.add(mesh)
  const color = geo.attributes.color
  const white = new THREE.Color(0xffffff)
  let shown
  return () => {
    const snow = mountainSnow()
    if (snow === shown) return
    shown = snow
    for (let i = 0; i < color.count; i += 1) {
      c.setRGB(base[i * 3], base[i * 3 + 1], base[i * 3 + 2])
      if (snow > 0) {
        const k = THREE.MathUtils.smoothstep(snow, snowAt[i] - 0.025, snowAt[i] + 0.025)
        if (k > 0) c.lerp(white, k)
      }
      color.setXYZ(i, c.r, c.g, c.b)
    }
    color.needsUpdate = true
  }
}

// とがった木: 枝の段を重ねた形（高さ 2.8・真ん中が原点。前の円すいと同じ大きさ）
function pineGeometry() {
  const rand = seededRandom('pine')
  const pos = []
  const tiers = 7
  const pts = 14
  for (let t = 0; t < tiers; t += 1) {
    const y0 = -1.4 + (t / tiers) * 2.5
    const y1 = y0 + 0.95 - t * 0.05
    const r = 1.02 * (1 - t / (tiers + 0.35))
    const ring = []
    for (let i = 0; i < pts; i += 1) {
      const a = (i / pts) * Math.PI * 2 + t
      const k = r * (i % 2 ? 0.74 : 1) * (0.9 + rand() * 0.2)
      ring.push([Math.cos(a) * k, y0 - (i % 2 ? 0 : 0.13) , Math.sin(a) * k])
    }
    for (let i = 0; i < pts; i += 1) {
      const a = ring[i]
      const b = ring[(i + 1) % pts]
      pos.push(...b, ...a, 0, y1, 0)
      pos.push(...a, ...b, 0, y0 + 0.12, 0)
    }
  }
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.computeVertexNormals()
  return geo
}
function buildDistantLand(scene, seedText = 'land') {
  const height = makeLandHeight(seedText)
  const tint = makeNoise(`${seedText}:tint`)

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

  // 丘の畑（「丘の畑と山の雪」の節）。庭から見て、手前に林の無い向きに、帯の形の畑を並べる。
  // その向きの丘は、庭に向いた斜面になるよう少し持ち上げる（平らな丘のままだと、畑は細い筋にしか見えなかった）。
  // 帯の中に立つはずだった木は、大きさを 0 にして描かない（乱数の順番を変えないよう、並びには残す）
  const farms = makeHillFarms(seedText, [...crowns, ...pines])
  const farmWave = makeNoise(`${seedText}:farmlift`)
  const landY = (x, z) => height(x, z) + hillLift(farms.sectors, farmWave, x, z)
  for (const t of [...crowns, ...pines]) {
    t.y = landY(t.x, t.z)
    if (hillStripAt(farms.strips, (Math.atan2(t.z, t.x) * 180) / Math.PI, Math.hypot(t.x, t.z))) t.size = 0
  }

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
  // その場所の丘の草の、もとの色（畑の帯も、姿が届かないときはこの色で塗る）
  const landGrass = (x, y, z, out) => {
    out.copy(low).lerp(high, THREE.MathUtils.clamp(y / 28, 0, 1))
    if (y > 40) out.lerp(peak, THREE.MathUtils.clamp((y - 40) / 60, 0, 0.6))
    return out.multiplyScalar(0.93 + tint(x / 40, z / 40) * 0.14)
  }
  for (let i = 0; i <= rings; i += 1) {
    const r = r0 + (r1 - r0) * (i / rings) ** 2
    for (let j = 0; j <= segs; j += 1) {
      const a = (j / segs) * Math.PI * 2
      const x = Math.cos(a) * r
      const z = Math.sin(a) * r
      const y = landY(x, z)
      pos.push(x, y, z)
      landGrass(x, y, z, c)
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
  const landMat = softMaterial({ color: 0xffffff, vertexColors: true, roughness: 1 })
  addSnowCover(landMat, 0, { surface: 'land' })
  const land = new THREE.Mesh(geo, landMat)
  land.receiveShadow = false
  land.raycast = () => {}  // 視点の当たり判定で何万枚もの三角形を調べない（遠景は視線をさえぎらない）
  scene.add(land)
  // 丘の草の色も、芝・野原と同じに替える（野原の端で色が切れないように）。もとの色は col に控えてある
  const landColor = geo.attributes.color
  const landBase = new THREE.Color()
  // 丘の畑の帯（地面のすぐ上に重ねる）と、遠くの山並み。草の色が替わったときは、畑の帯も塗り直す
  const paintFields = buildHillFields(scene, farms.strips, landY, landGrass)
  const paintMountains = buildMountains(scene, seedText)
  let landTone
  growGrass(land, (tone) => {
    for (let i = 0; i < landColor.count; i += 1) {
      grassColor(c, landBase.setRGB(col[i * 3], col[i * 3 + 1], col[i * 3 + 2]), tone)
      landColor.setXYZ(i, c.r, c.g, c.b)
    }
    landColor.needsUpdate = true
    landTone = tone
    paintFields(tone)
  })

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
    t.mix = rand()
    crownMesh.setColorAt(i, c.copy(leafA).lerp(leafB, t.mix).multiplyScalar(t.shade))
  })
  const pineMesh = new THREE.InstancedMesh(pineGeometry(), toon(0xffffff), pines.length)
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
    sc.set(t.size * 0.42, t.size * 0.9, t.size * 0.42)
    trunkMesh.setMatrixAt(i, m.compose(v, q, sc))
  })
  for (const mesh of [crownMesh, pineMesh, trunkMesh]) mesh.raycast = () => {}
  scene.add(crownMesh, pineMesh, trunkMesh)

  // 林の一年（「木の一年」の節）。丸い木は、庭の木と同じ段階を、木ごとに数日ずらしてたどる（林が少しずつ色づく）。
  // とがった木の 3 本に 1 本はカラマツ: ほかの木より 2 週間遅れて金色になり、冬は葉が無い。残りは一年じゅう緑。
  // 並びと夏の色は今までと同じにするため、別の乱数で決める
  const rand2 = seededRandom(`${seedText}:season`)
  for (const t of crowns) {
    t.shift = Math.round((rand2() - 0.5) * 12)
    t.tone = new THREE.Color(LEAF_AUTUMN[Math.floor(rand2() * LEAF_AUTUMN.length)])
  }
  for (const t of pines) {
    t.larch = rand2() < 0.34
    t.shift = Math.round((rand2() - 0.5) * 8)
  }
  // 葉の無い木は、丸い玉をやめて、枝を束ねた形で描く（灰色の玉のままだと、枯れた玉が並んで見えた）
  const twigGeo = (() => {
    const stick = new THREE.CylinderGeometry(0.45, 1, 1, 3, 1, true)
    stick.translate(0, 0.5, 0)
    const src = stick.attributes.position
    const tw = seededRandom(`${seedText}:twig`)
    const from = new THREE.Vector3(0, -0.5, 0)
    const list = []
    const sprig = (at, dir, len, rad, depth) => {
      list.push([at, dir, len, rad])
      if (depth >= 2) return
      for (let i = 0; i < 4; i += 1) {
        const d = dir.clone().applyAxisAngle(BRANCH_UP, (i % 2 ? 1 : -1) * (0.45 + tw() * 0.6))
        d.y += (tw() - 0.2) * 0.4
        sprig(at.clone().addScaledVector(dir, len * (0.35 + i * 0.2)), d.normalize(), len * (0.5 - i * 0.05), rad * 0.5, depth + 1)
      }
    }
    list.push([from, new THREE.Vector3(0.05, 1, 0).normalize(), 1.3, 0.06])
    for (let i = 0; i < 7; i += 1) {
      const az = ((i + tw() * 0.6) / 7) * Math.PI * 2
      const y = 0.45 + tw() * 0.45
      const r = Math.sqrt(1 - y * y)
      sprig(new THREE.Vector3(0, -0.5 + (i % 3) * 0.22, 0), new THREE.Vector3(Math.cos(az) * r, y, Math.sin(az) * r), 0.95 + tw() * 0.25, 0.042, i === 6 ? 1 : 0)
    }
    const pos = []
    const index = []
    const mm = new THREE.Matrix4()
    const qq = new THREE.Quaternion()
    const ss = new THREE.Vector3()
    const p = new THREE.Vector3()
    for (const [at, dir, len, rad] of list) {
      const base = pos.length / 3
      mm.compose(at, qq.setFromUnitVectors(BRANCH_UP, dir), ss.set(rad, len, rad))
      for (let i = 0; i < src.count; i += 1) {
        p.fromBufferAttribute(src, i).applyMatrix4(mm)
        pos.push(p.x, p.y, p.z)
      }
      for (let i = 0; i < stick.index.count; i += 1) index.push(base + stick.index.getX(i))
    }
    const geo = new THREE.BufferGeometry()
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
    geo.setIndex(index)
    geo.computeVertexNormals()
    stick.dispose()
    return geo
  })()
  const twigMesh = new THREE.InstancedMesh(twigGeo, toon(0xffffff, { side: THREE.DoubleSide }), crowns.length)
  twigMesh.raycast = () => {}
  const twigCol = new THREE.Color(0x8c7868)
  const rimeCol = new THREE.Color(RIME_BRANCH)
  crowns.forEach((t, i) => {
    twigMesh.setMatrixAt(i, m.compose(v.set(t.x, t.y + t.size * 1.25, t.z), q, sc.set(0, 0, 0)))
    twigMesh.setColorAt(i, c.copy(twigCol).multiplyScalar(t.shade))
  })
  scene.add(twigMesh)
  const bare = new THREE.Color(0x9a8f88)
  const bud = new THREE.Color(0xb9e07a)
  const larchCol = { 1: new THREE.Color(0xa8d47a), 2: new THREE.Color(0x8fd060), 3: new THREE.Color(0x5fae52), 4: new THREE.Color(0xa9b94e), 5: new THREE.Color(0xe0a82e), 6: new THREE.Color(0xc98f2e), 0: new THREE.Color(0x9c8a70) }
  const summer = new THREE.Color()
  let shownDay
  return (day) => {
    paintFields(landTone) // 丘の畑（替わったときだけ塗り直す）
    paintMountains() // 山の雪（替わったときだけ塗り直す）
    const key = SEASON.leafCal && day != null ? Math.round(day) : null
    const rime = groundNow().rime === true // 霧氷（「空と地面に起きること」）
    // 暦だけ・霧氷だけが替わったときも塗り直す（暦がまだ届いていない間に、霧氷が替わったときも。Codex 1 巡目）
    const shownKey = `${key}:${SEASON.leafCalText}:${rime ? 1 : 0}`
    if (shownKey === shownDay) return
    shownDay = shownKey
    crowns.forEach((t, i) => {
      const st = key == null ? 3 : leafStageAt(key + t.shift)
      summer.copy(leafA).lerp(leafB, t.mix)
      if (st === 0) c.copy(bare)
      else if (st === 1) c.copy(bare).lerp(bud, 0.6)
      else if (st === 6) c.copy(t.tone).lerp(bare, 0.55)
      else seasonCrownColor(c, summer, st, t.tone)
      crownMesh.setColorAt(i, c.multiplyScalar(t.shade))
      // 葉の無い間は、玉を消して枝の束を出す。芽吹きと散りの間は、玉をひとまわり小さくする
      const k = st === 0 ? 0 : st === 1 || st === 6 ? 0.9 : 1
      v.set(t.x, t.y + t.size * 1.25, t.z)
      sc.set(t.size * k, t.size * 1.1 * k, t.size * k)
      crownMesh.setMatrixAt(i, m.compose(v, q, sc))
      const b = st === 0 ? t.size : 0
      twigMesh.setMatrixAt(i, m.compose(v, q, sc.set(b, b * 1.1, b)))
      twigMesh.setColorAt(i, c.copy(rime ? rimeCol : twigCol).multiplyScalar(rime ? 0.94 + (t.shade - 0.85) * 0.2 : t.shade))
    })
    twigMesh.instanceMatrix.needsUpdate = true
    if (twigMesh.instanceColor) twigMesh.instanceColor.needsUpdate = true
    pines.forEach((t, i) => {
      let k = 1
      if (!t.larch || key == null) {
        c.copy(pineCol)
      } else {
        const spring = leafStageAt(key + t.shift)
        const st = spring >= 1 && spring <= 3 ? spring : leafStageAt(key + t.shift - 14)
        c.copy(larchCol[st])
        if (st === 0) k = 0.62
      }
      if (rime) c.lerp(rimeCol, 0.4)
      pineMesh.setColorAt(i, c.multiplyScalar(t.shade))
      v.set(t.x, t.y + t.size * 1.6, t.z)
      sc.set(t.size * 0.8 * k, t.size * 1.1, t.size * 0.8 * k)
      pineMesh.setMatrixAt(i, m.compose(v, q, sc))
    })
    for (const mesh of [crownMesh, pineMesh]) {
      if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true // 木が 1 本も無い種類には、色の領域が無い
      mesh.instanceMatrix.needsUpdate = true
    }
  }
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
// 角の丸い箱（実寸で作って使い回す）。引き伸ばした箱だと、丸みがゆがむので
const softBoxCache = new Map()
function softBox(s, r = 0.035) {
  if (SOFT_GPU) return null
  const key = `${s.map((v) => v.toFixed(3)).join('x')}:${r}`
  if (!softBoxCache.has(key)) softBoxCache.set(key, sharedGeo(new RoundedBoxGeometry(s[0], s[1], s[2], 2, Math.min(r, Math.min(...s) * 0.42))))
  return softBoxCache.get(key)
}
// 瓦 1 枚: 下の縁の丸い、厚みのある板（幅 1・長さ 1・厚み 1。+Z が軒の側）
const ROOF_TILE_GEO = (() => {
  const s = new THREE.Shape()
  const top = (x) => 0.14 + 0.36 * Math.exp(-(((x + 0.36) / 0.12) ** 2)) - 0.05 * Math.cos((x - 0.1) * 4)
  s.moveTo(-0.5, -0.5)
  s.lineTo(0.5, -0.5)
  for (let i = 0; i <= 14; i += 1) { const x = 0.5 - i / 14; s.lineTo(x, top(x)) }
  s.closePath()
  const g = new THREE.ExtrudeGeometry(s, { depth: 1, bevelEnabled: false })
  g.translate(0, 0, -0.5)
  return g
})()
const HOUSE_TILES = [0xc4655a, 0xb45551, 0xcf7566, 0xa65058, 0xbf6a61, 0x985060, 0xc96d5e, 0xb75c52]
const RIDGE_TILE_GEO = new THREE.CylinderGeometry(0.5, 0.5, 1, 16) // 棟の丸瓦（横に倒して使う）
// 屋根の片面に載る雪: 棟から下りてきて、軒の手前で波打って終わる。下の数段の瓦は見せておく
function roofSnow(frame, len, run, seed, { reach = 0.86, thick = 1.5, inset = 0.1 } = {}) {
  const nx = Math.max(16, Math.round(len / 0.14))
  const nz = Math.max(12, Math.round(run / 0.14))
  const geo = new THREE.PlaneGeometry(2, 1, nx, nz)
  geo.rotateX(-Math.PI / 2)
  const p = geo.attributes.position
  const wave = makeNoise(`${seed}:edge`)
  const bump = makeNoise(`${seed}:bump`)
  const half = len / 2 - inset
  for (let i = 0; i < p.count; i += 1) {
    const u = p.getX(i)
    const v = 1 - (1 - (p.getZ(i) + 0.5)) ** 1.35 // 0 棟 〜 1 下の縁（縁のほうを細かく）
    const x = Math.sign(u) * (1 - (1 - Math.abs(u)) ** 1.25) * (half + (wave(9.3, v * 3) - 0.5) * 0.16)
    const end = run * Math.min(0.985, reach + (wave(x * 0.55 + 3, 1.7) - 0.5) * 0.34 + (wave(x * 1.9, 8.1) - 0.5) * 0.09)
    const z = v * end
    const down = (end - z) / 0.3
    const side = (half - Math.abs(x)) / 0.24
    const curl = (t) => Math.sqrt(Math.max(0, 1 - (1 - Math.min(1, Math.max(0, t))) ** 2))
    const body = (0.72 + 0.5 * bump(x * 0.7, z * 0.7) + 0.16 * Math.exp(-((end - z - 0.3) ** 2) / 0.12))
    const h = curl(down) * curl(side) * body
    const rim = Math.abs(Math.abs(u) - 1) < 1e-6 || v > 1 - 1e-6
    p.setXYZ(i, x, rim ? -0.7 : h, z) // いちばん外の点は瓦の下まで下ろして、すき間から空が見えないように
  }
  geo.computeVertexNormals()
  const mesh = new THREE.Mesh(geo, SNOW_CAP_MAT)
  mesh.castShadow = true
  mesh.receiveShadow = true
  const holder = new THREE.Group()
  frame.decompose(holder.position, holder.quaternion, holder.scale)
  mesh.position.y = 0.13
  holder.add(registerCap(mesh, thick, 0.5))
  return holder
}
// 向きのある所（窓台など）に載せる雪の帽子
function capAt(frame, x, y, z, w, d, seed, opts) {
  const holder = new THREE.Group()
  if (frame) frame.decompose(holder.position, holder.quaternion, holder.scale)
  const cap = snowCap(w, d, seed, opts)
  cap.position.set(x, y, z)
  holder.add(cap)
  return holder
}
// 葉の茂った丸い株（家のまわりのアジサイ）
function leafyBall(x, y, z, r, seed) {
  const g = new THREE.Group()
  g.position.set(x, y, z)
  const blob = shadowed(new THREE.Mesh(new THREE.IcosahedronGeometry(1, 3), toon(0x3f8038)))
  blob.scale.set(r[0], r[1], r[2])
  g.add(blob)
  addYuzuLeaves(g, seed, { count: 5200, tones: [0x4f9440, 0x5aa24a, 0x478838, 0x68ae55], size: 0.42, lean: 0.25, low: 0.05 })
  addTopSnow(g, [blob], seed, { height: 0.24, patch: 0.2, from: 0.1, to: 0.6, scale: 1.8 })
  return g
}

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

// 柱・梁・板をためて、1 つの形にまとめる。1 本ごとに太さ・傾き・明るさをごくわずかに変える（同じ種なら毎回同じ）
function makeTimbers(seed, color) {
  const rand = seededRandom(seed)
  const out = { position: [], normal: [], aT: [], aHalf: [], aInfo: [] }
  const push = { position: 3, normal: 3, aT: 3, aHalf: 3, aInfo: 4 }
  return {
    // s 大きさ・p 真ん中・joint 両端が継ぎ目か（座標の小さい側, 大きい側）・r 角の丸み
    add(s, p, { quat = null, frame = null, joint = [0, 0], r = 0.042, loose = 1 } = {}) {
      const long = s.indexOf(Math.max(...s))
      const size = s.map((v, i) => (i === long ? v : v * (1 + (rand() - 0.5) * 0.045 * loose)))
      const geo = new RoundedBoxGeometry(size[0], size[1], size[2], 3, Math.min(r, Math.min(...size) * 0.3))
      const wob = new THREE.Quaternion().setFromEuler(new THREE.Euler(...[0, 1, 2].map(() => (rand() - 0.5) * Math.min(0.011, 0.022 / Math.max(...s)) * loose)))
      const m = new THREE.Matrix4().compose(new THREE.Vector3(...p), (quat ? quat.clone() : new THREE.Quaternion()).multiply(wob), new THREE.Vector3(1, 1, 1))
      if (frame) m.premultiply(frame)
      const turn = new THREE.Matrix3().getNormalMatrix(m)
      const info = [rand(), 0.95 + rand() * 0.08, joint[0], joint[1]]
      const order = [long, (long + 1) % 3, (long + 2) % 3]
      const src = geo.index ? geo.toNonIndexed() : geo
      const v = new THREE.Vector3()
      for (let i = 0; i < src.attributes.position.count; i += 1) {
        v.fromBufferAttribute(src.attributes.position, i)
        const c = [v.x, v.y, v.z]
        out.aT.push(c[order[0]], c[order[1]], c[order[2]])
        out.aHalf.push(size[order[0]] / 2, size[order[1]] / 2, size[order[2]] / 2)
        out.aInfo.push(...info)
        v.applyMatrix4(m)
        out.position.push(v.x, v.y, v.z)
        v.fromBufferAttribute(src.attributes.normal, i).applyMatrix3(turn).normalize()
        out.normal.push(v.x, v.y, v.z)
      }
      if (src !== geo) src.dispose()
      geo.dispose()
    },
    build(group) {
      const geo = new THREE.BufferGeometry()
      for (const name of Object.keys(out)) geo.setAttribute(name, new THREE.Float32BufferAttribute(out[name], push[name]))
      group.add(shadowed(new THREE.Mesh(geo, timberMaterial(color))))
    },
  }
}
const TRIM_PAINT = 0xefebe4 // 枠・柱・破風板の白。壁の黄みとはっきり分ける（元デザイン）
function timberMaterial(color) {
  const key = `timber|${color}`
  if (woodCache.has(key)) return woodCache.get(key)
  const mat = softMaterial({ color, roughness: 0.6 })
  addSnowCover(mat, 0, { timber: true })
  woodCache.set(key, mat)
  return mat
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
  // 瓦は段ごとに半枚ずらし、下の縁を少し持ち上げて重なって見せる。1 枚ずつ、高さ・傾き・色を少し変える
  const tileW = 0.52
  const rows = Math.max(1, Math.round(run / 0.56))
  const rw = run / rows
  const tone = new THREE.Color()
  for (let r = 0; r < rows; r += 1) {
    const z = (r + 0.5) * rw
    for (let x0 = -len / 2 - (r % 2) * tileW * 0.5; x0 < len / 2; x0 += tileW) {
      const a = Math.max(x0, -len / 2)
      const b = Math.min(x0 + tileW, len / 2)
      if (b - a < 0.12) continue
      tone.setHex(HOUSE_TILES[Math.floor(rand() * HOUSE_TILES.length)]).multiplyScalar(0.9 + rand() * 0.2)
      const tilt = new THREE.Quaternion().setFromEuler(new THREE.Euler(-0.17 + (rand() - 0.5) * 0.03, (rand() - 0.5) * 0.02, (rand() - 0.5) * 0.02))
      batch.add(ROOF_TILE_GEO, mats.tile, [b - a - 0.012, 0.17, rw * 1.16], [(a + b) / 2, 0.19 + (rand() - 0.5) * 0.016, z + rw * 0.06], { frame, quat: tilt, color: tone.getHex() })
    }
  }
  if (mats.group) mats.group.add(roofSnow(frame, len, run, seed, mats.snow || {}))
  const ends = trim === 'both' ? [-1, 1] : trim === 'start' ? [-flip] : []
  // 破風板は瓦より低く・少し内側に置き、正面からも瓦の赤い縁が見えるようにする
  for (const e of ends) {
    if (mats.timbers) { // 破風板: 細めの板に、手前へ張り出した細い板をもう 1 段重ねて、段差の影を落とす（太さは元デザインに合わせた）
      const k = mats.slim || 1
      mats.timbers.add([0.13, 0.24 * k, run + 0.1], [e * (len / 2 - 0.06), -0.1 * k, run / 2 + 0.03], { frame, joint: [1, 0], loose: 0.5 })
      mats.timbers.add([0.16, 0.115 * k, run + 0.14], [e * (len / 2 + 0.03), 0.05, run / 2 + 0.03], { frame, joint: [1, 0], loose: 0.5 })
      continue
    }
    batch.add(UNIT_BOX, mats.trim, [0.17, 0.46, run + 0.12], [e * (len / 2 - 0.06), -0.14, run / 2 + 0.02], { frame })
    batch.add(UNIT_BOX, mats.trim, [0.1, 0.16, run + 0.14], [e * (len / 2 + 0.04), 0.03, run / 2 + 0.03], { frame })
  }
  if (mats.timbers) mats.timbers.add([len - 0.1, 0.2, 0.1], [0, -0.02, run - 0.03], { frame, loose: 0.5 }) // 軒先の白い鼻隠し
  else batch.add(UNIT_BOX, mats.trim, [len - 0.1, 0.2, 0.1], [0, -0.02, run - 0.03], { frame })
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

// 窓ガラスの素材。ガラスは透けさせず、絵（昼の色と、夜に灯る色の2枚）にして貼る。
// 透ける素材にすると AO と積雪の計算から外れ、奥のカーテンも別に重ねて描くことになるため。
// 昼は空を映した水色のガラスの奥にカーテンが見え、日が沈むと中の明かりでカーテンごと暖かく灯る。
// kind: 'curtain' はカーテン付き、'plain' はガラスだけ（扉の小窓）
const paneMatCache = new Map()
function paneMaterial(w, hh, kind = 'curtain') {
  const key = `${w.toFixed(3)}x${hh.toFixed(3)}:${kind}`
  if (paneMatCache.has(key)) return paneMatCache.get(key)
  const W = Math.max(48, Math.round(w * 150))
  const H = Math.max(48, Math.round(hh * 150))
  const draw = (night) => {
    const c = document.createElement('canvas')
    c.width = W
    c.height = H
    const g = c.getContext('2d')
    if (night) {
      const glow = g.createRadialGradient(W / 2, H * 0.55, 0, W / 2, H * 0.55, Math.hypot(W, H) * 0.6)
      glow.addColorStop(0, '#ffe9ac')
      glow.addColorStop(1, '#f6b65c')
      g.fillStyle = glow
    } else {
      const sky = g.createLinearGradient(0, 0, 0, H)
      sky.addColorStop(0, '#5f97c8')
      sky.addColorStop(0.12, '#76abd8')
      sky.addColorStop(1, '#b6d9ee')
      g.fillStyle = sky
    }
    g.fillRect(0, 0, W, H)
    if (!night) {
      // ガラスの照り返し（斜めの明るい帯を2本）
      g.fillStyle = 'rgba(255, 255, 255, 0.34)'
      for (const [a, b] of [[0.5, 0.66], [0.72, 0.78]]) {
        g.beginPath()
        g.moveTo(a * W + 0.2 * H, 0)
        g.lineTo(b * W + 0.2 * H, 0)
        g.lineTo(b * W - 0.3 * H, H)
        g.lineTo(a * W - 0.3 * H, H)
        g.closePath()
        g.fill()
      }
    }
    if (kind === 'curtain') {
      const cloth = night ? '#f2c27c' : '#fff5e0'
      const fold = night ? 'rgba(150, 88, 28, 0.45)' : 'rgba(190, 150, 100, 0.5)'
      const tie = night ? '#9a6238' : '#5b9a94'
      g.lineWidth = Math.max(1.5, H * 0.012)
      g.lineCap = 'round'
      for (const side of [0, 1]) {
        // 左のカーテンの形で描き、右は左右を返す。上は広く、房掛けで絞って、裾で少し広がる
        const X = (u) => (side ? 1 - u : u) * W
        const Y = (v) => v * H
        g.fillStyle = cloth
        g.beginPath()
        g.moveTo(X(0), Y(0))
        g.lineTo(X(0.47), Y(0))
        g.bezierCurveTo(X(0.45), Y(0.32), X(0.3), Y(0.54), X(0.13), Y(0.62))
        g.quadraticCurveTo(X(0.18), Y(0.82), X(0.21), Y(1))
        g.lineTo(X(0), Y(1))
        g.closePath()
        g.fill()
        g.strokeStyle = fold
        for (const u0 of [0.11, 0.23, 0.35]) {
          g.beginPath()
          g.moveTo(X(u0), Y(0.1))
          g.bezierCurveTo(X(u0 * 0.95), Y(0.32), X(u0 * 0.62), Y(0.5), X(0.03 + u0 * 0.2), Y(0.6))
          g.stroke()
        }
        for (const u1 of [0.06, 0.13]) {
          g.beginPath()
          g.moveTo(X(0.02 + u1 * 0.5), Y(0.66))
          g.quadraticCurveTo(X(u1 * 0.9), Y(0.82), X(u1), Y(0.98))
          g.stroke()
        }
        g.fillStyle = tie
        g.fillRect(Math.min(X(0), X(0.135)), Y(0.6), 0.135 * W, 0.042 * H)
      }
      // 上の飾り布（波形の裾）
      const scallops = Math.max(3, Math.round(w / 0.3))
      g.fillStyle = night ? '#eab368' : '#f8e9cc'
      g.beginPath()
      g.moveTo(0, 0)
      g.lineTo(W, 0)
      g.lineTo(W, H * 0.09)
      for (let i = scallops; i > 0; i -= 1) {
        const x1 = (W * i) / scallops
        const x0 = (W * (i - 1)) / scallops
        g.quadraticCurveTo((x0 + x1) / 2, H * 0.09 + Math.min(H * 0.1, (x1 - x0) * 0.45), x0, H * 0.09)
      }
      g.closePath()
      g.fill()
    }
    const tex = new THREE.CanvasTexture(c)
    tex.colorSpace = THREE.SRGBColorSpace
    return tex
  }
  const mat = softMaterial({ map: draw(false), gradientMap: TOON_GRADIENT, emissive: 0xffffff, emissiveMap: draw(true), emissiveIntensity: 0 })
  mat.roughness = 0.12
  // ガラスに空が映る（浅い角度ほど強い）。夜は中の灯りが勝つ
  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uSkyTop = WATER_SKY.top
    shader.uniforms.uSkyLow = WATER_SKY.low
    shader.fragmentShader = shader.fragmentShader.replace('#include <common>', '#include <common>\nuniform vec3 uSkyTop;\nuniform vec3 uSkyLow;')
      .replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
{
  vec3 gn = inverseTransformDirection(normal, viewMatrix);
  vec3 gv = inverseTransformDirection(normalize(vViewPosition), viewMatrix);
  vec3 gr = reflect(-gv, gn);
  float gf = 0.06 + 0.94 * pow(1.0 - max(0.0, dot(gv, gn)), 3.0);
  totalEmissiveRadiance += mix(uSkyLow, uSkyTop, smoothstep(0.0, 0.6, gr.y)) * gf * 0.7;
}`)
  }
  nightGlow(mat, 0, 1.0)
  paneMatCache.set(key, mat)
  return mat
}

// 家（2026-12-23 組み直し）: カノンの元デザインの絵を手本にする。
// 細い溝の板壁・深い軒と太い破風板・梁の端・大きな白枠の窓と灯った室内・透けた木組みのポーチ・不揃いな石積み・石の煙突・銅の樋。
// 当たり判定の箱の中心が原点で、正面（庭の側）は -Z。庭から見ると +X が左に映る
let emblemTex = null
let emblemMissing = false
let emblemMats = null
const emblemWaiting = new Set() // 絵が届くまでは、紋章を見せない（絵の無い庭で、四角い板が残らないように）
function emblemTexture() {
  if (!emblemTex) {
    emblemTex = new THREE.TextureLoader().load('/assets/emblem.png', () => { for (const g of emblemWaiting) g.visible = true; emblemWaiting.clear() }, undefined, () => { emblemMissing = true; emblemWaiting.clear(); console.warn('garden emblem load failed') })
    emblemTex.colorSpace = THREE.SRGBColorSpace
    emblemTex.anisotropy = 16
  }
  return emblemTex
}
// 直径 d の紋章の板。表は +Z。厚みは、同じ形の濃い金色の板を後ろに重ねて出す
function buildEmblem(d) {
  const g = new THREE.Group()
  const map = emblemTexture()
  const geo = new THREE.PlaneGeometry(d, d)
  if (!emblemMats) emblemMats = { face: nightGlow(softMaterial({ map, alphaTest: 0.5, roughness: 0.5, emissive: 0xffffff, emissiveMap: map }), 0.34, 0.42), edge: softMaterial({ color: 0x7a5426, map, alphaTest: 0.5, roughness: 0.6, side: THREE.DoubleSide }) }
  const { face, edge } = emblemMats
  const layers = 9
  const back = new THREE.InstancedMesh(geo, edge, layers)
  const m = new THREE.Matrix4()
  for (let i = 0; i < layers; i += 1) back.setMatrixAt(i, m.makeTranslation(0, 0, (0.06 * i) / layers))
  g.add(shadowed(back))
  const front = shadowed(new THREE.Mesh(geo, face))
  front.position.z = 0.06
  g.add(front)
  if (!emblemTex.image) {
    g.visible = false
    if (!emblemMissing) emblemWaiting.add(g)
  }
  return g
}
function houseTube(points, r, mat) {
  const curve = new THREE.CatmullRomCurve3(points.map((p) => new THREE.Vector3(...p)), false, 'catmullrom', 0.12)
  return shadowed(new THREE.Mesh(new THREE.TubeGeometry(curve, points.length * 10, r, 10), mat))
}
let houseLampMat = null
// 家はもとの寸法（壁の高さ 5.5）で組み、当たり判定の箱の大きさまでまとめて伸ばす
const houseScale = (size) => size[1] / 5.5
function buildHouse(full) {
  const K = houseScale(full)
  const size = full.map((v) => v / K)
  const group = new THREE.Group()
  group.scale.setScalar(K)
  const G = -size[1] / 2
  const HW = size[0] / 2
  const HD = size[2] / 2
  const batch = makeBatch()
  const box = (mat, s, p, o) => (SOFT_GPU ? batch.add(UNIT_BOX, mat, s, p, o) : batch.add(softBox(s), mat, [1, 1, 1], p, o))
  const ball = (mat, r, p, o) => batch.add(UNIT_BALL, mat, Array.isArray(r) ? r : [r, r, r], p, o)
  const rotZ = (a) => new THREE.Quaternion().setFromEuler(new THREE.Euler(0, 0, a))
  const rotX = (a) => new THREE.Quaternion().setFromEuler(new THREE.Euler(a, 0, 0))

  const CREAM = 0xf2d596
  const wall = houseMaterial('boards', CREAM)
  const white = toon(0xf5eee0)
  const soffit = houseMaterial('boards', 0xe6d3ab)
  const stone = houseMaterial('stone', 0xc4b19a)
  const slab = toon(0xcdb596)
  const copper = softMaterial({ color: 0x7a4835, roughness: 0.45, metalness: 0.15 })
  addSnowCover(copper)
  const bronze = softMaterial({ color: 0x5a3f2c, roughness: 0.5, metalness: 0.2 })
  const brass = softMaterial({ color: 0xb98a3a, roughness: 0.35, metalness: 0.25 })
  const leaf = toon(0x5fa64a)
  const stem = toon(0x6a9a52)
  const tint = toon(0xffffff)
  houseLampMat = houseLampMat || nightGlow(softMaterial({ color: 0xffe39a, emissive: 0xffc04a }), 0.55, 1.5)
  const lampGlass = houseLampMat

  // 白く塗った木は 1 本ずつ作る（makeTimbers）。描く力の弱い環境では、ただの箱
  const timbers = SOFT_GPU ? null : makeTimbers('house', TRIM_PAINT)
  const wood = (s, p, o) => (timbers ? timbers.add(s, p, o) : box(white, s, p, o))
  const gap = toon(0x5b4a3a, { noSnow: true }) // 継ぎ目の奥の暗がり
  // 左右の破風板が、てっぺんで突き合わさる継ぎ目。zf 屋根の端・into 家の側へ向かう向き
  const bargeSeam = (x, y, ang, zf, into, k = 1) => {
    if (!timbers) return
    box(gap, [0.016, (0.24 * k) / Math.cos(ang) - 0.03, 0.03], [x, y - (0.1 * k) / Math.cos(ang), zf + into * 0.004])
    box(gap, [0.016, (0.115 * k) / Math.cos(ang) - 0.03, 0.03], [x, y + 0.05 / Math.cos(ang), zf - into * 0.102])
  }

  const eave = size[1] // 壁の高さは、当たり判定の箱と同じ
  const tanP = 0.96 // 屋根の傾き（main.lua の HouseRoof のくさびと同じ）
  const pitch = Math.atan(tanP)
  const cosP = Math.cos(pitch)
  const sinP = Math.sin(pitch)
  const rise = HW * tanP
  const ohSide = 0.65 // つららの場所（main.lua）に合わせる
  const ohGable = 0.78 // 切妻の側の、深い軒
  const FOUND = 0.62 // 石の土台の高さ

  // 壁と、石の土台（少し外へ出す）
  const wGeo = new THREE.ExtrudeGeometry(gableShape(HW, eave, rise), { depth: HD * 2, bevelEnabled: false })
  wGeo.translate(0, G, -HD)
  group.add(shadowed(new THREE.Mesh(wGeo, wall)))
  box(stone, [HW * 2 + 0.3, FOUND, HD * 2 + 0.3], [0, G + FOUND / 2, 0])
  // 白い木: 土台の上の幅木・角の板・切妻の下の帯
  const bandZ = HD + 0.05
  const bandX = HW + 0.05
  for (const s of [-1, 1]) {
    wood([HW * 2 + 0.34, 0.1, 0.24], [0, G + FOUND + 0.03, s * (HD + 0.08)])
    wood([0.24, 0.1, HD * 2 + 0.34], [s * (HW + 0.08), G + FOUND + 0.03, 0])
    wood([HW * 2 + 0.1, 0.34, 0.1], [0, G + FOUND + 0.23, s * bandZ])
    wood([0.1, 0.34, HD * 2 + 0.1], [s * bandX, G + FOUND + 0.23, 0])
    wood([HW * 2 + 0.1, 0.32, 0.14], [0, G + eave, s * (HD + 0.06)])
    wood([0.12, 0.34, HD * 2 + 0.1], [s * (HW + 0.05), G + eave - 0.22, 0])
    for (const z of [-1, 1]) {
      wood([0.4, eave - FOUND, 0.12], [s * (HW - 0.14), G + (eave + FOUND) / 2, z * (HD + 0.05)])
      wood([0.12, eave - FOUND, 0.4], [s * (HW + 0.05), G + (eave + FOUND) / 2, z * (HD - 0.14)])
    }
  }

  // 屋根
  const roofMats = { tile: tileMaterial(), under: soffit, trim: white, group, barge: true, timbers }
  const ridgeMat = tileMaterial()
  const ridgeTiles = (x, y, z, len, r, axis, seed) => {
    const rand = seededRandom(seed)
    const n = Math.max(2, Math.round(len / 0.55))
    const step = len / n
    const dir = axis === 'x' ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 0, 1)
    const lie = new THREE.Quaternion().setFromUnitVectors(BRANCH_UP, dir)
    const tone = new THREE.Color()
    for (let i = 0; i < n; i += 1) {
      const at = -len / 2 + (i + 0.5) * step
      const rr = r * (i % 2 ? 1 : 1.13)
      tone.setHex(HOUSE_TILES[Math.floor(rand() * HOUSE_TILES.length)]).multiplyScalar(0.92 + rand() * 0.16)
      batch.add(RIDGE_TILE_GEO, ridgeMat, [rr * 2, step * 1.14, rr * 2], [axis === 'x' ? x + at : x, y, axis === 'x' ? z : z + at], { quat: lie, color: tone.getHex() })
    }
    const cap = snowCap(axis === 'x' ? len - 0.3 : r * 2.2, axis === 'x' ? r * 2.2 : len - 0.3, `${seed}:snow`, { k: 1.05, over: 0.03 })
    cap.position.set(x, y + r * 0.6, z)
    group.add(cap)
  }
  const rLen = HD * 2 + ohGable * 2
  const ridge = new THREE.Vector3(0, G + eave + rise + 0.12, 0)
  const run = (HW + ohSide) / cosP
  for (const sx of [1, -1]) addRoofSlope(batch, roofMats, { ridge, along: new THREE.Vector3(0, 0, 1), down: new THREE.Vector3(sx * cosP, -sinP, 0), len: rLen, run, seed: `roof${sx}` })
  for (const sz of [-1, 1]) bargeSeam(0, ridge.y, pitch, sz * rLen / 2, -sz)
  ridgeTiles(0, ridge.y + 0.12, 0, rLen + 0.1, 0.19, 'z', 'ridge')
  // 軒の下に見える梁の端（棟・中ほど・軒）
  for (const sz of [-1, 1]) {
    const z = sz * (HD + ohGable / 2 - 0.02)
    wood([0.28, 0.3, ohGable - 0.04], [0, ridge.y - 0.5, z])
    for (const sx of [-1, 1]) wood([0.34, 0.36, ohGable - 0.04], [sx * (HW - 0.12), G + eave - 0.02, z])
  }
  // 銅の雨樋と縦樋（丸い筒。軒から壁へ寄って、足もとで外へ曲がる）
  const gutterY = ridge.y - (HW + ohSide) * tanP - 0.14
  const gutter = (axis, len, x, y, z) => {
    const lie = new THREE.Quaternion().setFromUnitVectors(BRANCH_UP, axis === 'x' ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 0, 1))
    batch.add(RIDGE_TILE_GEO, copper, [0.24, len, 0.24], [x, y, z], { quat: lie })
  }
  for (const sx of [-1, 1]) {
    const gx = sx * (HW + ohSide + 0.08)
    gutter('z', rLen, gx, gutterY, 0)
    for (const sz of [-1, 1]) {
      const z = sz * (HD - 0.12)
      const wx = sx * (HW + 0.24)
      group.add(houseTube([[gx, gutterY - 0.05, z], [gx, gutterY - 0.3, z], [wx, gutterY - 0.72, z], [wx, gutterY - 1.0, z], [wx, G + 0.5, z], [wx, G + 0.28, z], [wx + sx * 0.2, G + 0.1, z]], 0.082, copper))
      for (const y of [gutterY - 1.1, G + 2.0, G + 0.62]) {
        const ring = shadowed(new THREE.Mesh(new THREE.CylinderGeometry(0.105, 0.105, 0.09, 12), copper))
        ring.position.set(wx, y, z)
        group.add(ring)
      }
    }
  }

  // 左（+X）の屋根窓
  const DZ = 0.35
  const D = { front: HW - 0.35, half: 1.3, bottom: G + 5.7, eave: G + 7.8 }
  const dTan = Math.tan(THREE.MathUtils.degToRad(43))
  const dRise = D.half * dTan
  const dBack = 0.4
  const dGeo = new THREE.ExtrudeGeometry(gableShape(D.half, D.eave - D.bottom, dRise), { depth: D.front - dBack, bevelEnabled: false })
  dGeo.rotateY(Math.PI / 2)
  dGeo.translate(dBack, D.bottom, DZ)
  group.add(shadowed(new THREE.Mesh(dGeo, wall)))
  {
    const dLen = D.front + 0.55 - dBack
    const cx = dBack + dLen / 2
    for (const sz of [1, -1]) {
      const down = new THREE.Vector3(0, -dRise, sz * D.half).normalize()
      addRoofSlope(batch, roofMats, { ridge: new THREE.Vector3(cx, D.eave + dRise + 0.1, DZ), along: new THREE.Vector3(-1, 0, 0), down, len: dLen, run: (D.half + 0.36) / Math.abs(down.z), trim: 'start', seed: `roofD${sz}` })
      const gy = D.eave - 0.36 * dTan - 0.06
      const gz = DZ + sz * (D.half + 0.44)
      gutter('x', dLen - 1.1, cx + 0.55, gy, gz)
      group.add(houseTube([[D.front + 0.2, gy, gz], [D.front + 0.2, gy - 0.18, gz], [D.front - 0.08, gy - 0.42, DZ + sz * (D.half + 0.12)], [D.front - 0.08, D.bottom + 0.4, DZ + sz * (D.half + 0.12)]], 0.06, copper))
      wood([0.12, D.eave - D.bottom, 0.26], [D.front + 0.02, (D.eave + D.bottom) / 2, DZ + sz * (D.half - 0.1)])
      wood([0.55, 0.26, 0.26], [D.front + 0.26, D.eave - 0.02, DZ + sz * (D.half - 0.05)])
    }
    ridgeTiles(cx, D.eave + dRise + 0.2, DZ, dLen + 0.05, 0.15, 'x', 'ridgeD')
    wood([0.55, 0.3, 0.26], [D.front + 0.26, D.eave + dRise - 0.36, DZ])
  }

  // 煙突: 石を積んだ太い煙突。上は四隅の柱で笠石を支え、すき間から煙が抜ける形
  {
    const x = 1.45
    const z = -2.35
    const top = ridge.y + 0.35
    const base = ridge.y - x * tanP - 1.0
    const w = 1.42
    box(houseMaterial('blocks', 0xcbb49a), [w, top - base, w], [x, (top + base) / 2, z])
    box(slab, [w + 0.26, 0.2, w + 0.26], [x, top - 0.36, z])
    box(slab, [w + 0.14, 0.12, w + 0.14], [x, top + 0.04, z])
    for (const sx of [-1, 1]) for (const sz of [-1, 1]) box(slab, [0.26, 0.34, 0.26], [x + sx * (w / 2 - 0.12), top + 0.26, z + sz * (w / 2 - 0.12)])
    box(toon(0x4a3d35, { noSnow: true }), [w - 0.4, 0.3, w - 0.4], [x, top + 0.2, z])
    box(slab, [w + 0.3, 0.17, w + 0.3], [x, top + 0.5, z])
    group.add(capAt(null, x, top + 0.57, z, w + 0.26, w + 0.26, 'chimney', { k: 1.2, over: 0.03 }))
  }

  // 窓: 太い白枠・笠木・受けのある窓台。ガラスの奥は灯った室内（カーテンと鉢植え）
  const addWindow = (x, y, z, yaw, w, hh, { cols = 2, rows = 2, seed = `win:${x}:${z}` } = {}) => {
    const frame = new THREE.Matrix4().makeRotationY(yaw).setPosition(x, y, z)
    const o = { frame }
    box(roomPane(w, hh, cols, seed), [w, hh, 0.02], [0, 0, 0.03], o)
    const sash = 0.1
    for (const sx of [-1, 1]) wood([sash, hh, 0.1], [sx * (w - sash) / 2, 0, 0.08], o)
    for (const sy of [-1, 1]) wood([w, sash, 0.1], [0, sy * (hh - sash) / 2, 0.08], o)
    for (let i = 1; i < cols; i += 1) wood([0.12, hh, 0.1], [-w / 2 + (w * i) / cols, 0, 0.08], o)
    for (let j = 1; j < rows; j += 1) wood([w, 0.055, 0.07], [0, -hh / 2 + (hh * j) / rows, 0.075], o)
    const cw = 0.26
    for (const sx of [-1, 1]) wood([cw, hh + 0.05, 0.2], [sx * (w + cw) / 2, 0, 0.1], o)
    wood([w + cw * 2 + 0.1, 0.32, 0.22], [0, hh / 2 + 0.16, 0.11], o)
    wood([w + cw * 2 + 0.3, 0.1, 0.34], [0, hh / 2 + 0.36, 0.16], o)
    wood([w + cw * 2 + 0.3, 0.14, 0.4], [0, -hh / 2 - 0.06, 0.18], o)
    wood([w + cw * 2, 0.16, 0.18], [0, -hh / 2 - 0.2, 0.09], o)
    for (const sx of [-1, 1]) wood([0.17, 0.26, 0.26], [sx * (w / 2 + cw * 0.55), -hh / 2 - 0.25, 0.13], o)
    group.add(capAt(frame, 0, hh / 2 + 0.4, 0.17, w + cw * 2 + 0.24, 0.3, `${seed}:lintel`, { k: 0.6, over: 0.02 }))
    group.add(capAt(frame, 0, -hh / 2 + 0.0, 0.27, w + cw * 2 + 0.2, 0.2, `${seed}:sill`, { k: 0.6, over: 0.02 }))
  }
  const front = Math.PI
  addWindow(0, G + 6.6, -HD, front, 2.2, 1.4, { cols: 3 })
  addWindow(-2.62, G + 3.0, -HD, front, 1.85, 2.2)
  for (const z of [-2.55, 2.1]) addWindow(HW, G + 2.95, z, Math.PI / 2, 2.0, 2.15)
  addWindow(D.front, G + 6.98, DZ, Math.PI / 2, 1.3, 1.3)
  for (const z of [-2.55, 2.1]) addWindow(-HW, G + 2.95, z, -Math.PI / 2, 2.0, 2.15)
  addWindow(0, G + 6.9, HD, 0, 1.7, 1.6)
  addWindow(-2.2, G + 2.95, HD, 0, 1.8, 2.1)
  addWindow(2.2, G + 2.95, HD, 0, 1.8, 2.1)

  // 三日月と柚子の紋章: 絵（assets/emblem.png）の形に抜いた、薄い板。立体の月や玉にはしない（2026-12-23 カノン「正しくは平面」）
  const emblem = buildEmblem(1.1)
  emblem.position.set(0, G + 8.6, -HD - 0.03)
  emblem.rotation.y = Math.PI
  group.add(emblem)

  // ---- ポーチ（場所は main.lua の飛び石と合わせてある）----
  const PX = HW - 2.35
  const DX = PX - 0.3
  const deckTop = G + 0.55
  const pz1 = -HD - 1.75
  const deckD = -pz1 - HD
  const postHalf = 1.72
  const postZ = pz1 + 0.34
  const pHalf = 2.05
  const pEave = G + 4.2
  const pAng = THREE.MathUtils.degToRad(38)
  const pRise = pHalf * Math.tan(pAng)
  // 石の床と段: 不揃いな石積みに、平たい踏み石を載せる
  const step = (halfW, z0, z1, top) => {
    box(stone, [halfW * 2, top - 0.1, z0 - z1 - 0.04], [PX, G + (top - 0.1) / 2, (z0 + z1) / 2 + 0.02])
    const n = Math.max(3, Math.round(halfW * 1.6))
    const w = (halfW * 2 + 0.08) / n
    for (let i = 0; i < n; i += 1) {
      const tone = [0xd2bb9c, 0xc6ae90, 0xdac5a8, 0xbea78a][(i * 3 + Math.round(top * 20)) % 4]
      box(tint, [w - 0.02, 0.12, z0 - z1 + 0.06], [PX - halfW - 0.04 + (i + 0.5) * w, G + top - 0.06, (z0 + z1) / 2 - 0.02], { color: tone })
    }
  }
  step(2.15, -HD, pz1, 0.55)
  step(2.15, pz1, pz1 - 0.55, 0.37)
  step(2.25, pz1 - 0.55, pz1 - 1.1, 0.19)
  for (const sx of [-1, 1]) {
    group.add(capAt(null, PX + sx * 1.6, G + 0.36, pz1 - 0.3, 0.85, 0.46, `step1${sx}`, { k: 0.8, over: 0 }))
    group.add(capAt(null, PX + sx * 1.62, G + 0.18, pz1 - 0.84, 0.95, 0.44, `step2${sx}`, { k: 0.8, over: 0 }))
  }
  // 太い柱・台座・頬杖・梁（三角の中は板で塞がず、木組みを透かす）。木材は 1 本ずつ作る（makeTimbers）
  const beamY = pEave - 0.12
  for (const sx of [-1, 1]) {
    const px = PX + sx * postHalf
    // 台座（箱と、上に載せた薄い板）→ 柱 → 受けの板 → 梁。重なる所は 0.02 ほど離し、奥の暗がりを見せる
    const shaft0 = deckTop + 0.45
    const shaft1 = beamY - 0.31
    box(gap, [0.3, pEave - deckTop, 0.3], [px, (pEave + deckTop) / 2 - 0.05, postZ])
    wood([0.52, 0.36, 0.52], [px, deckTop + 0.18, postZ], { loose: 0.5 })
    wood([0.45, 0.055, 0.45], [px, deckTop + 0.405, postZ], { loose: 0.5, r: 0.018 })
    wood([0.36, shaft1 - shaft0, 0.36], [px, (shaft0 + shaft1) / 2, postZ], { joint: [1, 1], loose: 0.6 })
    wood([0.45, 0.1, 0.45], [px, beamY - 0.24, postZ], { loose: 0.5, r: 0.02 })
    wood([0.3, beamY - 0.18 - deckTop, 0.14], [px, (beamY - 0.18 + deckTop) / 2, -HD - 0.08], { joint: [0, 1] })
    wood([0.26, 0.3, deckD - 0.52], [px, beamY, -HD - (deckD - 0.52) / 2], { joint: [1, 1] })
    wood([0.24, 0.26, 0.3], [px, beamY, postZ - 0.31], { joint: [0, 1], loose: 0.5 }) // 正面の梁から突き出た梁の先
    // 頬杖: 正面の梁へ・横の梁へ
    wood([0.2, 1.15, 0.2], [px - sx * 0.46, beamY - 0.52, postZ], { quat: rotZ(sx * Math.PI / 4), joint: [1, 1] })
    wood([0.2, 1.1, 0.2], [px, beamY - 0.52, postZ + 0.44], { quat: rotX(Math.PI / 4), joint: [1, 1] })
  }
  wood([postHalf * 2 + 0.7, 0.34, 0.32], [PX, beamY, postZ], { loose: 0.5 })
  const pLen = deckD + 0.62
  const pCz = -HD - pLen / 2
  const pRidge = new THREE.Vector3(PX, pEave + pRise + 0.12, pCz)
  for (const sx of [1, -1]) {
    addRoofSlope(batch, { ...roofMats, slim: 0.85 }, { ridge: pRidge, along: new THREE.Vector3(0, 0, 1), down: new THREE.Vector3(sx * Math.cos(pAng), -Math.sin(pAng), 0), len: pLen, run: (pHalf + 0.34) / Math.cos(pAng), trim: 'start', seed: `roofP${sx}` })
    gutter('z', pLen, PX + sx * (pHalf + 0.42), pEave - 0.34 * Math.tan(pAng) - 0.04, pCz)
  }
  bargeSeam(PX, pRidge.y, pAng, pCz - pLen / 2, 1, 0.85)
  ridgeTiles(PX, pRidge.y + 0.12, pCz, pLen + 0.05, 0.16, 'z', 'ridgeP')
  wood([0.24, pRise - 0.12, 0.2], [PX, pEave + pRise / 2 + 0.01, postZ], { joint: [1, 1], loose: 0.6 }) // 束
  for (const sx of [-1, 1]) {
    // 束から斜めに上がる方杖と、屋根の裏の登り梁
    wood([0.17, 1.12, 0.16], [PX + sx * 0.5, pEave + 0.42, postZ], { quat: rotZ(-sx * 0.95), joint: [1, 1] })
    const slope = pHalf / Math.cos(pAng)
    wood([slope - 0.1, 0.2, 0.22], [PX + sx * (pHalf / 2 + 0.03), pEave + pRise / 2 - 0.12, postZ], { quat: rotZ(-sx * pAng), joint: sx > 0 ? [1, 0] : [0, 1], loose: 0.6 })
  }

  // 扉: 青緑。上は灯りの透ける 6 つの小窓、下は 2 枚の鏡板
  const dw = 1.5
  const dh = 3.15
  const fo = { frame: new THREE.Matrix4().makeRotationY(front).setPosition(DX, deckTop, -HD) }
  const teal = houseMaterial('grain', 0x4f9a93)
  const tealDark = houseMaterial('grain', 0x3d7f79)
  box(tealDark, [dw, dh, 0.08], [0, dh / 2, 0.06], fo)
  box(roomPane(dw * 0.72, dh * 0.34, 0, 'door'), [dw * 0.72, dh * 0.34, 0.02], [0, dh * 0.76, 0.105], fo)
  for (const sx of [-1, 1]) box(teal, [0.2, dh, 0.1], [sx * (dw / 2 - 0.1), dh / 2, 0.13], fo)
  for (const [y, h] of [[0.12, 0.24], [dh * 0.47, 0.42], [dh * 0.965, 0.21]]) box(teal, [dw, h, 0.1], [0, y, 0.13], fo)
  box(teal, [0.14, dh * 0.42, 0.1], [0, dh * 0.25, 0.13], fo)
  for (const sx of [-1, 1]) box(teal, [dw * 0.24, dh * 0.24, 0.05], [sx * dw * 0.205, dh * 0.24, 0.12], fo)
  box(teal, [0.06, dh * 0.34, 0.07], [0, dh * 0.76, 0.13], fo)
  for (const k of [1, 2]) box(teal, [dw * 0.72, 0.05, 0.07], [0, dh * 0.59 + (dh * 0.34 * k) / 3, 0.13], fo)
  for (const sx of [-1, 1]) wood([0.24, dh, 0.2], [sx * (dw / 2 + 0.13), dh / 2, 0.1], { ...fo, joint: [0, 1], loose: 0.4 })
  wood([dw + 0.62, 0.28, 0.22], [0, dh + 0.16, 0.11], { ...fo, loose: 0.4 })
  wood([dw + 0.76, 0.08, 0.3], [0, dh + 0.35, 0.14], { ...fo, loose: 0.4, r: 0.018 })
  // 取っ手（庭から見て左）と、反対側の小さな錠
  box(brass, [0.09, 0.42, 0.03], [-dw * 0.41, dh * 0.4, 0.19], fo)
  box(brass, [0.24, 0.05, 0.05], [-dw * 0.41 + 0.08, dh * 0.42, 0.25], fo)
  ball(brass, 0.045, [-dw * 0.41, dh * 0.49, 0.2], fo)
  box(brass, [0.06, 0.14, 0.03], [dw * 0.43, dh * 0.45, 0.19], fo)
  // リース: 緑の葉に、柚子色と橙の実
  const wreathY = deckTop + dh * 0.53
  {
    const rand = seededRandom('wreath')
    const ring = shadowed(new THREE.Mesh(new THREE.TorusGeometry(0.31, 0.075, 10, 30), toon(0x4c7a2e)))
    ring.position.set(DX, wreathY, -HD - 0.27)
    group.add(ring)
    const zAxis = new THREE.Vector3(0, 0, 1)
    const greens = [0x6f9f35, 0x86b341, 0x5c8a30, 0x9cc04e]
    const leafMat = toon(0xffffff, { side: THREE.DoubleSide })
    for (let i = 0; i < 190; i += 1) {
      const a = rand() * Math.PI * 2
      const r = 0.31 + (rand() - 0.5) * 0.17
      const q = new THREE.Quaternion().setFromAxisAngle(zAxis, a + Math.PI / 2 + (rand() - 0.5) * 1.6)
      q.multiply(new THREE.Quaternion().setFromEuler(new THREE.Euler((rand() - 0.5) * 1.1, (rand() - 0.5) * 1.1, 0)))
      const s = 0.13 + rand() * 0.07
      batch.add(YUZU_LEAF_GEO, leafMat, [s, s, s], [DX + Math.cos(a) * r, wreathY + Math.sin(a) * r, -HD - 0.3 - rand() * 0.08], { quat: q, color: greens[Math.floor(rand() * greens.length)] })
    }
    for (let i = 0; i < 9; i += 1) {
      const a = (i / 9) * Math.PI * 2 + rand() * 0.4
      ball(tint, 0.032 + rand() * 0.014, [DX + Math.cos(a) * 0.31, wreathY + Math.sin(a) * 0.31, -HD - 0.39], { color: i % 2 ? 0xf0b428 : 0xdc7a2a })
    }
  }
  // 壁のランタン（庭から見て扉の左）: 曲がった腕に下がる、先すぼまりの大きな灯り
  {
    const x = DX + 1.24
    const y = deckTop + 2.15
    const z = -HD - 0.36
    box(bronze, [0.16, 0.34, 0.05], [x, y + 0.42, -HD - 0.04])
    group.add(houseTube([[x, y + 0.36, -HD - 0.05], [x, y + 0.5, -HD - 0.16], [x, y + 0.6, z + 0.04], [x, y + 0.5, z]], 0.028, bronze))
    const part = (geo, mat, dy) => { const m = shadowed(new THREE.Mesh(geo, mat)); m.position.set(x, y + dy, z); group.add(m); return m }
    part(new THREE.CylinderGeometry(0.19, 0.12, 0.42, 6), lampGlass, 0.06).castShadow = false
    part(new THREE.ConeGeometry(0.27, 0.2, 6), bronze, 0.36)
    part(new THREE.CylinderGeometry(0.205, 0.205, 0.04, 6), bronze, 0.27)
    part(new THREE.CylinderGeometry(0.15, 0.09, 0.07, 6), bronze, -0.18)
    part(new THREE.SphereGeometry(0.035, 10, 8), bronze, -0.24)
    for (let i = 0; i < 6; i += 1) {
      const a = (i / 6) * Math.PI * 2 + Math.PI / 6
      group.add(houseTube([[x + Math.sin(a) * 0.195, y + 0.27, z + Math.cos(a) * 0.195], [x + Math.sin(a) * 0.125, y - 0.15, z + Math.cos(a) * 0.125]], 0.013, bronze))
    }
    nightLamp(group, x, y, z - 0.5).userData.dayShare = 0.4 // 昼も灯っている（元デザイン）
  }

  // 壁ぎわのラベンダーとアジサイ（庭に置いてきた、カノンの前の絵の植えこみ）
  const lavender = (x, z, seed, s = 1, baseY = G) => {
    const rand = seededRandom(seed)
    ball(leaf, [0.42 * s, 0.22 * s, 0.42 * s], [x, baseY + 0.12 * s, z])
    const up = new THREE.Vector3()
    for (let i = 0; i < 16; i += 1) {
      const a = rand() * Math.PI * 2
      const r = rand() * 0.32 * s
      const lean = new THREE.Quaternion().setFromEuler(new THREE.Euler((rand() - 0.5) * 0.6, 0, (rand() - 0.5) * 0.6))
      const hgt = (0.5 + rand() * 0.35) * s
      const px = x + Math.cos(a) * r
      const pz = z + Math.sin(a) * r
      up.set(0, 1, 0).applyQuaternion(lean)
      box(stem, [0.03, hgt, 0.03], [px + up.x * hgt / 2, baseY + up.y * hgt / 2, pz + up.z * hgt / 2], { quat: lean, tag: 'flower' })
      const color = LAVENDER_COLORS[Math.floor(rand() * LAVENDER_COLORS.length)]
      for (let k = 0; k < 4; k += 1) ball(tint, (0.062 - k * 0.01) * s, [px + up.x * (hgt + k * 0.075 * s), baseY + up.y * (hgt + k * 0.075 * s), pz + up.z * (hgt + k * 0.075 * s)], { color, tag: 'flower' })
    }
  }
  const hydrangea = (x, z, seed, s = 1, baseY = G) => {
    const rand = seededRandom(seed)
    const cy = baseY + 0.45 * s
    group.add(leafyBall(x, cy, z, [0.6 * s, 0.5 * s, 0.6 * s], `${seed}:leafy`))
    for (let i = 0; i < 9; i += 1) {
      const a = rand() * Math.PI * 2
      const el = 0.3 + rand() * 0.9
      const c = [x + Math.cos(el) * Math.cos(a) * 0.52 * s, cy + Math.sin(el) * 0.45 * s, z + Math.cos(el) * Math.sin(a) * 0.52 * s]
      const color = HYDRANGEA_COLORS[i % HYDRANGEA_COLORS.length]
      for (let k = 0; k < 22; k += 1) { // 小花を寄せた、まるい花の房
        const y = 1 - (k + 0.5) / 22 * 1.7
        const rr = Math.sqrt(Math.max(0, 1 - y * y))
        const t = k * 2.4
        ball(tint, 0.05 * s, [c[0] + Math.cos(t) * rr * 0.17 * s, c[1] + y * 0.15 * s, c[2] + Math.sin(t) * rr * 0.17 * s], { color, tag: 'flower' })
      }
    }
  }
  lavender(-1.35, -HD - 0.6, 'lav4', 0.9)
  lavender(-2.6, -HD - 0.6, 'lav5')
  lavender(-3.8, -HD - 0.55, 'lav6', 0.9)
  hydrangea(-HW - 0.2, -HD - 0.75, 'hyd3')
  hydrangea(HW + 0.85, -HD + 0.5, 'hyd1', 0.85)
  lavender(HW + 0.7, -2.5, 'lav1', 0.9)
  lavender(HW + 0.7, -0.1, 'lav2')
  lavender(HW + 0.7, 2.4, 'lav3', 0.9)
  hydrangea(HW + 0.85, HD - 0.6, 'hyd2', 0.85)

  nightLamp(group, -2.62, G + 2.3, -HD - 1.5, 5, 7)
  nightLamp(group, PX, pEave - 0.1, pz1 - 1.3, 3, 4.5)
  if (timbers) timbers.build(group)
  batch.build(group)
  // 灯りの届く距離と強さは、入れ物の大きさでは伸びないので、同じ見え方になるよう合わせる
  group.traverse((o) => { if (o.isLight) { o.distance *= K; o.userData.nightIntensity *= K ** o.decay } })
  const whole = new THREE.Group()
  whole.add(group)
  return whole
}

// 看板「Crescent Grove」の板の絵（両面同じ）
let signTex = null
function makeSignTexture() {
  if (!signTex) signTex = paintSignTexture()
  return signTex
}
function paintSignTexture() {
  const c = document.createElement('canvas')
  c.width = 1024
  c.height = 768
  const g = c.getContext('2d')
  g.scale(2, 2)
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
  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  tex.anisotropy = 8
  const mark = new Image()
  mark.onload = () => { g.drawImage(mark, 256 - 64, 30, 128, 128); tex.needsUpdate = true }
  mark.src = '/assets/emblem.png'
  const logo = new Image()
  logo.onload = () => {
    const w = 372
    const h = (w * logo.height) / logo.width
    const tint = (color, dy) => {
      const k = document.createElement('canvas')
      k.width = logo.width
      k.height = logo.height
      const q = k.getContext('2d')
      q.drawImage(logo, 0, 0)
      q.globalCompositeOperation = 'source-in'
      q.fillStyle = color
      q.fillRect(0, 0, k.width, k.height)
      g.drawImage(k, 256 - w / 2, 180 + dy, w, h)
    }
    tint('rgba(255, 232, 190, 0.55)', 1.6) // 彫った下の縁に当たる光
    tint('#4a2f1a', 0)
    tex.needsUpdate = true
  }
  logo.onerror = () => { // ロゴの絵が無い庭: ふつうの字で書く
    g.fillStyle = '#4a2f1a'
    g.textAlign = 'center'
    g.font = 'bold 72px Georgia, "Times New Roman", serif'
    g.fillText('Crescent', 256, 252)
    g.fillText('Grove', 256, 332)
    tex.needsUpdate = true
  }
  logo.src = '/assets/logo_sign.png'
  return tex
}

// 看板: 柱から腕を出して、鎖で板を下げる。腕の先に小さなランタン。当たり判定は柱だけ
// 庭園灯: 石の台に細い柱。曲がった腕（+X の側）の先に、玄関のランタンと同じ形の灯りが下がる。当たり判定は台の太さの柱（size）
function buildGardenLamp(size) {
  const outer = new THREE.Group()
  const group = new THREE.Group() // 高さ 6.11 で作って、当たり判定の高さに合わせて縮める
  group.scale.setScalar(size[1] / 6.11)
  group.position.y = -size[1] / 2
  outer.add(group)
  const bronze = softMaterial({ color: 0x6b4c36, roughness: 0.5, metalness: 0 })
  const stone = toon(0xa39a8c)
  const put = (geo, mat, x, y, z = 0, cast = true) => { const m = shadowed(new THREE.Mesh(geo, mat), cast); m.position.set(x, y, z); group.add(m); return m }
  const H = 6.0
  put(new RoundedBoxGeometry(0.86, 0.5, 0.86, 3, 0.08), stone, 0, 0.25)
  put(new RoundedBoxGeometry(0.62, 0.22, 0.62, 3, 0.06), stone, 0, 0.6)
  put(new THREE.CylinderGeometry(0.17, 0.21, 0.34, 12), bronze, 0, 0.86)
  put(new THREE.CylinderGeometry(0.085, 0.125, H - 1.0, 12), bronze, 0, 1.0 + (H - 1.0) / 2)
  put(new THREE.CylinderGeometry(0.15, 0.15, 0.07, 12), bronze, 0, 1.06)
  put(new THREE.CylinderGeometry(0.135, 0.135, 0.07, 12), bronze, 0, H - 1.05)
  put(new THREE.SphereGeometry(0.13, 14, 10), bronze, 0, H + 0.08)
  // 腕（+x へ）と、下から支える巻き
  const lx = 1.05
  const bend = (points, r) => { // なめらかに曲がる管（houseTube は角ばる）
    const curve = new THREE.CatmullRomCurve3(points.map(([x, y]) => new THREE.Vector3(x, y, 0)), false, 'centripetal')
    group.add(shadowed(new THREE.Mesh(new THREE.TubeGeometry(curve, 48, r, 10), bronze)))
  }
  bend([[0, H - 0.55], [0.16, H - 0.18], [0.5, H + 0.08], [0.86, H + 0.04], [lx, H - 0.18], [lx, H - 0.36]], 0.05)
  bend([[0.05, H - 1.02], [0.3, H - 0.9], [0.5, H - 0.66], [0.52, H - 0.42], [0.38, H - 0.3], [0.26, H - 0.4], [0.32, H - 0.52]], 0.032)
  put(new THREE.SphereGeometry(0.055, 12, 10), bronze, 0.32, H - 0.52)
  // ランタン（玄関の物の 1.5 倍）
  const k = 1.5, y = H - 0.95
  houseLampMat = houseLampMat || nightGlow(softMaterial({ color: 0xffe39a, emissive: 0xffc04a }), 0.55, 1.5)
  put(new THREE.CylinderGeometry(0.19 * k, 0.12 * k, 0.42 * k, 6), houseLampMat, lx, y + 0.06 * k, 0, false)
  put(new THREE.ConeGeometry(0.27 * k, 0.2 * k, 6), bronze, lx, y + 0.36 * k)
  put(new THREE.CylinderGeometry(0.205 * k, 0.205 * k, 0.04 * k, 6), bronze, lx, y + 0.27 * k)
  put(new THREE.CylinderGeometry(0.15 * k, 0.09 * k, 0.07 * k, 6), bronze, lx, y - 0.18 * k)
  put(new THREE.SphereGeometry(0.035 * k, 10, 8), bronze, lx, y - 0.24 * k)
  for (let i = 0; i < 6; i += 1) {
    const a = (i / 6) * Math.PI * 2 + Math.PI / 6
    group.add(houseTube([[lx + Math.sin(a) * 0.195 * k, y + 0.27 * k, Math.cos(a) * 0.195 * k], [lx + Math.sin(a) * 0.125 * k, y - 0.15 * k, Math.cos(a) * 0.125 * k]], 0.013 * k, bronze))
  }
  // 雪
  const cap = (w, x, yy, seed, o) => { const s = snowCap(w, w, seed, o); s.position.set(x, yy, 0); group.add(s) }
  cap(0.86, 0, 0.49, 'glamp:base', { k: 0.8, over: 0.04 })
  // ランタンの三角屋根の雪: 平らな帽子では浮くので、屋根の面（六角）に沿わせ、縁へ向かって薄くする
  {
    const roofR = 0.27 * k; const roofH = 0.2 * k; const rim = roofR * 0.9
    const N = 10
    const line = Array.from({ length: N + 1 }, (_, i) => new THREE.Vector2(rim * (1 - i / N), 0))
    const geo = new THREE.LatheGeometry(line, 6)
    const p = geo.attributes.position
    const reach = Array.from({ length: p.count }, (_, i) => Math.hypot(p.getX(i), p.getZ(i)))
    const snow = shadowed(new THREE.Mesh(geo, SNOW_CAP_MAT))
    snow.position.set(lx, y + 0.26 * k, 0) // 屋根の下の端
    const put2 = (units) => {
      snow.visible = units > 0.09 // ほかの雪の帽子（registerCap）と同じ
      if (!snow.visible) return
      const t = Math.min(0.16, 0.03 + units * 0.3)
      for (let i = 0; i < p.count; i += 1) p.setY(i, roofH * (1 - reach[i] / roofR) + t * Math.sqrt(Math.max(0, 1 - (reach[i] / rim) ** 2)) - (reach[i] > rim * 0.99 ? 0.01 : 0))
      p.needsUpdate = true
      geo.computeVertexNormals()
    }
    snow.userData.snowCap = put2
    SNOW_PIECES.add(put2)
    put2(SNOW_UNITS.value)
    group.add(snow)
  }
  nightLamp(group, lx, y - 0.25, 0, 16, 18)
  return outer
}

function buildSign(size) {
  const group = new THREE.Group()
  const h = size[1]
  const post = woodMaterial(0x7b5a3d, 'y')
  const beam = woodMaterial(0x7b5a3d, 'x')
  const iron = toon(0x3a3532)
  const armY = h / 2 - 0.1
  const pole = shadowed(new THREE.Mesh(new RoundedBoxGeometry(0.34, h + 0.15, 0.34, 2, 0.05), post))
  pole.position.y = 0.075
  group.add(pole)
  const arm = shadowed(new THREE.Mesh(new RoundedBoxGeometry(2.3, 0.2, 0.2, 2, 0.04), beam))
  arm.position.set(-1.05, armY, 0)
  group.add(arm)
  const armSnow = snowCap(2.2, 0.2, 'sign:arm', { k: 0.8, over: 0.03 })
  armSnow.position.set(-1.05, armY + 0.09, 0)
  const poleSnow = snowCap(0.36, 0.36, 'sign:pole', { k: 1, over: 0.04 })
  poleSnow.position.set(0, h / 2 + 0.14, 0)
  const boardSnow = snowCap(1.8, 0.16, 'sign:board', { k: 0.5, over: 0.02 })
  boardSnow.position.set(-1.05, armY - 0.4, 0)
  group.add(armSnow, poleSnow, boardSnow)
  const brace = shadowed(new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.38, 0.1), post))
  brace.position.set(-0.27, armY - 0.2, 0)
  brace.rotation.z = Math.PI / 4
  group.add(brace)
  const face = toon(0xffffff, { map: makeSignTexture() })
  const side = toon(0xa87a4c)
  const board = shadowed(new THREE.Mesh(new RoundedBoxGeometry(1.75, 1.3, 0.12, 2, 0.03), [side, side, side, side, face, face]))
  const boardY = armY - 0.1 - 0.3 - 0.65
  board.position.set(-1.05, boardY, 0)
  group.add(board)
  for (const dx of [-0.65, 0.65]) {
    for (let i = 0; i < 4; i += 1) { // 鎖の輪
      const ring = new THREE.Mesh(new THREE.TorusGeometry(0.045, 0.013, 6, 12), iron)
      ring.scale.y = 1.3
      ring.position.set(-1.05 + dx, armY - 0.14 - i * 0.085, 0)
      ring.rotation.y = i % 2 ? Math.PI / 2 : 0
      group.add(ring)
    }
  }
  // 腕の先に下がる小さなランタン（玄関のランタンと同じ形）
  {
    const x = -2.08
    const y = armY - 0.48
    houseLampMat = houseLampMat || nightGlow(softMaterial({ color: 0xffe39a, emissive: 0xffc04a }), 0.55, 1.5)
    const part = (geo, mat, dy) => { const m = shadowed(new THREE.Mesh(geo, mat)); m.position.set(x, y + dy, 0); group.add(m); return m }
    part(new THREE.CylinderGeometry(0.105, 0.07, 0.24, 6), houseLampMat, 0).castShadow = false
    part(new THREE.CylinderGeometry(0.115, 0.115, 0.025, 6), iron, 0.125)
    part(new THREE.ConeGeometry(0.155, 0.12, 6), iron, 0.195)
    part(new THREE.CylinderGeometry(0.085, 0.055, 0.045, 6), iron, -0.135)
    part(new THREE.SphereGeometry(0.02, 8, 6), iron, -0.17)
    for (let i = 0; i < 6; i += 1) {
      const t = (i / 6) * Math.PI * 2 + Math.PI / 6
      group.add(houseTube([[x + Math.sin(t) * 0.11, y + 0.12, Math.cos(t) * 0.11], [x + Math.sin(t) * 0.074, y - 0.12, Math.cos(t) * 0.074]], 0.009, iron))
    }
    group.add(houseTube([[x, armY - 0.08, 0], [x, y + 0.25, 0]], 0.012, iron))
  }
  nightLamp(group, -2.05, armY - 0.75, 0, 2.5, 7)
  for (const sz of [-1, 1]) nightLamp(group, -1.5, armY - 0.45, sz * 1.1, 1.6, 3.2)
  return group
}

// ---- 寄って見る物の形と塗り（2026-12-23）: 花びら・葉・種・土・柚子の皮 ----
// いくつかの形を 1 つにまとめる（花ひとつ・株ひとつを、1 回で描くため）
function mergeParts(parts) {
  const pos = []; const nrm = []; const uvs = []; const index = []
  const v = new THREE.Vector3(); const nm = new THREE.Matrix3()
  for (const [geo, m] of parts) {
    const base = pos.length / 3
    const p = geo.attributes.position; const n = geo.attributes.normal; const u = geo.attributes.uv
    nm.getNormalMatrix(m)
    for (let i = 0; i < p.count; i += 1) {
      v.fromBufferAttribute(p, i).applyMatrix4(m); pos.push(v.x, v.y, v.z)
      v.fromBufferAttribute(n, i).applyMatrix3(nm).normalize(); nrm.push(v.x, v.y, v.z)
      uvs.push(u ? u.getX(i) : 0, u ? u.getY(i) : 0)
    }
    const at = geo.index
    const count = at ? at.count : p.count
    for (let i = 0; i < count; i += 1) index.push(base + (at ? at.getX(i) : i))
  }
  const out = new THREE.BufferGeometry()
  out.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  out.setAttribute('normal', new THREE.Float32BufferAttribute(nrm, 3))
  out.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2))
  out.setIndex(index)
  return out
}
const placeM = (x, y, z, rx = 0, ry = 0, rz = 0, s = 1) => new THREE.Matrix4().compose(
  new THREE.Vector3(x, y, z), new THREE.Quaternion().setFromEuler(new THREE.Euler(rx, ry, rz, 'YXZ')),
  Array.isArray(s) ? new THREE.Vector3(...s) : new THREE.Vector3(s, s, s))
// 薄い板の形（裏と表の 2 枚）。at(s, t) は幅 s = -1〜1・長さ t = 0〜1 の点
function sheetGeo(at, ns, nt) {
  const pos = []; const uvs = []; const index = []
  for (let j = 0; j <= nt; j += 1) for (let i = 0; i <= ns; i += 1) {
    const s = (i / ns) * 2 - 1
    pos.push(...at(s, j / nt)); uvs.push((s + 1) / 2, j / nt)
  }
  for (let j = 0; j < nt; j += 1) for (let i = 0; i < ns; i += 1) {
    const a = j * (ns + 1) + i
    index.push(a, a + 1, a + ns + 1, a + 1, a + ns + 2, a + ns + 1)
  }
  const top = new THREE.BufferGeometry()
  top.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  top.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2))
  top.setIndex(index)
  top.computeVertexNormals()
  const under = top.clone()
  const flip = []
  for (let i = 0; i < index.length; i += 3) flip.push(index[i], index[i + 2], index[i + 1])
  under.setIndex(flip)
  under.computeVertexNormals()
  const p = under.attributes.position; const n = under.attributes.normal
  for (let i = 0; i < p.count; i += 1) p.setXYZ(i, p.getX(i) + n.getX(i) * 0.002, p.getY(i) + n.getY(i) * 0.002, p.getZ(i) + n.getZ(i) * 0.002)
  return mergeParts([[top, new THREE.Matrix4()], [under, new THREE.Matrix4()]])
}
// 花びら・葉: 根もとが原点、先が +X、表が +Y。tip: round 丸い・teeth 先が 3 つに割れる・point とがる
function petalGeo({ len, width, tip = 'round', curl = 0.2, rise = 0.1, droop = 0.2, fold = 0, ns = 6, nt = 7 }) {
  return sheetGeo((s, t) => {
    let half
    let reach = 1
    if (tip === 'point') half = Math.sin(Math.PI * Math.min(1, t * 0.93 + 0.07) ** 0.8) ** 0.8
    else {
      half = Math.min(1, ((t + 0.06) / 0.66)) ** 0.75 * Math.sqrt(Math.max(0, 1 - (Math.max(0, t - 0.7) / 0.3) ** 2 * (tip === 'teeth' ? 0.5 : 0.86)))
      reach = tip === 'teeth' ? 1 - 0.12 * Math.abs(Math.sin(s * Math.PI * 1.5)) * t ** 4 - 0.05 * s * s : 1 - 0.13 * s * s * t ** 3
    }
    const z = -s * half * width / 2
    const y = len * (rise * Math.sin(t * Math.PI * 0.6) - droop * t ** 2.4) + width * (curl * s * s * half + fold * Math.abs(s) * half)
    return [len * t * reach, y, z]
  }, ns, nt)
}
// 花びらの塗り: 根もとが少し濃く、細い筋が先へ走る（色は掛け合わせる）
let petalTex = null
const petalMats = new Map()
function petalMaterial(color, kind = 'petal') {
  const key = `${color}|${kind}`
  if (petalMats.has(key)) return petalMats.get(key)
  if (!petalTex) {
    const c = document.createElement('canvas')
    c.width = 128; c.height = 256
    const g = c.getContext('2d')
    const grad = g.createLinearGradient(0, 256, 0, 0)
    for (const [t, col] of [[0, '#d2bfae'], [0.25, '#eadfe0'], [0.65, '#ffffff'], [1, '#fbf4f6']]) grad.addColorStop(t, col)
    g.fillStyle = grad; g.fillRect(0, 0, 128, 256)
    const rand = seededRandom('petal-veins')
    for (let i = 0; i < 26; i += 1) {
      const x = (i + 0.5) / 26
      g.strokeStyle = `rgba(120, 60, 80, ${0.05 + rand() * 0.09})`
      g.lineWidth = 0.8 + rand() * 1.4
      g.beginPath(); g.moveTo(64 + (x - 0.5) * 60, 256); g.quadraticCurveTo(64 + (x - 0.5) * 118, 130, 128 * x, rand() * 50); g.stroke()
    }
    const side = g.createLinearGradient(0, 0, 128, 0) // 両わきを少し濃くして、隣の花びらとの境目を見せる
    for (const [t, a] of [[0, 0.3], [0.16, 0], [0.84, 0], [1, 0.3]]) side.addColorStop(t, `rgba(110, 50, 70, ${a})`)
    g.fillStyle = side; g.fillRect(0, 0, 128, 256)
    petalTex = new THREE.CanvasTexture(c)
    petalTex.colorSpace = THREE.SRGBColorSpace
    petalTex.anisotropy = 8
  }
  const mat = softMaterial({ color, map: petalTex, roughness: 0.72 })
  addSnowCover(mat)
  petalMats.set(key, mat)
  return mat
}
// ひまわりの芯: らせんに並ぶ種（色は掛け合わせる）
let discTex = null
const discMats = new Map()
function discMaterial(color) {
  if (discMats.has(color)) return discMats.get(color)
  if (!discTex) {
    const c = document.createElement('canvas')
    c.width = c.height = 512
    const g = c.getContext('2d')
    g.fillStyle = '#8a7a6a'; g.fillRect(0, 0, 512, 512)
    for (let i = 0; i < 620; i += 1) {
      const r = Math.sqrt(i / 620) * 250; const a = i * 2.399963
      const s = 4.2 + (r / 250) * 5
      const x = 256 + Math.cos(a) * r; const y = 256 + Math.sin(a) * r
      g.fillStyle = 'rgba(40, 24, 14, 0.75)'; g.beginPath(); g.arc(x + 1.5, y + 1.5, s, 0, 7); g.fill()
      g.fillStyle = r > 205 ? '#ffe9a8' : r < 95 ? '#d8d6a4' : '#c9b49a'; g.beginPath(); g.ellipse(x, y, s * 0.85, s * 0.55, a, 0, 7); g.fill()
    }
    discTex = new THREE.CanvasTexture(c)
    discTex.colorSpace = THREE.SRGBColorSpace
    discTex.anisotropy = 8
  }
  const mat = softMaterial({ color, map: discTex, roughness: 0.95 })
  addSnowCover(mat)
  discMats.set(color, mat)
  return mat
}
// 上から見た位置で絵を貼る
function planarUv(geo) {
  geo.computeBoundingBox()
  const b = geo.boundingBox; const p = geo.attributes.position; const uv = []
  for (let i = 0; i < p.count; i += 1) uv.push((p.getX(i) - b.min.x) / (b.max.x - b.min.x), (p.getZ(i) - b.min.z) / (b.max.z - b.min.z))
  geo.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2))
  return geo
}
// 形は種類ごとに 4 通りだけ作って、花壇の間で使い回す
const plantGeos = new Map()
function plantGeo(kind, rand, make) {
  const n = Math.floor(rand() * 4)
  const key = `${kind}:${n}`
  if (!plantGeos.has(key)) plantGeos.set(key, sharedGeo(make(seededRandom(`plant:${key}`))))
  return plantGeos.get(key)
}
function stemPart(points, r0, r1 = r0) {
  const curve = new THREE.CatmullRomCurve3(points.map((q) => new THREE.Vector3(...q)))
  const geo = new THREE.TubeGeometry(curve, 8, 1, 6)
  const p = geo.attributes.position; const c = new THREE.Vector3()
  for (let i = 0; i < p.count; i += 1) {
    const t = Math.floor(i / 7) / 8
    curve.getPointAt(t, c)
    const r = r0 + (r1 - r0) * t
    p.setXYZ(i, c.x + (p.getX(i) - c.x) * r, c.y + (p.getY(i) - c.y) * r, c.z + (p.getZ(i) - c.z) * r)
  }
  return geo
}
// 花の真ん中の、小さな粒の集まり
function stamenGeo(rad, n, bead, high) {
  const g = new THREE.IcosahedronGeometry(bead, 1); const parts = []
  for (let i = 0; i < n; i += 1) {
    const r = Math.sqrt((i + 0.4) / n) * rad; const a = i * 2.4
    parts.push([g, placeM(Math.cos(a) * r, high * (1 - (r / rad) ** 2 * 0.8), Math.sin(a) * r)])
  }
  return mergeParts(parts)
}
// 花壇の土: 小さな塊のある、柔らかい面
function soilMesh(w, d, seed) {
  const geo = new THREE.PlaneGeometry(w, d, Math.min(90, Math.round(w / 0.07)), Math.min(90, Math.round(d / 0.07)))
  geo.rotateX(-Math.PI / 2)
  const noise = makeNoise(`${seed}:clod`); const p = geo.attributes.position
  for (let i = 0; i < p.count; i += 1) {
    const x = p.getX(i); const z = p.getZ(i)
    p.setY(i, (noise(x * 1.4, z * 1.4) - 0.5) * 0.07 + (noise(x * 6 + 9, z * 6) - 0.5) * 0.07 + Math.max(0, noise(x * 9, z * 9 + 5) - 0.62) * 0.14)
  }
  geo.computeVertexNormals()
  return shadowed(new THREE.Mesh(geo, toon(0x6a4630, { roughness: 1 })), false, true)
}
// 種の山: 粒を 1 つずつ、低い山の上に寝かせて積む。kind: sunflower 縞・asagao 黒いくさび形・pumpkin 平たい白
const seedMats = new Map()
function seedMaterial(kind) {
  if (seedMats.has(kind)) return seedMats.get(kind)
  const c = document.createElement('canvas')
  c.width = 128; c.height = 64
  const g = c.getContext('2d')
  g.fillStyle = kind === 'sunflower' ? '#2b2725' : kind === 'pumpkin' ? '#f3e7c4' : '#2a2322'
  g.fillRect(0, 0, 128, 64)
  if (kind === 'sunflower') {
    g.fillStyle = '#d6ccb8'
    for (let i = 0; i < 8; i += 1) { g.beginPath(); g.moveTo(16 * i + 5, 0); g.lineTo(16 * i + 9, 0); g.lineTo(16 * i + 10, 64); g.lineTo(16 * i + 4, 64); g.fill() }
  } else if (kind === 'pumpkin') {
    g.fillStyle = '#d9c48c'; g.fillRect(0, 26, 128, 12)
  }
  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  const mat = softMaterial({ color: 0xffffff, map: tex, roughness: kind === 'asagao' ? 0.75 : 0.5 }) // 粒の上には雪を描かない（種と分からなくなる）
  seedMats.set(kind, mat)
  return mat
}
const SEED_GEOS = (() => {
  // 長さ +X（とがる側）・厚み Y。縞は長さの向きに走る
  const make = (len, wide, thick, point) => {
    const g = new THREE.SphereGeometry(0.5, 16, 10)
    g.rotateZ(-Math.PI / 2)
    const p = g.attributes.position
    for (let i = 0; i < p.count; i += 1) {
      const t = p.getX(i) + 0.5
      const k = 1 - point * t ** 1.6
      p.setXYZ(i, p.getX(i) * len, p.getY(i) * thick * k, p.getZ(i) * wide * k)
    }
    g.computeVertexNormals()
    return g
  }
  return { sunflower: make(0.15, 0.085, 0.05, 0.6), asagao: make(0.1, 0.08, 0.06, 0.72), pumpkin: make(0.17, 0.11, 0.03, 0.5) }
})()
const HUSK_GEO = (() => { // 割れた殻: 種の上半分だけの、中が空の形
  const at = (s, a) => {
    const len = a * 2 - 1
    const w = 0.0425 * Math.sqrt(Math.max(0, 1 - len * len)) * (1 - 0.6 * a ** 1.6)
    return [len * 0.075, Math.cos((s * Math.PI) / 2) * w * 0.6, -Math.sin((s * Math.PI) / 2) * w]
  }
  return sheetGeo(at, 6, 8)
})()
function seedHeap(size, seedText, kind) {
  const group = new THREE.Group()
  const [sx, sy, sz] = size
  const rand = seededRandom(seedText)
  const rx = sx * 0.46; const rz = sz * 0.46; const high = sy * 0.62
  const mound = shadowed(new THREE.Mesh(new THREE.SphereGeometry(1, 20, 10, 0, Math.PI * 2, 0, Math.PI / 2), toon(kind === 'pumpkin' ? 0xb9a473 : 0x3b332e, { noSnow: true })))
  mound.scale.set(rx * 0.86, high * 0.9, rz * 0.86)
  mound.position.y = -sy / 2
  group.add(mound)
  const count = kind === 'asagao' ? 260 : 210
  const heap = shadowed(new THREE.InstancedMesh(SEED_GEOS[kind], seedMaterial(kind), count))
  const m = new THREE.Matrix4(); const q = new THREE.Quaternion(); const tilt = new THREE.Quaternion(); const n = new THREE.Vector3()
  const tone = new THREE.Color()
  for (let i = 0; i < count; i += 1) {
    const spill = i > count - 16 // 山の外へ少しこぼれた粒（当たり判定の箱の中に収める）
    const a = rand() * Math.PI * 2
    const r = spill ? 0.9 + rand() * 0.12 : Math.sqrt(rand()) * 0.9
    const y = spill ? 0.02 : high * Math.sqrt(Math.max(0, 1 - r * r)) + 0.01
    n.set(Math.cos(a) * r * 0.5, 1, Math.sin(a) * r * 0.5).normalize()
    tilt.setFromUnitVectors(BRANCH_UP, n)
    q.setFromEuler(new THREE.Euler((rand() - 0.5) * 0.7, rand() * Math.PI * 2, (rand() - 0.5) * 0.7)).premultiply(tilt)
    const s = 0.85 + rand() * 0.3
    heap.setMatrixAt(i, m.compose(new THREE.Vector3(Math.cos(a) * r * rx, -sy / 2 + y, Math.sin(a) * r * rz), q, new THREE.Vector3(s, s, s)))
    heap.setColorAt(i, tone.setScalar(0.82 + rand() * 0.18))
  }
  group.add(heap)
  group.userData.dynamicRole = 'Seeds'
  return group
}
// 柚子の実: 厚い皮のでこぼこ・へたのまわりのくぼみ・星形のへた
const YUZU_SKIN_GEO = (() => {
  const g = new THREE.SphereGeometry(1, 40, 28)
  const noise = makeNoise('yuzu-skin'); const p = g.attributes.position; const v = new THREE.Vector3()
  for (let i = 0; i < p.count; i += 1) {
    v.fromBufferAttribute(p, i)
    const lump = (noise(v.x * 2.6 + 9, v.z * 2.6 + v.y * 2.1) - 0.5) * 0.1
    const dimple = 0.16 * Math.exp(-((1 - v.y) ** 2) / 0.02) - 0.05 * Math.exp(-((1 - v.y - 0.24) ** 2) / 0.03)
    const nub = 0.05 * Math.exp(-((1 + v.y) ** 2) / 0.004)
    v.multiplyScalar(1 + lump * (1 - Math.abs(v.y) ** 6) - dimple + nub)
    p.setXYZ(i, v.x, v.y, v.z)
  }
  // 球の継ぎ目（同じ場所の点）の向きをそろえる
  g.computeVertexNormals()
  const n = g.attributes.normal
  for (let j = 0; j <= 28; j += 1) {
    const a = j * 41; const b = a + 40
    v.set(n.getX(a) + n.getX(b), n.getY(a) + n.getY(b), n.getZ(a) + n.getZ(b)).normalize()
    n.setXYZ(a, v.x, v.y, v.z); n.setXYZ(b, v.x, v.y, v.z)
  }
  return g
})()
let yuzuBump = null
const yuzuMats = new Map()
function yuzuMaterial(color) {
  if (yuzuMats.has(color)) return yuzuMats.get(color)
  if (!yuzuBump) {
    const c = document.createElement('canvas')
    c.width = 512; c.height = 256
    const g = c.getContext('2d')
    g.fillStyle = '#c0c0c0'; g.fillRect(0, 0, 512, 256)
    const rand = seededRandom('yuzu-pores')
    for (let i = 0; i < 1500; i += 1) {
      const y = Math.acos(1 - 2 * rand()) / Math.PI * 256
      const wide = 1 / Math.max(0.25, Math.sin((y / 256) * Math.PI))
      const x = rand() * 512; const r = 1.6 + rand() * 2.4
      g.fillStyle = `rgba(60, 60, 60, ${0.35 + rand() * 0.4})`
      g.beginPath(); g.ellipse(x, y, r * wide, r, 0, 0, 7); g.fill()
    }
    yuzuBump = new THREE.CanvasTexture(c)
    yuzuBump.anisotropy = 8
  }
  const mat = softMaterial({ color, bumpMap: yuzuBump, bumpScale: 2.2, roughness: 0.48, emissive: 0x3a2c00, emissiveIntensity: 0.25 })
  addSnowCover(mat, 0, { up: [0.8, 0.97] }) // 雪は、てっぺんにだけ載せる
  yuzuMats.set(color, mat)
  return mat
}
const YUZU_TOP_GEOS = (() => {
  // 星形のへたと短い軸／葉（柚子の葉は、付け根に小さな翼がある）
  const sepal = petalGeo({ len: 0.26, width: 0.17, tip: 'point', rise: 0.1, droop: 0.35, ns: 2, nt: 3 })
  const calyx = [[stemPart([[0, 0, 0], [0.01, 0.16, 0], [0.05, 0.34, 0.01]], 0.07, 0.055), new THREE.Matrix4()]]
  for (let i = 0; i < 5; i += 1) calyx.push([sepal, placeM(0, 0.03, 0, 0, (i / 5) * Math.PI * 2, 0)])
  const blade = petalGeo({ len: 0.95, width: 0.5, tip: 'point', fold: 0.14, curl: 0, rise: 0.18, droop: 0.3, ns: 4, nt: 9 })
  const wing = petalGeo({ len: 0.26, width: 0.18, tip: 'point', fold: 0.1, curl: 0, rise: 0.05, droop: 0, ns: 2, nt: 4 })
  return { calyx: mergeParts(calyx), leaf: mergeParts([[wing, new THREE.Matrix4()], [blade, placeM(0.22, 0.02, 0)]]) }
})()
let yuzuLeafMat = null
function YUZU_LEAF_MAT() { // 葉には雪を描かない（白い羽根に見えた）
  if (!yuzuLeafMat) { petalMaterial(0x3f8f3c, "leaf"); yuzuLeafMat = softMaterial({ color: 0x3f8f3c, map: petalTex, roughness: 0.45 }) }
  return yuzuLeafMat
}
function buildYuzuFruit(entity, size) {
  const group = new THREE.Group()
  const r = size[0] / 2
  const fruit = shadowed(new THREE.Mesh(YUZU_SKIN_GEO, yuzuMaterial(resolveEntityColorHex(entity))))
  fruit.scale.set(r, r * 0.9, r)
  const turn = seededRandom(`yuzu:${entity.attributes?.PropSeed || entity.name || entity.id}`)() * Math.PI * 2
  fruit.rotation.y = turn
  group.add(fruit)
  const top = new THREE.Mesh(YUZU_TOP_GEOS.calyx, toon(0x5f7434, { noSnow: true }))
  top.scale.setScalar(r)
  top.position.y = r * 0.77
  const leaf = shadowed(new THREE.Mesh(YUZU_TOP_GEOS.leaf, YUZU_LEAF_MAT()))
  leaf.scale.setScalar(r)
  leaf.position.set(r * 0.03, r * 1.0, 0)
  leaf.rotation.set(0, -0.4, 0.28, 'YXZ')
  for (const part of [top, leaf]) { part.userData.preserveColor = true; group.add(part) }
  group.userData.dynamicRole = 'Yuzu'
  return group
}

// ---- 季節の物・冬の物の形（2026-12-23）----
// 裂けた葉（朝顔・かぼちゃ・紅葉）。中心が原点、先が +X、表が +Y。lobes は [向き, 長さ] の並び、sharp が大きいほど裂けが深い
function lobedLeafGeo(lobes, { sharp = 6, base = 0.35, ruffle = 0.03, droop = 0.18, nt = 5, ns = 30 } = {}) {
  return sheetGeo((s, t) => {
    const a = s * Math.PI * 0.94
    let r = base ** 6
    for (const [dir, len] of lobes) r += (len * Math.max(0, Math.cos((a - dir) / 2)) ** (sharp * 2)) ** 6
    r = r ** (1 / 6) * t
    return [Math.cos(a) * r, ruffle * Math.cos(a * lobes.length) * t * t - droop * r * r + 0.05 * t, -Math.sin(a) * r]
  }, ns, nt)
}
const ASAGAO_LEAF_GEO = lobedLeafGeo([[0, 1], [1.25, 0.72], [-1.25, 0.72], [2.5, 0.55], [-2.5, 0.55]], { sharp: 5, base: 0.42 }).scale(0.145, 0.145, 0.145).translate(-0.04, 0, 0)
const PUMPKIN_LEAF_GEO = lobedLeafGeo([[0, 1], [1.15, 0.95], [-1.15, 0.95], [2.3, 0.85], [-2.3, 0.85]], { sharp: 4, base: 0.75, ruffle: 0.09, droop: 0.2 }).scale(0.11, 0.11, 0.11)
// 紅葉の葉: 付け根が原点・先が +Y・表が +Z（YUZU_LEAF_GEO と同じ置き方）
const MAPLE_LEAF_GEO = (() => {
  const g = lobedLeafGeo([[0, 1], [0.85, 0.86], [-0.85, 0.86], [1.75, 0.6], [-1.75, 0.6]], { sharp: 17, base: 0.26, ruffle: 0, droop: 0.1, nt: 2, ns: 22 })
  g.scale(0.72, 0.72, 0.72).translate(0.3, 0, 0)
  return g.applyMatrix4(new THREE.Matrix4().makeBasis(new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1), new THREE.Vector3(1, 0, 0)))
})()
// 球を、向きごとの半径で変形する（継ぎ目の陰もそろえる）
function lumpySphere(ws, hs, radius) {
  const g = new THREE.SphereGeometry(1, ws, hs)
  const p = g.attributes.position; const v = new THREE.Vector3()
  for (let i = 0; i < p.count; i += 1) {
    v.fromBufferAttribute(p, i)
    v.multiplyScalar(radius(v))
    p.setXYZ(i, v.x, v.y, v.z)
  }
  g.computeVertexNormals()
  const n = g.attributes.normal
  for (let j = 0; j <= hs; j += 1) {
    const a = j * (ws + 1); const b = a + ws
    v.set(n.getX(a) + n.getX(b), n.getY(a) + n.getY(b), n.getZ(a) + n.getZ(b)).normalize()
    n.setXYZ(a, v.x, v.y, v.z); n.setXYZ(b, v.x, v.y, v.z)
  }
  return g
}
// 朝顔の花: のどの白い、ラッパ形の一枚の花びら。白い筋が星の形に走る。口は -Y を向く
const ASAGAO_FLOWER_GEO = (() => {
  const g = new THREE.LatheGeometry([[0.013, 0], [0.016, 0.05], [0.028, 0.09], [0.062, 0.122], [0.11, 0.137], [0.15, 0.136], [0.163, 0.129]].map((q) => new THREE.Vector2(...q)), 40)
  const p = g.attributes.position
  for (let i = 0; i < p.count; i += 1) {
    const a = Math.atan2(p.getZ(i), p.getX(i)); const r = Math.hypot(p.getX(i), p.getZ(i))
    const k = 1 + 0.045 * Math.cos(a * 5) * (r / 0.163)
    p.setXYZ(i, p.getX(i) * k, p.getY(i) - 0.012 * Math.cos(a * 5) * (r / 0.163) ** 2, p.getZ(i) * k)
  }
  g.translate(0, -0.07, 0)
  g.rotateX(Math.PI)
  g.computeVertexNormals()
  return g
})()
const asagaoMats = new Map()
function asagaoMaterial(hex) {
  if (asagaoMats.has(hex)) return asagaoMats.get(hex)
  const c = document.createElement('canvas')
  c.width = 640; c.height = 256
  const g = c.getContext('2d')
  const css = (k, white = 0) => `#${new THREE.Color(hex).multiplyScalar(k).lerp(new THREE.Color(0xffffff), white).getHexString()}`
  const grad = g.createLinearGradient(0, 256, 0, 0) // 下がのど・上が縁
  for (const [t, col] of [[0, '#fffdf0'], [0.42, '#fffaf2'], [0.6, css(1, 0.35)], [0.78, css(1)], [1, css(0.92)]]) grad.addColorStop(t, col)
  g.fillStyle = grad; g.fillRect(0, 0, 640, 256)
  for (let i = 0; i < 5; i += 1) { // 星の形の淡い筋
    const x = (i + 0.5) * 128
    const ray = g.createLinearGradient(x - 26, 0, x + 26, 0)
    ray.addColorStop(0, 'rgba(255,255,255,0)'); ray.addColorStop(0.5, 'rgba(255,255,255,0.42)'); ray.addColorStop(1, 'rgba(255,255,255,0)')
    g.fillStyle = ray; g.beginPath(); g.moveTo(x - 26, 160); g.lineTo(x + 26, 160); g.lineTo(x + 5, 8); g.lineTo(x - 5, 8); g.fill()
  }
  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  tex.anisotropy = 8
  const mat = softMaterial({ color: 0xffffff, map: tex, roughness: 0.7, side: THREE.DoubleSide })
  asagaoMats.set(hex, mat)
  return mat
}
// かぼちゃ: 深いうね・へたのまわりのくぼみ。溝は色も少し濃い
const PUMPKIN_GEO = (() => {
  const g = lumpySphere(96, 28, (v) => {
    const a = Math.atan2(v.z, v.x)
    const side = Math.sqrt(Math.max(0, 1 - v.y * v.y))
    return 1 - 0.13 * side * (1 - Math.abs(Math.sin(a * 6)) ** 0.55) - 0.2 * Math.exp(-((1 - Math.abs(v.y)) ** 2) / 0.02) * (v.y > 0 ? 1 : 0.5)
  })
  return g.scale(0.5, 0.5, 0.5)
})()
let pumpkinTex = null
const pumpkinMats = new Map()
function pumpkinMaterial(color) {
  if (pumpkinMats.has(color)) return pumpkinMats.get(color)
  if (!pumpkinTex) {
    const c = document.createElement('canvas')
    c.width = 768; c.height = 256
    const g = c.getContext('2d')
    g.fillStyle = '#fff'; g.fillRect(0, 0, 768, 256)
    for (let i = 0; i <= 12; i += 1) {
      const x = i * 64; const dark = g.createLinearGradient(x - 20, 0, x + 20, 0)
      dark.addColorStop(0, 'rgba(120,50,20,0)'); dark.addColorStop(0.5, 'rgba(120,50,20,0.5)'); dark.addColorStop(1, 'rgba(120,50,20,0)')
      g.fillStyle = dark; g.fillRect(x - 20, 0, 40, 256)
    }
    const rand = seededRandom('pumpkin-skin')
    for (let i = 0; i < 700; i += 1) { g.fillStyle = `rgba(255,240,190,${rand() * 0.25})`; g.fillRect(rand() * 768, rand() * 256, 1 + rand() * 2, 3 + rand() * 14) }
    pumpkinTex = new THREE.CanvasTexture(c)
    pumpkinTex.colorSpace = THREE.SRGBColorSpace
    pumpkinTex.anisotropy = 8
  }
  const mat = softMaterial({ color, map: pumpkinTex, roughness: 0.55 })
  addSnowCover(mat)
  pumpkinMats.set(color, mat)
  return mat
}
const PUMPKIN_STEM_GEO = (() => {
  const g = stemPart([[0, 0, 0], [0.01, 0.06, 0], [0.05, 0.13, 0.01], [0.1, 0.17, 0.02]], 0.075, 0.042)
  const star = petalGeo({ len: 0.13, width: 0.07, tip: 'point', rise: 0, droop: 0.25, ns: 2, nt: 3 })
  return mergeParts([[g, new THREE.Matrix4()], ...Array.from({ length: 6 }, (_, i) => [star, placeM(0, 0.02, 0, 0, i * Math.PI / 3, 0)])])
})()
function pumpkinFruit(w, h, color, stemColor = 0x6f7a3a) {
  const g = new THREE.Group()
  const body = shadowed(new THREE.Mesh(PUMPKIN_GEO, pumpkinMaterial(color)))
  body.scale.set(w, h, w)
  g.add(body)
  const stem = shadowed(new THREE.Mesh(PUMPKIN_STEM_GEO, toon(stemColor)))
  stem.position.y = h * 0.39
  stem.scale.setScalar(w)
  g.add(stem)
  return g
}
// 雪玉: 手で丸めた、なだらかなでこぼこ（直径 1）
const snowballGeos = []
function snowballGeo(rand) {
  const n = Math.floor(rand() * 4)
  if (!snowballGeos[n]) {
    const noise = makeNoise(`snowball:${n}`)
    snowballGeos[n] = lumpySphere(64, 44, (v) => 0.5 * (0.985
      + (noise(v.x * 2.2 + 7, v.z * 2.2 + v.y * 1.9) - 0.5) * 0.09
      + (noise(v.x * 6 + v.y * 5, v.z * 6 + 3 - v.y * 4) - 0.5) * 0.035
      + (noise(v.x * 17 - v.y * 13, v.z * 17 + v.y * 11) - 0.5) * 0.012))
  }
  return sharedGeo(snowballGeos[n])
}
const COAL_GEO = new THREE.IcosahedronGeometry(1, 1)
const CARROT_GEO = (() => {
  const pts = []
  for (let i = 0; i <= 22; i += 1) { const t = i / 22; pts.push(new THREE.Vector2(0.062 * (1 - t) ** 0.72 * (1 + 0.05 * Math.sin(i * 2.6)) + 0.0004, t * 0.32 - 0.05)) }
  return new THREE.LatheGeometry(pts, 14)
})()
// 氷: 透けて、縁と底が白く濁り、中に気泡がある
let iceTex = null
function iceMaterial(extra = {}) {
  if (!iceTex) {
    const c = document.createElement('canvas')
    c.width = 512; c.height = 256
    const g = c.getContext('2d')
    const fog = g.createLinearGradient(0, 0, 0, 256)
    for (const [t, a] of [[0, 0.95], [0.1, 0.55], [0.5, 0.34], [0.85, 0.55], [1, 0.9]]) fog.addColorStop(t, `rgba(255,255,255,${a})`)
    g.fillStyle = fog; g.fillRect(0, 0, 512, 256)
    const rand = seededRandom('ice-bubbles')
    for (let i = 0; i < 260; i += 1) { g.fillStyle = `rgba(255,255,255,${0.25 + rand() * 0.6})`; g.beginPath(); g.ellipse(rand() * 512, rand() * 256, 0.8 + rand() * 1.8, 1.5 + rand() * 7, 0, 0, 7); g.fill() }
    g.lineWidth = 1.4
    for (let i = 0; i < 9; i += 1) { // ひび
      g.strokeStyle = `rgba(255,255,255,${0.4 + rand() * 0.4})`
      let x = rand() * 512; let y = rand() * 200
      g.beginPath(); g.moveTo(x, y)
      for (let k = 0; k < 5; k += 1) { x += (rand() - 0.5) * 50; y += rand() * 26; g.lineTo(x, y) }
      g.stroke()
    }
    iceTex = new THREE.CanvasTexture(c)
    iceTex.colorSpace = THREE.SRGBColorSpace
    iceTex.wrapS = THREE.RepeatWrapping
    iceTex.anisotropy = 8
  }
  return softMaterial({ color: 0xcfe8f7, map: iceTex, transparent: true, depthWrite: false, roughness: 0.12, side: THREE.DoubleSide, emissive: 0x7fa9cc, emissiveIntensity: 0.12, ...extra })
}
const ICE_SHELL = iceMaterial()
const ICICLE_MAT = iceMaterial({ opacity: 1.5, depthWrite: true, side: THREE.FrontSide, emissiveIntensity: 0.16 })
const ICE_SHELL_LIT = nightGlow(iceMaterial({ color: 0xd9cbb0, opacity: 0.72, emissive: 0xffa234, emissiveMap: iceTex }), 0.1, 0.5)
const ICE_SHELL_GEOS = (() => {
  const wavy = (geo, k) => {
    const p = geo.attributes.position
    for (let i = 0; i < p.count; i += 1) {
      const a = Math.atan2(p.getZ(i), p.getX(i)); const y = p.getY(i)
      const f = 1 + k * (Math.sin(a * 3 + y * 5) * 0.5 + Math.sin(a * 7 - y * 9) * 0.35)
      p.setX(i, p.getX(i) * f); p.setZ(i, p.getZ(i) * f)
    }
    geo.computeVertexNormals()
    return geo
  }
  // 外の壁から、丸い縁を通って、内の壁まで
  const pts = [[0.36, -0.5], [0.385, -0.48], [0.43, 0], [0.468, 0.44], [0.46, 0.485], [0.425, 0.5], [0.385, 0.485], [0.365, 0.44], [0.33, 0], [0.295, -0.36]].map((q) => new THREE.Vector2(...q))
  return { wall: wavy(new THREE.LatheGeometry(pts, 48), 0.02), floor: new THREE.CylinderGeometry(0.3, 0.36, 0.13, 32) }
})()
// ろうそく: 溶けて丸くなった縁と、垂れた蝋（半径 1・高さ 1 で作る）
const CANDLE_GEO = (() => {
  const g = new THREE.LatheGeometry([[0.0001, -0.5], [1.05, -0.5], [1, 0.36], [0.98, 0.45], [0.86, 0.5], [0.7, 0.485], [0.35, 0.44], [0.0001, 0.43]].map((q) => new THREE.Vector2(...q)), 28)
  const p = g.attributes.position
  for (let i = 0; i < p.count; i += 1) {
    const a = Math.atan2(p.getZ(i), p.getX(i)); const y = p.getY(i)
    const r = Math.hypot(p.getX(i), p.getZ(i))
    if (r > 0.6 && y > 0.3) p.setY(i, y - 0.035 * (1 + Math.sin(a * 2 + 1)))
  }
  const drip = new THREE.CapsuleGeometry(0.14, 1, 4, 8)
  const parts = [[g, new THREE.Matrix4()]]
  for (const [a, len] of [[0.6, 0.34], [2.3, 0.2], [3.9, 0.42], [5.2, 0.16]]) parts.push([drip, placeM(Math.cos(a) * 0.98, 0.42 - len / 2, Math.sin(a) * 0.98, 0, 0, 0, [1, len * 0.8, 1])])
  g.computeVertexNormals()
  return mergeParts(parts)
})()
const FLAME_GEO = new THREE.LatheGeometry([[0.0001, -0.9], [0.55, -0.6], [0.8, -0.2], [0.68, 0.3], [0.34, 0.85], [0.0001, 1.5]].map((q) => new THREE.Vector2(...q)), 14)
const FLAME_CORE = new THREE.MeshBasicMaterial({ color: new THREE.Color(1.9, 1.35, 0.45) })
const FLAME_HALO = new THREE.MeshBasicMaterial({ color: new THREE.Color(1.5, 0.62, 0.08), transparent: true, opacity: 0.55, depthWrite: false })
// 芯の先の炎: 明るい芯のまわりに、橙色の透ける炎
function candleFlame(r) {
  const g = new THREE.Group()
  const core = new THREE.Mesh(FLAME_GEO, FLAME_CORE)
  core.scale.setScalar(r * 0.62)
  core.position.y = -r * 0.25
  const halo = new THREE.Mesh(FLAME_GEO, FLAME_HALO)
  halo.scale.setScalar(r * 1.15)
  halo.userData.gardenNoAO = true
  g.add(core, halo)
  return g
}
const CANDLE_LIT = nightGlow(softMaterial({ color: 0xfbf1d8, roughness: 0.55, emissive: 0xffc070 }), 0.08, 1.3)
const CANDLE_OUT = softMaterial({ color: 0xfbf1d8, roughness: 0.55 }) // 火の消えたろうそくは光らない
// 折ったつらら（大きさ 1。細い方が下）
const ICICLE_GEO = (() => {
  const pts = []
  for (let i = 0; i <= 26; i += 1) { const t = i / 26; pts.push(new THREE.Vector2(0.0004 + 0.48 * t ** 0.8 * (1 + 0.07 * Math.sin(i * 1.9)), t - 0.5)) }
  pts.push(new THREE.Vector2(0.0001, 0.47))
  return new THREE.LatheGeometry(pts, 16)
})()
// カタクリ: うつむいて、反り返る 6 枚の花びら
const KATAKURI_GEO = (() => {
  const petal = petalGeo({ len: 0.17, width: 0.05, tip: 'point', rise: -0.55, droop: -1.15, curl: 0, fold: 0.1, ns: 2, nt: 8 })
  return mergeParts(Array.from({ length: 6 }, (_, i) => [petal, placeM(0, 0, 0, 0, (i / 6) * Math.PI * 2, 0)]))
})()
// 葉の茂る木の、葉の色（段階 2 新緑・3 夏・4 色づき始め・5 紅葉）
function crownLeafTones(stage, toneHex) {
  const vary = (hex, ks) => ks.map((k) => new THREE.Color(hex).multiplyScalar(k).getHex())
  if (stage === 2) return [0x9ccf55, 0xaedd66, 0x8cc24a, 0xb9e577, 0x9ccf55]
  if (stage === 4) return [0x6aa544, 0x7db04a, 0x93b04a, ...vary(toneHex, [0.95, 1.05])]
  if (stage === 5) return [...vary(toneHex, [0.8, 0.92, 1, 1.1, 1.18]), LEAF_AUTUMN[2]]
  return [0x5aa545, 0x67b24f, 0x4e983e, 0x67b24f, 0x74bd58]
}


const FLOWER_COLORS = [0xff8fab, 0xffc4d6, 0xfff07c, 0xc8a2ff, 0xffffff, 0xff9f68]
const FLOWER_STEM_GEO = new THREE.CylinderGeometry(0.028, 0.035, 0.5, 7)
// ほかの株（朝顔・かぼちゃ・こぼれた種のひまわり）と共有する、花びら 1 枚・葉 1 枚。長さが X・真ん中が原点（前は楕円の玉だった）
const FLOWER_PETAL_GEO = petalGeo({ len: 0.19, width: 0.18, tip: 'point', rise: 0.25, droop: 0.2, curl: 0.12 }).translate(-0.095, 0, 0)
const FLOWER_LEAF_GEO = petalGeo({ len: 0.23, width: 0.21, tip: 'point', rise: 0.5, droop: 0.45, curl: 0, fold: 0.22 }).translate(-0.1, 0, 0)
const FLOWER_CENTER_GEO = planarUv(new THREE.SphereGeometry(0.07, 18, 12))
const LEAF_GREENS = [0x5a9f45, 0x4f9540, 0x67a94c]

// 花壇の、ふつうの花（5 枚の丸い花びら）
function buildFlower(color, rand) {
  const group = new THREE.Group()
  const green = plantGeo('mixed', rand2of(rand), (rnd) => {
    const parts = [[stemPart([[0, 0, 0], [0.02, 0.25, 0.015], [0, 0.52, 0]], 0.02, 0.014), new THREE.Matrix4()]]
    const leaf = petalGeo({ len: 0.24, width: 0.12, tip: 'round', fold: 0.1, curl: 0, rise: 0.5, droop: 0.4, ns: 4 })
    for (let i = 0; i < 7; i += 1) parts.push([leaf, placeM(0, 0.02 + rnd() * 0.06, 0, 0, i * 2.4 + rnd(), 0.35 + rnd() * 0.3, 0.8 + rnd() * 0.4)])
    for (let i = 0; i < 2; i += 1) parts.push([leaf, placeM(0.01, 0.2 + i * 0.11, 0.01, 0, i * 2.7 + rnd() * 2, 0.5, 0.5)])
    return mergeParts(parts)
  })
  group.add(shadowed(new THREE.Mesh(green, petalMaterial(LEAF_GREENS[0], 'leaf')), true, true))
  const head = new THREE.Group()
  head.position.y = 0.52
  const bloom = plantGeo('mixedhead', rand2of(rand), (rnd) => {
    const petal = petalGeo({ len: 0.17, width: 0.19, tip: 'round', curl: 0.05, rise: 0.16, droop: 0.12 })
    return mergeParts([0, 1, 2, 3, 4].map((i) => [petal, placeM(0, 0.004 * i, 0, (rnd() - 0.5) * 0.25, (i / 5) * Math.PI * 2 + (rnd() - 0.5) * 0.1, 0.05 + rnd() * 0.12)]))
  })
  head.add(shadowed(new THREE.Mesh(bloom, petalMaterial(color))))
  const center = new THREE.Mesh(MIXED_CENTER_GEO, toon(0xf5bd2e))
  center.position.y = 0.014
  const cup = new THREE.Mesh(FLOWER_CENTER_GEO, petalMaterial(LEAF_GREENS[0], 'leaf')) // 花の下のがく
  cup.scale.set(0.42, 0.36, 0.42)
  cup.position.y = -0.018
  head.add(center, cup)
  head.rotation.x = 0.15 + (rand() - 0.5) * 0.4
  group.add(head)
  group.scale.setScalar(0.9 + rand() * 0.4)
  return group
}
const MIXED_CENTER_GEO = stamenGeo(0.034, 18, 0.0095, 0.035)
const COSMOS_CENTER_GEO = stamenGeo(0.04, 30, 0.0085, 0.028)
// 形の番号を決める乱数。花の並びの乱数（rand）は 1 回も使わない（今までの花の並び・色を変えないため）
let plantTurn = 0
function rand2of() {
  plantTurn = (plantTurn + 1) % 9973
  return seededRandom(`shape:${plantTurn}`)
}

// 花壇の花の種類（本体が花壇の属性 FlowerKind に載せる。main.lua「木の一年」の節の FLOWER_KINDS）。
// 届いていなければ、今までの花（mixed）。咲いている間（FlowerStage 3）の姿だけが替わる。芽・つぼみ・枯れた茎は同じ
const TULIP_COLORS = [0xe8384f, 0xf7c531, 0xff8fab, 0xffffff, 0x9b6fd4, 0xff7a3d]
const COSMOS_COLORS = [0xf48fb1, 0xffffff, 0xd6409f, 0xf7b6d2]
const SUNFLOWER_DISC_GEO = planarUv(new THREE.LatheGeometry([[0.0001, -0.03], [0.12, -0.03], [0.13, 0], [0.122, 0.03], [0.09, 0.045], [0.05, 0.036], [0.0001, 0.028]].map((q) => new THREE.Vector2(...q)), 28))

// チューリップ: まっすぐな茎に、重なった 6 枚の花びらの花。根もとから細長い葉
function buildTulip(color, rand) {
  const group = new THREE.Group()
  const green = plantGeo('tulip', rand2of(), (rnd) => {
    const parts = [[stemPart([[0, 0, 0], [0.012, 0.26, 0], [0, 0.5, 0]], 0.024, 0.02), new THREE.Matrix4()]]
    for (let i = 0; i < 3; i += 1) {
      const leaf = petalGeo({ len: 0.42 + rnd() * 0.1, width: 0.13, tip: 'point', fold: 0.35, curl: 0, rise: 0.12, droop: 0.32, ns: 4, nt: 10 })
      parts.push([leaf, placeM(0, 0.01, 0, 0, i * 2.1 + rnd() * 0.6, 1.12 + rnd() * 0.2)])
    }
    return mergeParts(parts)
  })
  group.add(shadowed(new THREE.Mesh(green, petalMaterial(0x5b9d58, 'leaf'))))
  const cup = plantGeo('tulipcup', rand2of(), (rnd) => {
    const open = rnd() * 0.02
    const petal = (R) => sheetGeo((s, t) => {
      const half = (0.95 * Math.sin(Math.PI * Math.min(1, t * 0.8 + 0.2)) ** 0.62) * (t > 0.999 ? 0.05 : 1)
      const r = R * (0.32 + 0.72 * Math.sin(Math.min(1, t * 1.15 + 0.08) * Math.PI * 0.62)) + open * t * t - 0.012 * s * s * t
      return [Math.cos(s * half) * r, 0.27 * t - 0.02 * s * s * t, -Math.sin(s * half) * r]
    }, 6, 10)
    const inner = petal(0.088); const outer = petal(0.1)
    return mergeParts([0, 1, 2, 3, 4, 5].map((i) => [i % 2 ? outer : inner, placeM(0, 0, 0, 0, (i / 6) * Math.PI * 2, 0)]))
  })
  const bloom = shadowed(new THREE.Mesh(cup, petalMaterial(color)))
  bloom.position.y = 0.49
  bloom.rotation.y = rand() * Math.PI
  group.add(bloom)
  group.rotation.y = rand() * Math.PI * 2
  group.scale.setScalar(0.9 + rand() * 0.35)
  return group
}

// ひまわり: 背の高い茎の先に、種の並んだ芯と、二重の花びら。花は花壇の手前（+Z）を向く
function buildSunflower(rand) {
  const group = new THREE.Group()
  const hgt = 1.0 + rand() * 0.35
  const green = plantGeo('sunflower', rand2of(), (rnd) => {
    const parts = [[stemPart([[0, 0, 0], [0.02, 0.5, -0.01], [0, 1, 0]], 0.034, 0.026), new THREE.Matrix4()]]
    for (let i = 0; i < 6; i += 1) {
      const leaf = petalGeo({ len: 0.36 - i * 0.025, width: 0.26 - i * 0.018, tip: 'point', fold: 0.12, curl: 0, rise: 0.28, droop: 0.5, ns: 4, nt: 8 })
      parts.push([leaf, placeM(0, 0.14 + i * 0.13, 0, 0, i * 2.4 + rnd() * 0.5, 0.35)])
    }
    return mergeParts(parts)
  })
  const stem = shadowed(new THREE.Mesh(green, petalMaterial(0x5a9c3e, 'leaf')))
  stem.scale.y = hgt
  group.add(stem)
  const head = new THREE.Group()
  const disc = shadowed(new THREE.Mesh(SUNFLOWER_DISC_GEO, discMaterial(0x9a6a3c)))
  head.add(disc)
  const rays = plantGeo('sunflowerrays', rand2of(), (rnd) => {
    const petal = petalGeo({ len: 0.2, width: 0.08, tip: 'point', fold: 0.12, curl: 0, rise: 0.12, droop: 0.12, ns: 2 })
    const parts = []
    for (let k = 0; k < 2; k += 1) for (let i = 0; i < 17; i += 1) {
      const a = ((i + k * 0.5) / 17) * Math.PI * 2 + (rnd() - 0.5) * 0.1
      parts.push([petal, placeM(Math.cos(a) * 0.105, 0.012 - k * 0.022, -Math.sin(a) * 0.105, (rnd() - 0.5) * 0.4, a, 0.12 + (rnd() - 0.5) * 0.3, 0.9 + rnd() * 0.2)])
    }
    return mergeParts(parts)
  })
  head.add(shadowed(new THREE.Mesh(rays, petalMaterial(0xf9bf1a))))
  const back = new THREE.Mesh(FLOWER_CENTER_GEO, toon(0x5a9c3e))
  back.scale.set(1.8, 0.9, 1.8)
  back.position.y = -0.045
  head.add(back)
  head.position.set(0, hgt + 0.02, 0.06)
  head.rotation.x = Math.PI / 2 - 0.3 // 平らに作った花を起こして、手前を向かせる（少し上向き）
  head.rotation.z = (rand() - 0.5) * 0.5
  head.scale.setScalar(0.95 + rand() * 0.3)
  group.add(head)
  return group
}

// こぼれた種のひまわり（main.lua「こぼれた種のひまわり」の節）。当たり判定の箱の中心が原点、足もとは -h/2。
// 段階（属性 SunStage）: sprout 芽・young 苗・bud つぼみ・bloom 花・seed 種のできた頭・dry 枯れた茎。
// 花は +Z（家のほう）を向き、株ごとに少し振る（家を出た所の絵と家の窓から、花の顔が見えるように。本物は東を向く）
function buildSpilledSunflower(entity, size) {
  const group = new THREE.Group()
  const h = size[1]
  const stage = entity.attributes?.SunStage || 'sprout'
  const rand = seededRandom(`sunflower:${entity.attributes?.PropSeed || entity.name || entity.id}`)
  const foot = -h / 2
  const dry = stage === 'dry'
  const stemMat = toon(dry ? 0x7d6540 : 0x5a9c3e)
  const leafMat = petalMaterial(dry ? 0x77603a : stage === 'seed' ? 0x86a046 : 0x4f9a3c)
  if (stage === 'sprout') {
    const stem = new THREE.Mesh(new THREE.CylinderGeometry(0.02, 0.03, h, 5), stemMat)
    group.add(stem)
    const turn = rand() * Math.PI
    for (const side of [0, 1]) {
      const a = turn + side * Math.PI
      const leaf = new THREE.Mesh(FLOWER_LEAF_GEO, toon(0x6fbf52))
      leaf.scale.set(1.15, 0.3, 0.7)
      leaf.position.set(Math.cos(a) * 0.1, h / 2, Math.sin(a) * 0.1)
      leaf.rotation.set(0, -a, 0.25)
      group.add(leaf)
    }
    group.userData.dynamicRole = 'Sunflower'
    return group
  }
  const stemR = stage === 'young' ? 0.03 : 0.05
  const stem = shadowed(new THREE.Mesh(new THREE.CylinderGeometry(stemR * 0.75, stemR, h, 6), stemMat), true, false)
  group.add(stem)
  // 葉は、茎に互い違いに付く（上の葉ほど小さい）。枯れた茎には、しおれた葉が少しだけ残る
  const leaves = stage === 'young' ? 4 : dry ? 3 : 7
  const turn = rand() * Math.PI * 2
  for (let i = 0; i < leaves; i += 1) {
    const a = turn + i * 2.4
    const t = (i + 0.5) / leaves
    const len = (stage === 'young' ? 1.0 : 1.7) * (1.1 - 0.4 * t) * (0.85 + rand() * 0.3) * (dry ? 0.6 : 1)
    const leaf = shadowed(new THREE.Mesh(FLOWER_LEAF_GEO, leafMat), true, false)
    leaf.scale.set(2.1 * len, 0.3, 1.35 * len)
    leaf.position.set(Math.cos(a) * 0.21 * len, foot + h * (0.18 + 0.62 * t), Math.sin(a) * 0.21 * len)
    leaf.rotation.set(0, -a, dry ? -1.0 : stage === 'seed' ? -0.6 : -0.45)
    group.add(leaf)
  }
  if (stage === 'young') {
    group.userData.dynamicRole = 'Sunflower'
    return group
  }
  // 頭: 平らに作って起こす。neck が株ごとの向き、head が前への傾き（つぼみは上向き・種と枯れた茎はうなだれる）
  const neck = new THREE.Group()
  neck.rotation.y = (rand() - 0.5) * 0.9
  const head = new THREE.Group()
  const top = h / 2
  if (stage === 'bud') {
    const bud = shadowed(new THREE.Mesh(FLOWER_CENTER_GEO, toon(0x6aa548)), true, false)
    bud.scale.set(2.0, 1.5, 2.0)
    head.add(bud)
    for (let i = 0; i < 6; i += 1) {
      const a = (i / 6) * Math.PI * 2
      const sepal = new THREE.Mesh(FLOWER_LEAF_GEO, toon(0x4f9a3c))
      sepal.scale.set(1.0, 0.25, 0.55)
      sepal.position.set(Math.cos(a) * 0.13, -0.03, Math.sin(a) * 0.13)
      sepal.rotation.set(0, -a, 0.5)
      head.add(sepal)
    }
    head.position.set(0, top + 0.05, 0)
    head.rotation.x = 0.35
  } else {
    const discScale = stage === 'bloom' ? 2.3 : stage === 'seed' ? 2.6 : 2.0
    const disc = shadowed(new THREE.Mesh(SUNFLOWER_DISC_GEO, discMaterial(stage === 'bloom' ? 0x9a6a3c : dry ? 0x5f4630 : 0x7a573a)), true, false)
    disc.scale.set(discScale, 1.4, discScale)
    head.add(disc)
    // 花の後ろ（がく）
    // うなだれた頭は後ろが上から見えるので、丸く盛り上げて、顔より明るい色にする
    const back = new THREE.Mesh(FLOWER_CENTER_GEO, toon(dry ? 0x8f754a : stage === 'seed' ? 0x789c42 : 0x4f9a3c))
    back.scale.set(discScale * 1.75, stage === 'bloom' ? 0.9 : 1.6, discScale * 1.75)
    back.position.y = stage === 'bloom' ? -0.06 : -0.12 // 盛り上げた分、後ろへ下げる（顔の側へ突き抜けないように）
    if (stage !== 'bloom') {
      // 種の詰まった顔: 暗い縁の内側を、明るい茶色で少し盛り上げる（暗い円盤だけだと、棒の先の板に見えた）
      const face = new THREE.Mesh(FLOWER_CENTER_GEO, discMaterial(dry ? 0x8a6e4c : 0xb08a54))
      face.scale.set(discScale * 1.3, 0.55, discScale * 1.3)
      face.position.y = 0.03
      head.add(face)
      // 小鳥が種をついばんだ跡（株の属性 Pecked: 1 跡・2 半分ほど・3 残っていない。main.lua「頭の種を、小鳥が食べに来る」）。
      // 種の抜けた所は、明るい殻の色。残っていない頭は、顔ぜんたいがその色になる
      const pecked = Math.min(3, Math.max(0, Math.round(Number(entity.attributes?.Pecked) || 0)))
      const husk = dry ? 0xc4b188 : 0xd8c694
      if (pecked >= 3) {
        face.material = discMaterial(husk)
      } else if (pecked > 0) {
        const randP = seededRandom(`pecked:${entity.attributes?.PropSeed || entity.name || entity.id}`)
        const spots = pecked === 1 ? 4 : 11
        for (let i = 0; i < spots; i += 1) {
          const a = randP() * Math.PI * 2
          const r = Math.sqrt(randP()) * 0.082 * discScale
          const s = discScale * (0.28 + randP() * 0.14)
          const spot = new THREE.Mesh(FLOWER_CENTER_GEO, toon(husk))
          spot.scale.set(s, 0.5, s)
          spot.position.set(Math.cos(a) * r, 0.04, Math.sin(a) * r)
          head.add(spot)
        }
      }
    }
    head.add(back)
    const rim = 0.13 * discScale
    if (stage === 'bloom') {
      const petals = 26
      for (let i = 0; i < petals; i += 1) {
        const a = (i / petals) * Math.PI * 2
        const petal = shadowed(new THREE.Mesh(FLOWER_PETAL_GEO, petalMaterial(i % 2 ? 0xf9c21c : 0xf5b010)), true, false)
        petal.scale.set(2.1, 0.8, 0.8)
        petal.position.set(Math.cos(a) * (rim + 0.13), i % 2 ? 0.012 : 0, Math.sin(a) * (rim + 0.13))
        petal.rotation.y = -a
        head.add(petal)
      }
    } else if (stage === 'seed') {
      // しおれた花びらが少し残る
      for (let i = 0; i < 7; i += 1) {
        const a = (i / 7) * Math.PI * 2 + rand()
        const petal = new THREE.Mesh(FLOWER_PETAL_GEO, petalMaterial(0xb98f2c))
        petal.scale.set(1.1, 0.22, 0.45)
        petal.position.set(Math.cos(a) * (rim + 0.05), -0.02, Math.sin(a) * (rim + 0.05))
        petal.rotation.set(0, -a, -0.6)
        head.add(petal)
      }
    }
    // 種のできた頭と枯れた頭は、首が前へ曲がって、茎の先より低い所に下がる（顔は少し下を向く）。
    // 深くうなだれさせると、家の側から顔が見えず、棒の先の帽子に見えた（試しの庭の絵で見た）
    const droop = stage === 'bloom' ? -0.25 : stage === 'seed' ? 0.5 : 0.75
    head.rotation.x = Math.PI / 2 + droop
    head.position.set(0, top + (stage === 'bloom' ? 0.02 : -0.12), stage === 'bloom' ? 0.07 : 0.26)
    if (stage !== 'bloom') {
      // 首: 茎の先 (0, top, 0) から、頭の後ろ (0, top - 0.07, 0.17) まで
      const bend = new THREE.Mesh(new THREE.CylinderGeometry(0.04, 0.045, 0.22, 5), stemMat)
      bend.position.set(0, top - 0.035, 0.085)
      bend.rotation.x = 1.96
      neck.add(bend)
    }
  }
  neck.add(head)
  group.add(neck)
  group.userData.dynamicRole = 'Sunflower'
  return group
}

// コスモス: 細い茎の先に、先の割れた 8 枚の花びら。葉は糸のように細い
function buildCosmos(color, rand) {
  const group = new THREE.Group()
  const hgt = 0.55 + rand() * 0.25
  const green = plantGeo('cosmos', rand2of(), (rnd) => {
    const parts = [[stemPart([[0, 0, 0], [0.03, 0.5, 0.02], [0, 1, 0]], 0.013, 0.009), new THREE.Matrix4()]]
    const thread = petalGeo({ len: 0.2, width: 0.011, tip: 'point', rise: 0.2, droop: 0.2, ns: 2, nt: 4 })
    for (let i = 0; i < 8; i += 1) { // 茎の節ごとに、糸のような葉の束
      const y = 0.03 + (i / 8) * 0.72; const a = i * 2.4 + rnd()
      for (let k = 0; k < 7; k += 1) parts.push([thread, placeM(0.02 * Math.sin(y * 3), y, 0.01, 0, a + (k - 3) * 0.27, 0.35 + rnd() * 0.7, 0.8 + rnd() * 0.7)])
    }
    return mergeParts(parts)
  })
  const stem = shadowed(new THREE.Mesh(green, petalMaterial(0x6aa84c, 'leaf')))
  stem.scale.y = hgt
  group.add(stem)
  const head = new THREE.Group()
  const bloom = plantGeo('cosmoshead', rand2of(), (rnd) => {
    const petal = petalGeo({ len: 0.225, width: 0.142, tip: 'teeth', curl: 0.1, rise: 0.22, droop: 0.12, ns: 8, nt: 8 })
    return mergeParts(Array.from({ length: 8 }, (_, i) => [petal, placeM(0, i % 2 ? 0.008 : 0, 0, (rnd() - 0.5) * 0.2, (i / 8) * Math.PI * 2, 0.08 + (rnd() - 0.5) * 0.16, 0.95 + rnd() * 0.1)]))
  })
  head.add(shadowed(new THREE.Mesh(bloom, petalMaterial(color))))
  const center = new THREE.Mesh(COSMOS_CENTER_GEO, toon(0xf2b01e))
  center.position.y = 0.012
  head.add(center)
  head.position.y = hgt + 0.01
  head.rotation.x = 0.35 + rand() * 0.5 // 手前へ傾ける
  head.rotation.z = (rand() - 0.5) * 0.6
  group.add(head)
  group.rotation.y = (rand() - 0.5) * 0.8
  return group
}

// 木枠の中の土の上の雪と、枠の縁に載る雪
function bedSnow(group, w, d, h, soilTop, t, seed) {
  const inner = snowCap(w - t * 2, d - t * 2, `${seed}:soil`, { k: 1, over: 0.02 })
  inner.position.y = soilTop - 0.02
  group.add(inner)
  for (const [cw, cd, x, z, n] of [[w, t, 0, d / 2 - t / 2, 0], [w, t, 0, -d / 2 + t / 2, 1], [t, d - t * 1.6, w / 2 - t / 2, 0, 2], [t, d - t * 1.6, -w / 2 + t / 2, 0, 3]]) {
    const cap = snowCap(cw, cd, `${seed}:rim${n}`, { k: 0.62, over: 0.03 })
    cap.position.set(x, h / 2 - 0.01, z)
    group.add(cap)
  }
}
function buildFlowerBed(size, seed, kind = 'mixed') {
  const group = new THREE.Group()
  const [w, h, d] = size
  const t = 0.22
  for (const [sx, sz, px, pz] of [[w, t, 0, d / 2 - t / 2], [w, t, 0, -d / 2 + t / 2], [t, d, w / 2 - t / 2, 0], [t, d, -w / 2 + t / 2, 0]]) {
    const plank = shadowed(new THREE.Mesh(new RoundedBoxGeometry(sx, h, sz, 2, 0.045), woodMaterial(0xb07a4c, sx > sz ? 'x' : 'z')))
    plank.position.set(px, 0, pz)
    group.add(plank)
  }
  const soil = shadowed(new THREE.Mesh(new THREE.BoxGeometry(w - t * 2, h * 0.8, d - t * 2), toon(0x7a5236)), false, true)
  group.add(soil)
  const crumbs = soilMesh(w - t * 2, d - t * 2, seed)
  crumbs.position.y = h * 0.4 + 0.07
  group.add(crumbs)
  bedSnow(group, w, d, h, h * 0.4, t, seed)
  // この花壇だけの形（木枠 4 枚と土）。外すときに返す（disposeYuzuBlossoms。花や茎の形は、ほかの花壇と使い回している）
  group.userData.ownGeos = group.children.map((child) => child.geometry)
  plantTurn = Math.floor(seededRandom(`${seed}:shape`)() * 9000)
  const rand = seededRandom(seed)
  const rand2 = seededRandom(`${seed}:season`) // 芽・つぼみ・枯れた茎の散らし方（花の並びは今までと同じにするため、別の乱数）
  const rand3 = seededRandom(`${seed}:kind`) // 季節の花（チューリップ・ひまわり・コスモス）の色と形
  let slot = 0
  const step = 0.55
  for (let x = -w / 2 + 0.5; x <= w / 2 - 0.45; x += step) {
    for (let z = -d / 2 + 0.5; z <= d / 2 - 0.45; z += step) {
      const color = FLOWER_COLORS[Math.floor(rand() * FLOWER_COLORS.length)]
      // 花の並びと色は、種類が替わっても同じ乱数で決める（今までの花の並びを変えない）。種類ごとの形は別の乱数
      const mixed = buildFlower(color, rand)
      slot += 1
      let made = mixed
      if (kind === 'tulip') made = buildTulip(TULIP_COLORS[Math.floor(rand3() * TULIP_COLORS.length)], rand3)
      else if (kind === 'cosmos') made = buildCosmos(COSMOS_COLORS[Math.floor(rand3() * COSMOS_COLORS.length)], rand3)
      else if (kind === 'sunflower') made = slot % 2 ? buildSunflower(rand3) : new THREE.Group() // 大きいので、一つおきに植える
      const flower = hideInSnow(made)
      flower.position.set(x + (rand() - 0.5) * 0.15, h * 0.4, z + (rand() - 0.5) * 0.15)
      group.add(flower)
      // 同じ場所に、季節ごとの姿を重ねて持つ（見せるのは今の段階の物だけ）
      const yaw = rand2() * Math.PI * 2
      const others = [hideInSnow(buildFlowerBud(color, rand2), [2]), hideInSnow(buildFlowerSprout(rand2), [1])]
      if (rand2() < 0.55) others.push(hideInSnow(buildFlowerDry(rand2), [0])) // 枯れた茎は半分ほどの場所にだけ残る
      for (const o of others) {
        o.position.copy(flower.position)
        o.rotation.y = yaw
        o.visible = false
        group.add(o)
      }
    }
  }
  return group
}

// つぼみ: 短い茎に、色の付いた閉じた蕾と、根もとの葉
function buildFlowerBud(color, rand) {
  const group = new THREE.Group()
  const stemH = 0.3 + rand() * 0.08
  const stem = new THREE.Mesh(FLOWER_STEM_GEO, toon(0x5fae4a))
  stem.scale.y = stemH / 0.5
  stem.position.y = stemH / 2
  group.add(stem)
  const cup = new THREE.Mesh(FLOWER_CENTER_GEO, toon(0x6fb85a))
  cup.scale.set(0.95, 0.9, 0.95)
  cup.position.y = stemH + 0.02
  group.add(cup)
  const bud = shadowed(new THREE.Mesh(FLOWER_CENTER_GEO, toon(color)), true, false)
  bud.scale.set(0.8, 1.35, 0.8)
  bud.position.y = stemH + 0.09
  group.add(bud)
  for (const side of [-1, 1]) {
    const leaf = new THREE.Mesh(FLOWER_PETAL_GEO, toon(0x79c95f))
    leaf.scale.set(1.2, 0.8, 0.6)
    leaf.position.set(side * 0.09, 0.1, 0)
    leaf.rotation.set(0, side > 0 ? 0 : Math.PI, 0.5, 'YXZ')
    group.add(leaf)
  }
  group.scale.setScalar(0.9 + rand() * 0.3)
  return group
}

// 芽: 土から出たばかりの、二枚の小さな葉
function buildFlowerSprout(rand) {
  const group = new THREE.Group()
  const stem = new THREE.Mesh(FLOWER_STEM_GEO, toon(0x8ddc6f))
  stem.scale.y = 0.2
  stem.position.y = 0.05
  group.add(stem)
  for (const side of [-1, 1]) {
    const leaf = shadowed(new THREE.Mesh(FLOWER_PETAL_GEO, toon(0x8ddc6f)), true, false)
    leaf.scale.set(0.95, 0.8, 0.6)
    leaf.position.set(side * 0.075, 0.12, 0)
    leaf.rotation.set(0, side > 0 ? 0 : Math.PI, 0.6, 'YXZ')
    group.add(leaf)
  }
  group.scale.setScalar(0.8 + rand() * 0.5)
  return group
}

// 枯れた茎: 花が終わったあとに残る、茶色く傾いた茎（ところどころ、枯れた花がらが付いている）
function buildFlowerDry(rand) {
  const group = new THREE.Group()
  const hgt = 0.16 + rand() * 0.2
  const lean = new THREE.Group()
  const stem = shadowed(new THREE.Mesh(FLOWER_STEM_GEO, toon(rand() < 0.5 ? 0x9a7a4e : 0x7d6240)), true, false)
  stem.scale.set(0.7, hgt / 0.5, 0.7)
  stem.position.y = hgt / 2
  lean.add(stem)
  if (rand() < 0.4) {
    const head = new THREE.Mesh(FLOWER_CENTER_GEO, toon(0x6b5236))
    head.scale.set(0.7, 0.5, 0.7)
    head.position.y = hgt + 0.02
    lean.add(head)
  }
  lean.rotation.z = (rand() - 0.5) * 0.9
  lean.rotation.x = (rand() - 0.5) * 0.5
  group.add(lean)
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
  // この木だけの形（幹と茂みの玉）。外すときに返す（disposeYuzuBlossoms。Codex 1 巡目）
  group.userData.ownGeos = group.children.map((child) => child.geometry)
  return group
}

// ---- 木の一年（2026-11-22 カノン「もう1年分作っちゃおう」）----
// 暦は本体（main.lua「木の一年」の節）が持つ。絵の側は、段階ごとの色と形だけを持つ:
//   庭の木 … 木の属性 Leaf（0 葉が無い・1 芽吹き・2 新緑・3 夏の緑・4 色づき始め・5 紅葉・6 散り）
//   遠くの林 … GardenSky の属性 SeasonDay（年の何日目か）と LeafCalendar（1〜6 と 0 の段階が始まる日）
// 属性が届かない庭（古い本体）は、今までどおり夏の緑（3）。柚子の木は冬も葉が落ちないので、ここは通らない
const LEAF_AUTUMN = [0xd9482b, 0xe8792a, 0xf0b429, 0xc9552e, 0xe9a23b] // 紅葉の色（木ごとに 1 つ）
const LEAF_FRESH = new THREE.Color(0xa9e05c) // 新緑
const LEAF_BUD = { count: 220, tones: [0xb9e07a, 0xa9d86a, 0xc8e88c], size: 0.6, lean: 0.45 } // 芽吹きの小さな葉
const LEAF_FALLEN = [0x9a6a3a, 0x7d5a34, 0xb07a40] // 地面で茶色くなった落ち葉
const SEASON = { day: null, leafCal: null, leafCalText: null, grass: null, fields: null, mount: null }
function seasonDay() {
  const o = Number(globalThis.__gardenSeasonDay) // 撮影の確かめ用
  return Number.isFinite(o) && o > 0 ? o : SEASON.day
}
function leafStageAt(day) {
  const cal = SEASON.leafCal
  if (day == null || !cal) return 3
  const d = (((Math.round(day) - 1) % 365) + 365) % 365 + 1
  let n = 0
  for (const start of cal) if (d >= start) n += 1
  return n >= cal.length ? 0 : n
}
// 茂みの色: 夏の色 base から、段階 stage の色を out に作る（tone は、その木の紅葉の色）
function seasonCrownColor(out, base, stage, tone) {
  out.copy(base)
  if (stage === 2) out.lerp(LEAF_FRESH, 0.6)
  // 色づき始め: 明るい緑の所（茂みの玉の半分ほど・林の木の半分ほど）だけが先に色づく。
  // 全体を緑と紅葉の色の中間にすると、くすんだ土色の木になる（試しの庭の絵で見た）
  else if (stage === 4) { if (base.g > 0.6) out.lerp(tone, 0.8) }
  else if (stage === 5) out.copy(tone).multiplyScalar(Math.min(1.25, Math.max(0.8, base.g / 0.5)))
  return out
}
// 小物の形（tree_N.glb）は、幹と茂みが 1 つにつながっている。色（緑かどうか）で、幹と茂みに分ける
const treeSplitCache = new WeakMap() // 元の形 → { trunk, crown }
function splitTreeGeometry(geo) {
  let parts = treeSplitCache.get(geo)
  if (parts) return parts
  const col = geo.attributes.color
  const idx = geo.index
  const green = (i) => col.getY(i) > col.getX(i) * 1.15 && col.getY(i) > col.getZ(i) * 1.15
  const trunk = []
  const crown = []
  for (let i = 0; i < idx.count; i += 3) {
    const a = idx.getX(i), b = idx.getX(i + 1), c = idx.getX(i + 2)
    ;(green(a) && green(b) && green(c) ? crown : trunk).push(a, b, c)
  }
  const make = (index) => { const g = geo.clone(); g.setIndex(index); return g }
  parts = { trunk: make(trunk), crown: make(crown) }
  treeSplitCache.set(geo, parts)
  return parts
}
function splitTreeModel(model) {
  const found = []
  let all = 0
  model.traverse((child) => {
    if (!child.isMesh) return
    all += 1
    if (child.geometry?.index && child.geometry.attributes?.color) found.push(child)
  })
  const trunks = []
  const crowns = []
  // 分けられたと言えるのは、全部の形に色と index があり、どの形からも茂みと幹の両方が取れたときだけ。
  // 一つでも外れたら、何も変えずに「分けられなかった」と返す（呼んだ側が、単純な形の木に戻す。Codex 2 巡目:
  // 緑の三角形が 1 枚も無い形でも、空の茂みが入って「分けられた」ことになり、夏の茂みが残った）
  const split = found.map((mesh) => splitTreeGeometry(mesh.geometry))
  if (!found.length || found.length !== all || split.some((p) => !p.crown.index.count || !p.trunk.index.count)) return { trunks, crowns }
  for (const [i, mesh] of found.entries()) {
    const parts = split[i]
    const crown = new THREE.Mesh(parts.crown, mesh.material)
    crown.castShadow = true
    crown.receiveShadow = true
    mesh.geometry = parts.trunk
    mesh.add(crown) // 幹と同じ場所・同じ向き
    trunks.push(mesh)
    crowns.push(crown)
  }
  return { trunks, crowns }
}
// 段階の色に塗った茂みの形（形は 3 種類を使い回すので、色ごとに写しを作って取っておく）
const treeTintCache = new Map()
function tintedCrown(geo, stage, toneHex) {
  if (stage === 3) return geo
  const key = `${geo.uuid}:${stage}:${stage === 2 ? 0 : toneHex}`
  let out = treeTintCache.get(key)
  if (!out) {
    out = geo.clone()
    const col = out.attributes.color
    const base = new THREE.Color()
    const c = new THREE.Color()
    const tone = new THREE.Color(toneHex)
    for (let i = 0; i < col.count; i += 1) {
      base.setRGB(col.getX(i), col.getY(i), col.getZ(i))
      if (!(base.g > base.r * 1.15 && base.g > base.b * 1.15)) continue
      seasonCrownColor(c, base, stage, tone)
      col.setXYZ(i, Math.min(1, c.r), Math.min(1, c.g), Math.min(1, c.b)) // 1 を超えると、整数で持つ色があふれて別の色になる
    }
    col.needsUpdate = true
    treeTintCache.set(key, out)
  }
  return out
}
// 葉の無い木の枝。茂みの形（見えなくして残してある）を足場に、幹の上の端から茂みの外側へ向けて伸ばす。
// 太い枝 → 中くらいの枝 → 細い枝の 3 段。1 本の木の枝は、まとめて 1 回で描く（InstancedMesh）
const BRANCH_GEO = (() => {
  const g = new THREE.CylinderGeometry(0.8, 1, 1, 7)
  g.translate(0, 0.5, 0) // 付け根が原点、先が +Y
  return g
})()
const BRANCH_UP = new THREE.Vector3(0, 1, 0)
function addBareBranches(group, crowns, seed, size, rime = false) {
  if (!crowns.length) return
  group.updateWorldMatrix(true, true)
  const rand = seededRandom(`${seed}:branch`)
  const ray = new THREE.Raycaster()
  const a = new THREE.Vector3()
  const b = new THREE.Vector3()
  // from から dir の向きにある、茂みの外側の面までの長さ（無ければ fallback）
  const surface = (from, dir, fallback) => {
    group.localToWorld(a.copy(from).addScaledVector(dir, 14))
    group.localToWorld(b.copy(from))
    ray.set(a, b.sub(a).normalize())
    const hit = ray.intersectObjects(crowns, false)[0]
    return hit ? group.worldToLocal(hit.point.clone()).distanceTo(from) : fallback
  }
  const turned = (dir, yaw, lift) => {
    const out = dir.clone().applyAxisAngle(BRANCH_UP, yaw)
    out.y += lift
    return out.normalize()
  }
  const segs = []
  const top = new THREE.Vector3(0, size[1] / 2 - 0.45, 0)
  const bend = new THREE.Vector3()
  // 枝 1 本: 何節かに分けて、少しずつ曲がりながら細くなる。途中から次の枝を出す
  const grow = (from, dir, len, r, depth) => {
    const steps = depth === 0 ? 6 : depth === 1 ? 5 : depth === 2 ? 4 : 3
    const p = from.clone()
    const d = dir.clone()
    let rad = r
    for (let i = 0; i < steps; i += 1) {
      bend.set(rand() - 0.5, (rand() - 0.5) * 0.7 + (depth < 2 ? 0.12 : 0.02), rand() - 0.5).multiplyScalar(depth === 0 ? 0.34 : 0.5)
      d.add(bend).normalize()
      const seg = len / steps
      segs.push([p.clone(), d.clone(), seg * 1.06, rad])
      p.addScaledVector(d, seg)
      rad *= depth === 0 ? 0.84 : 0.8
      if (depth < 3 && i >= (depth === 0 ? 1 : 0) && i < steps - 1) {
        const kids = depth === 0 ? 1 : depth === 1 ? 1 + (rand() < 0.5 ? 1 : 0) : 1
        for (let k = 0; k < kids; k += 1) {
          const side = turned(d, ((i + k) % 2 ? 1 : -1) * (0.55 + rand() * 0.5), (rand() - 0.15) * 0.55)
          grow(p.clone(), side, len * (depth === 0 ? 0.5 + rand() * 0.14 : 0.44 + rand() * 0.2), rad * (depth === 0 ? 0.62 : 0.6), depth + 1)
        }
      }
    }
    if (depth < 3) { // 先は二又に
      for (const s of [1, -1]) grow(p.clone(), turned(d, s * (0.3 + rand() * 0.3), rand() * 0.2), len * 0.32, rad * 0.75, Math.max(depth + 1, 2))
    }
  }
  const limbs = 5
  for (let i = 0; i <= limbs; i += 1) {
    const up = i === limbs // 最後の 1 本は、真上へ伸びる芯
    const az = ((i + rand() * 0.7) / limbs) * Math.PI * 2
    const y = up ? 0.97 : 0.42 + rand() * 0.42
    const r = Math.sqrt(1 - y * y)
    const dir = new THREE.Vector3(Math.cos(az) * r, y, Math.sin(az) * r)
    grow(top.clone(), dir, surface(top, dir, 2.6) * (0.74 + rand() * 0.08), up ? 0.23 : 0.19, 0)
  }
  // 霧氷（木の属性 Rime）: 枝を白く、細い枝ほど太らせて描く（氷の針が付いた分）
  const mesh = new THREE.InstancedMesh(BRANCH_GEO, toon(rime ? RIME_BRANCH : 0x8f6240), segs.length)
  const m = new THREE.Matrix4()
  const q = new THREE.Quaternion()
  const s = new THREE.Vector3()
  segs.forEach(([from, dir, len, r], i) => {
    const thick = rime ? r + 0.035 : r
    mesh.setMatrixAt(i, m.compose(from, q.setFromUnitVectors(BRANCH_UP, dir), s.set(thick, len, thick)))
  })
  mesh.instanceMatrix.needsUpdate = true
  mesh.castShadow = true
  mesh.receiveShadow = true
  mesh.userData.yuzuBlossom = true // 光線を当てる相手から外す印（葉を枝ではなく、茂みの足場に置く）
  group.add(mesh)
  // 枝の上に積もった雪（横に伸びた、ある程度太い枝だけ）
  const laden = rime ? [] : segs.filter(([, dir, , r]) => Math.abs(dir.y) < 0.86 && r > 0.02)
  const snow = new THREE.InstancedMesh(BRANCH_GEO, SNOW_CAP_MAT, Math.max(1, laden.length))
  snow.count = laden.length
  const lie = new THREE.Vector3()
  laden.forEach(([from, dir, len, r], i) => {
    const flat = Math.sqrt(1 - dir.y * dir.y)
    const thick = r * 0.72 + 0.022
    lie.copy(from)
    lie.y += (r * 0.5 + 0.02) * flat
    snow.setMatrixAt(i, m.compose(lie, q.setFromUnitVectors(BRANCH_UP, dir), s.set(thick, len, thick)))
  })
  snow.castShadow = false
  snow.receiveShadow = true
  const showSnow = (units) => { snow.visible = units > 0.09 }
  showSnow(SNOW_UNITS.value)
  snow.userData.snowCap = showSnow
  snow.userData.yuzuBlossom = true
  SNOW_PIECES.add(showSnow)
  group.add(snow)
  group.userData.yuzuBlossoms = [...(group.userData.yuzuBlossoms || []), mesh] // 後片付け用の控え（disposeYuzuBlossoms）
}
// 木の下の落ち葉。幹のまわりの地面に、平らに散らす（雪が積もると、ほかの物と同じく白くなる）
function addFallenLeaves(group, seed, count, tones, size, scale = 1, spread = 3.1) {
  const rand = seededRandom(`${seed}:fallen`)
  const mesh = new THREE.InstancedMesh(tones === SAKURA_PINK ? YUZU_LEAF_GEO : MAPLE_LEAF_GEO, toon(0xffffff, { side: THREE.DoubleSide, flatShading: true }), count)
  const m = new THREE.Matrix4()
  const x = new THREE.Vector3()
  const d = new THREE.Vector3()
  const s = new THREE.Vector3()
  const p = new THREE.Vector3()
  const tone = new THREE.Color()
  for (let i = 0; i < count; i += 1) {
    const a = rand() * Math.PI * 2
    const r = 0.9 + Math.sqrt(rand()) * spread
    const turn = rand() * Math.PI * 2
    const len = (0.3 + rand() * 0.16) * scale
    d.set(Math.cos(turn), 0, Math.sin(turn))
    x.crossVectors(d, BRANCH_UP)
    m.makeBasis(x, d, BRANCH_UP).scale(s.set(len, len, len)).setPosition(p.set(Math.cos(a) * r, -size[1] / 2 + 0.08 + rand() * 0.02, Math.sin(a) * r))
    mesh.setMatrixAt(i, m)
    mesh.setColorAt(i, tone.setHex(tones[Math.floor(rand() * tones.length)]))
  }
  mesh.instanceMatrix.needsUpdate = true
  if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true
  mesh.receiveShadow = true
  mesh.userData.yuzuBlossom = true
  group.add(mesh)
  group.userData.yuzuBlossoms = [...(group.userData.yuzuBlossoms || []), mesh]
}
// 庭の木（柚子の木を除く）を、段階 stage の姿にする。trunks は幹、crowns は茂みの形
function dressSeasonTree(group, trunks, crowns, seed, stage, size, toneIndex, noFallen = false, fallenLeft = 1, rime = false, leafy = true) {
  // 紅葉の色は、本体が木の属性 LeafTone に載せる（木の説明の「赤く」「黄色く」と同じ値）。届いていなければ、木の名前から決める
  const pick = Number.isInteger(toneIndex) && toneIndex >= 0 && toneIndex < LEAF_AUTUMN.length
    ? toneIndex : Math.floor(seededRandom(`${seed}:autumn`)() * LEAF_AUTUMN.length)
  const toneHex = LEAF_AUTUMN[pick]
  const full = stage >= 2 && stage <= 5
  for (const mesh of crowns) {
    if (!full) {
      mesh.visible = false // 形は、枝と葉を置く場所を決める足場として残す
    } else if (mesh.geometry.attributes.color) {
      mesh.geometry = tintedCrown(mesh.geometry, stage, toneHex)
    } else if (stage !== 3) {
      mesh.material = toon(seasonCrownColor(new THREE.Color(), mesh.material.color, stage, new THREE.Color(toneHex)).getHex(), { flatShading: true })
    }
  }
  if (!full) {
    addBareBranches(group, crowns, seed, size, rime && stage === 0)
    if (stage === 1) addYuzuLeaves(group, `${seed}:bud`, LEAF_BUD)
    if (stage === 6) addYuzuLeaves(group, `${seed}:last`, { count: 170, tones: [toneHex, toneHex, toneHex, LEAF_AUTUMN[2], LEAF_FALLEN[2]], size: 0.85, lean: 0.4 })
  }
  else if (leafy) addYuzuLeaves(group, `${seed}:crown`, { count: SOFT_GPU ? 500 : 2400, tones: crownLeafTones(stage, toneHex), size: 0.8, lean: 0.16, mat: { flatShading: false } })
  // 桜の花の間は、去年の茶色い落ち葉を描かない（木の下には花びらが散る）
  // fallenLeft は、柚月が持っていった分を引いた割合（main.lua「落ち葉の山」の節）。葉を置く順は種から決まっているので、同じ葉が減る
  const fallen = noFallen ? 0 : Math.round((stage === 6 ? 90 : stage === 5 ? 26 : stage === 0 ? 46 : 0) * fallenLeft)
  if (fallen) addFallenLeaves(group, seed, fallen, stage === 0 ? LEAF_FALLEN : [toneHex, toneHex, toneHex, LEAF_AUTUMN[2], LEAF_FALLEN[0], LEAF_FALLEN[2]], size)
}

// 花の大きさ（半径）・数・間隔（間隔は花の半径の何倍か）。絵を見て決めた値
const BLOSSOM_SIZE = { flower: 0.27, bud: 0.085, flowers: 62, buds: 52, gap: 2.0 }
// 柚子の花（main.lua「柚子の実と芽」の節が、木の属性 Blossom に載せる。1 つぼみ・2 花）。
// 茂みの外から中へ光線を当てて、茂みの面に花を置く（場所は木の名前から決まる。同じ木なら同じ絵）。
// 描く回数を増やさないよう、白い花びらと黄色い芯をそれぞれ一つにまとめる（InstancedMesh）。
// 本物の柚子の花は、白い花びら 5 枚の星の形に、黄色い芯。その形のまま描く。
// 最初は丸い白い粒を 3 つずつ寄せて付けていて、花ではなくカビや虫の卵に見えた（カノン 2026-11-22「病気っぽくて気持ち悪い」
// 「本物は可愛い花だよ」）。丸い粒・寄せたかたまり・ばらばらの大きさ・まばらな付き方に戻さないこと。
// 実物の花は実よりずっと小さいが、そのままの大きさでは花びらの形が絵に写らないので、実と同じくらいの大きさで描く
const BLOSSOM_GEO = new THREE.SphereGeometry(1, 7, 5) // つぼみと、花の芯
// 花びら 5 枚の花（半径 1・+Z が表）。花びらの先をほんの少し持ち上げた、ごく浅い皿の形。
// 深い皿にして茂みから浮かせると、横から見えた花が、羽を広げた虫に見える（試しの庭の絵で見た）。
// 花びらは細長く、間をあける（本物の柚子の花。幅は長さの 3 分の 1 ほど）。丸く太い花びらにすると、
// 柚子ではなく別の花に見える（カノン 2026-11-22「花びら、まるっこすぎる。細くならん？」）
const BLOSSOM_PETAL = [[0.2, 0.085], [0.5, 0.17], [0.8, 0.14], [0.95, 0.07]] // 花びらの縁（片側）: [先への距離, 幅の半分]
const BLOSSOM_FLOWER_GEO = (() => {
  const pos = [0, 0, 0]
  const put = (a, along, across) => {
    const x = Math.cos(a) * along - Math.sin(a) * across
    const y = Math.sin(a) * along + Math.cos(a) * across
    pos.push(x, y, 0.14 * (x * x + y * y))
  }
  for (let k = 0; k < 5; k += 1) {
    const a = (k / 5) * Math.PI * 2
    put(a - Math.PI / 5, 0.13, 0) // 花びらと花びらの間の切れ込み
    for (const [along, half] of BLOSSOM_PETAL) put(a, along, -half)
    put(a, 1, 0) // 花びらの先
    for (const [along, half] of [...BLOSSOM_PETAL].reverse()) put(a, along, half)
  }
  const N = pos.length / 3 - 1
  const index = []
  for (let i = 0; i < N; i += 1) index.push(0, 1 + i, 1 + ((i + 1) % N))
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.setIndex(index)
  geo.computeVertexNormals()
  return geo
})()
const BLOSSOM_FRONT = new THREE.Vector3(0, 0, 1)
function addYuzuBlossoms(group, seed, stage) {
  group.updateWorldMatrix(true, true)
  const meshes = []
  group.traverse((child) => { if (child.isMesh && !child.userData.yuzuBlossom) meshes.push(child) })
  if (!meshes.length) return
  // 茂みの広がりも、光線の向きも、木の中の座標で決める（庭の座標で決めると、回して植え替えた木を描き直したときに、
  // 同じ木なのに別の枝に花が付く。Codex 1 巡目）。光線を当てるときだけ、庭の座標へ直す
  const toLocal = group.matrixWorld.clone().invert()
  const box = new THREE.Box3()
  const part = new THREE.Box3()
  const rel = new THREE.Matrix4()
  for (const mesh of meshes) {
    if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox()
    box.union(part.copy(mesh.geometry.boundingBox).applyMatrix4(rel.multiplyMatrices(toLocal, mesh.matrixWorld)))
  }
  if (box.isEmpty()) return
  const height = box.max.y - box.min.y
  const target = new THREE.Vector3((box.min.x + box.max.x) / 2, box.min.y + height * 0.68, (box.min.z + box.max.z) / 2)
  const reach = box.getSize(new THREE.Vector3()).length()
  const rand = seededRandom(`${seed}:blossom`)
  const flower = stage >= 2
  // 大きさと数は茂みの広さに合わせる（芽から育った小さな木は、庭の木の半分ほどの幅）
  const width = Math.max(box.max.x - box.min.x, box.max.z - box.min.z)
  const small = Math.min(1, Math.max(0.7, width / 6))
  const radius = (flower ? BLOSSOM_SIZE.flower : BLOSSOM_SIZE.bud) * small
  const want = Math.round((flower ? BLOSSOM_SIZE.flowers : BLOSSOM_SIZE.buds) * Math.min(1, Math.max(0.4, (width / 6) ** 2)))
  const gap = (flower ? BLOSSOM_SIZE.flower : BLOSSOM_SIZE.bud * 2) * small * BLOSSOM_SIZE.gap // 花どうしの間（重ねない・寄せない）
  const lift = 0.12 * small // 茂みの面から浮かせる高さ（まわりの葉の上に出る）
  const ray = new THREE.Raycaster()
  const dir = new THREE.Vector3()
  const from = new THREE.Vector3()
  const toward = new THREE.Vector3()
  const side = new THREE.Vector3()
  const up = new THREE.Vector3()
  const probe = new THREE.Vector3()
  // 木の中の座標の点が、外（dir の向き）から見て、茂みに隠れずに見えているか
  const open = (point) => {
    group.localToWorld(from.copy(point).addScaledVector(dir, reach))
    group.localToWorld(toward.copy(point))
    const far = from.distanceTo(toward)
    ray.set(from, toward.sub(from).normalize())
    const hit = ray.intersectObjects(meshes, false)[0]
    return !hit || hit.distance > far - 0.01
  }
  const spots = []
  for (let i = 0; i < 600 && spots.length < want; i += 1) {
    // 5 つに 1 つは下の面に付ける（木のそばで見上げた絵に、花が入るように）。残りは横と上（離れて見た絵に写る側）
    const low = rand() < 0.2
    const y = low ? -0.8 + rand() * 0.55 : Math.min(1, -0.25 + rand() * 1.2)
    const a = rand() * Math.PI * 2
    const r = Math.sqrt(Math.max(0, 1 - y * y))
    const roll = rand() * Math.PI * 2
    const tiltA = rand() * Math.PI * 2
    const tilt = rand() * 0.25
    dir.set(Math.cos(a) * r, y, Math.sin(a) * r)
    group.localToWorld(from.copy(target).addScaledVector(dir, reach))
    group.localToWorld(toward.copy(target))
    ray.set(from, toward.sub(from).normalize())
    const hit = ray.intersectObjects(meshes, false)[0]
    if (!hit || !hit.face) continue
    const at = group.worldToLocal(hit.point.clone())
    if (at.y < box.min.y + height * 0.42) continue // 幹には付けない
    // 花は、当たった面にほぼ沿わせて（少しだけ外へ起こして）置く
    const out = hit.face.normal.clone().transformDirection(hit.object.matrixWorld).transformDirection(toLocal)
    if (out.dot(dir) < 0.2) continue // 横から見える面には付けない（薄い線にしか写らない）
    out.multiplyScalar(0.7).addScaledVector(dir, 0.3).normalize()
    side.set(-out.z, 0, out.x)
    if (side.lengthSq() < 1e-4) side.set(1, 0, 0)
    side.normalize()
    up.crossVectors(out, side).normalize()
    out.addScaledVector(side, Math.cos(tiltA) * tilt).addScaledVector(up, Math.sin(tiltA) * tilt).normalize()
    at.addScaledVector(out, lift)
    if (spots.some((s) => s.at.distanceTo(at) < gap)) continue
    // となりの茂みに半分埋もれる場所には付けない（花びらの端の 4 か所が、外から見えていること）
    let clear = true
    for (const [u, v] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      probe.copy(at).addScaledVector(side, u * radius * 0.9).addScaledVector(up, v * radius * 0.9).addScaledVector(out, lift)
      if (!open(probe)) { clear = false; break }
    }
    if (!clear) continue
    spots.push({ at: at.clone(), out: out.clone(), roll })
  }
  group.userData.yuzuSpots = spots.map((spot) => ({ at: spot.at, r: radius * 1.1 })) // 葉を空ける場所（addYuzuLeaves）
  if (!spots.length) return
  const petalMat = toon(flower ? 0xffffff : 0xf6f1e4, { emissive: 0x6c6c66, emissiveIntensity: 0.55, noSnow: true, side: THREE.DoubleSide })
  const petals = new THREE.InstancedMesh(flower ? BLOSSOM_FLOWER_GEO : BLOSSOM_GEO, petalMat, spots.length)
  const centers = flower ? new THREE.InstancedMesh(BLOSSOM_GEO, toon(0xf6c33a, { emissive: 0x6a4a00, emissiveIntensity: 0.4, noSnow: true }), spots.length) : null
  const m = new THREE.Matrix4()
  const q = new THREE.Quaternion()
  const spin = new THREE.Quaternion()
  const p = new THREE.Vector3()
  const s = new THREE.Vector3()
  spots.forEach((spot, i) => {
    // 花の表（+Z）を外へ向けて、その軸のまわりに好きな角度だけ回す
    q.setFromUnitVectors(BLOSSOM_FRONT, spot.out).multiply(spin.setFromAxisAngle(BLOSSOM_FRONT, spot.roll))
    if (flower) s.set(radius, radius, radius)
    else s.set(radius, radius, radius * 1.45) // つぼみは、外へ向いた卵の形
    petals.setMatrixAt(i, m.compose(spot.at, q, s))
    if (centers) {
      s.set(radius * 0.3, radius * 0.3, radius * 0.12) // 芯は平たく（横から見て、出っぱらない）
      p.copy(spot.at).addScaledVector(spot.out, radius * 0.03)
      centers.setMatrixAt(i, m.compose(p, q, s))
    }
  })
  petals.instanceMatrix.needsUpdate = true
  petals.userData.yuzuBlossom = true
  group.add(petals)
  if (centers) {
    centers.instanceMatrix.needsUpdate = true
    centers.userData.yuzuBlossom = true
    group.add(centers)
  }
  group.userData.yuzuBlossoms = centers ? [petals, centers] : [petals] // 後片付け用の控え（disposeYuzuBlossoms）
}
// 柚子の木の葉（カノン 2026-11-22「柚子の木がそもそもキモイ説あるな。ローポリの範囲でもうちょいなんとかならんか」）。
// 庭の木は、つるんとした丸い玉を寄せた形で、実や花を付けると、風船に物を貼ったように見えた。
// 柚子の木だけ、玉の色を濃い緑にして、その上に先のとがった葉を重ねる（柚子は冬も葉が落ちない。一年じゅう付ける）。
// 花の場所（addYuzuBlossoms が控えた yuzuSpots）のまわりは空けて、花が葉に埋もれないようにする
const YUZU_LEAF = { count: 2600, tones: [0x4fa043, 0x5cb04c, 0x46963f, 0x5cb04c, 0x4fa043, 0x78c65c], size: 0.74, lean: 0.12 }
// 葉 1 枚: 付け根が原点、先が +Y（長さ 1）。丸みのある卵の形で、先だけ少しとがる。真ん中を少しくぼませる。表は +Z。
// 先のとがった細い葉を立てて付けると、とげだらけの木に見えた（試しの庭の絵で見た）。丸い葉を、面に寝かせて重ねる
const YUZU_LEAF_GEO = (() => {
  const rim = [[0, 0], [0.26, 0.18], [0.36, 0.48], [0.24, 0.8], [0, 1], [-0.24, 0.8], [-0.36, 0.48], [-0.26, 0.18]]
  const pos = [0, 0.48, -0.05]
  for (const [x, y] of rim) pos.push(x, y, 0.03)
  const index = []
  for (let i = 0; i < rim.length; i += 1) index.push(0, 1 + i, 1 + ((i + 1) % rim.length))
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.setIndex(index)
  geo.computeVertexNormals()
  return geo
})()
// 桜（本体が木の属性 Sakura に載せる。main.lua「木の一年」の節の SAKURA_CALENDAR。1 つぼみ・2 花・3 散り・4 花びらが残る）。
// 枝（葉の無い木の姿）の上に、茂みの形を足場にして花を置く。花びらは木の下の地面に散る
const SAKURA_GEO = (() => {
  // 丸みのある花びら 5 枚の花（半径 1・+Z が表）
  const N = 40
  const pos = [0, 0, 0]
  for (let i = 0; i < N; i += 1) {
    const t = (i / N) * Math.PI * 2
    const r = 0.4 + 0.6 * Math.sqrt(Math.abs(Math.cos(t * 2.5)))
    pos.push(Math.cos(t) * r, Math.sin(t) * r, 0.1 * r * r)
  }
  const index = []
  for (let i = 0; i < N; i += 1) index.push(0, 1 + i, 1 + ((i + 1) % N))
  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))
  geo.setIndex(index)
  geo.computeVertexNormals()
  return geo
})()
const SAKURA_PINK = [0xffe3ec, 0xf9c6d6, 0xffd2e0, 0xfbb4c9]
const SAKURA_BUD = { count: 320, tones: [0xe889a8, 0xd9708f, 0xf2a7bf], size: 0.17, lean: 0.3, geo: BLOSSOM_GEO }
// 花は自分でも少し光らせる（裏を向いた花が、芝の照り返しで灰緑にくすんで見えた）
const SAKURA_MAT = { emissive: 0xf2a9c0, emissiveIntensity: 0.3 }
const SAKURA_BLOOM = { count: 1250, tones: SAKURA_PINK, size: 0.46, lean: 0.25, geo: SAKURA_GEO, mat: SAKURA_MAT }
const SAKURA_LAST = { count: 260, tones: SAKURA_PINK, size: 0.42, lean: 0.25, geo: SAKURA_GEO, mat: SAKURA_MAT }
function dressSakura(group, seed, stage, size) {
  if (stage === 1) addYuzuLeaves(group, `${seed}:sakurabud`, SAKURA_BUD)
  else if (stage === 2) addYuzuLeaves(group, `${seed}:sakura`, SAKURA_BLOOM)
  else if (stage === 3) addYuzuLeaves(group, `${seed}:sakura`, SAKURA_LAST)
  // 花びらは、実物より大きく描く（そのままの大きさでは、絵に写らない）
  const petals = stage === 2 ? 70 : stage === 3 ? 340 : stage === 4 ? 170 : 0
  if (petals) addFallenLeaves(group, `${seed}:petal`, petals, SAKURA_PINK, size, 0.85, 4.4)
}

// 小物の形（tree_N.glb）の茂みの色を、濃い緑に替える。形は 3 種類を使い回しているので、柚子の木の分だけ写しを作る
const yuzuDeepGeo = new WeakMap()
function deepenYuzuCrown(model) {
  model.traverse((child) => {
    if (!child.isMesh || !child.geometry?.attributes?.color) return
    let geo = yuzuDeepGeo.get(child.geometry)
    if (!geo) {
      geo = child.geometry.clone()
      const col = geo.attributes.color
      for (let i = 0; i < col.count; i += 1) {
        const r = col.getX(i), g = col.getY(i), b = col.getZ(i)
        if (g > r * 1.15 && g > b * 1.15) { // 緑の所（茂み）だけ。幹はそのまま
          const f = Math.min(1.25, g / 0.5)
          col.setXYZ(i, 0.05 * f, 0.24 * f, 0.045 * f)
        }
      }
      col.needsUpdate = true
      yuzuDeepGeo.set(child.geometry, geo)
    }
    child.geometry = geo
  })
}
function addYuzuLeaves(group, seed, opts = YUZU_LEAF) {
  group.updateWorldMatrix(true, true)
  const meshes = []
  group.traverse((child) => { if (child.isMesh && !child.userData.yuzuBlossom) meshes.push(child) })
  if (!meshes.length) return
  const toLocal = group.matrixWorld.clone().invert()
  const box = new THREE.Box3()
  const part = new THREE.Box3()
  const rel = new THREE.Matrix4()
  for (const mesh of meshes) {
    if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox()
    box.union(part.copy(mesh.geometry.boundingBox).applyMatrix4(rel.multiplyMatrices(toLocal, mesh.matrixWorld)))
  }
  if (box.isEmpty()) return
  const height = box.max.y - box.min.y
  const target = new THREE.Vector3((box.min.x + box.max.x) / 2, box.min.y + height * 0.68, (box.min.z + box.max.z) / 2)
  const reach = box.getSize(new THREE.Vector3()).length()
  const rand = seededRandom(`${seed}:leaf`)
  const width = Math.max(box.max.x - box.min.x, box.max.z - box.min.z)
  // 芽から育った小さな木は、葉を少し小さくして、茂みの広さに見合う枚数にする（葉の重なり具合を、庭の木とそろえる）
  const small = Math.min(1, Math.max(0.6, width / 6))
  const want = Math.round(opts.count * Math.min(1, (width / 6) ** 2) / (small * small))
  const avoid = group.userData.yuzuSpots || []
  const ray = new THREE.Raycaster()
  const dir = new THREE.Vector3()
  const from = new THREE.Vector3()
  const toward = new THREE.Vector3()
  const t = new THREE.Vector3()
  const d = new THREE.Vector3()
  const z = new THREE.Vector3()
  const x = new THREE.Vector3()
  const m = new THREE.Matrix4()
  const s = new THREE.Vector3()
  const tone = new THREE.Color()
  const leaves = new THREE.InstancedMesh(opts.geo || YUZU_LEAF_GEO, toon(0xffffff, { side: THREE.DoubleSide, flatShading: true, ...(opts.mat || {}) }), want)
  let n = 0
  for (let i = 0; i < want * 3 && n < want; i += 1) {
    const y = -0.85 + rand() * 1.85
    const a = rand() * Math.PI * 2
    const r = Math.sqrt(Math.max(0, 1 - y * y))
    const lean = 0.1 + rand() * 0.3 + (1 - small) * 0.6 + opts.lean // 小さな木は玉が 1 つでつるんとしているので、葉を多めに起こす
    const len = (0.42 + rand() * 0.2) * small * opts.size
    const wide = 0.85 + rand() * 0.3
    const pick = Math.floor(rand() * opts.tones.length)
    t.set(rand() - 0.5, rand() - 0.5 - 0.2, rand() - 0.5) // 葉の向き。少し下向きに寄せる
    dir.set(Math.cos(a) * r, y, Math.sin(a) * r)
    group.localToWorld(from.copy(target).addScaledVector(dir, reach))
    group.localToWorld(toward.copy(target))
    ray.set(from, toward.sub(from).normalize())
    const hit = ray.intersectObjects(meshes, false)[0]
    if (!hit || !hit.face) continue
    const at = group.worldToLocal(hit.point.clone())
    if (at.y < box.min.y + height * (opts.low ?? 0.42)) continue // 幹には付けない
    if (avoid.some((spot) => spot.at.distanceTo(at) < spot.r)) continue // 花のまわりは空ける
    const out = hit.face.normal.clone().transformDirection(hit.object.matrixWorld).transformDirection(toLocal)
    t.addScaledVector(out, -t.dot(out)) // 茂みの面に沿った向きだけ残す
    if (t.lengthSq() < 1e-4) continue
    d.copy(t.normalize()).addScaledVector(out, lean).normalize() // 面から少し起こす
    z.copy(out).addScaledVector(d, -out.dot(d)).normalize()
    x.crossVectors(d, z)
    m.makeBasis(x, d, z).scale(s.set(len * wide, len, len)).setPosition(at.addScaledVector(out, 0.02))
    leaves.setMatrixAt(n, m)
    leaves.setColorAt(n, tone.setHex(opts.tones[pick]))
    n += 1
  }
  leaves.count = n
  leaves.instanceMatrix.needsUpdate = true
  if (leaves.instanceColor) leaves.instanceColor.needsUpdate = true
  leaves.receiveShadow = true
  leaves.userData.yuzuBlossom = true // 光線を当てる相手から外す印（花と同じ）
  group.add(leaves)
  group.userData.yuzuBlossoms = [...(group.userData.yuzuBlossoms || []), leaves] // 後片付け用の控え
}
// 木を外す・作り直す前に、花のまとまり（InstancedMesh）が持つ描画用の領域を返す（Codex 1 巡目）。
// 形（BLOSSOM_GEO）と塗りは、ほかの木と使い回しているので返さない。
// 花を付けた木が持つ控えだけを見る（花の無い木や、木ではない物では、何もしないですぐ戻る。Codex 2 巡目）
function disposeYuzuBlossoms(obj) {
  const own = obj?.userData?.ownGeos // 単純な形の木が、木ごとに作った幹と茂みの形（buildTree）
  if (own) {
    for (const geo of own) geo.dispose()
    obj.userData.ownGeos = null
  }
  const list = obj?.userData?.yuzuBlossoms
  if (!list) return
  for (const mesh of list) mesh.dispose()
  obj.userData.yuzuBlossoms = null
}

// 丸い形の集まり（木の茂み・茂み・岩）の、外に出ている上の面に雪を載せる
function addTopSnow(group, meshes, seed, opts) {
  group.updateWorldMatrix(true, true)
  const inv = group.matrixWorld.clone().invert()
  meshes.forEach((mesh, i) => {
    const shell = snowShell(mesh.geometry, `${seed}:${i}`, { ...opts, matrix: inv.clone().multiply(mesh.matrixWorld) })
    if (shell) group.add(shell)
  })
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
  const bushBlobs = [...group.children]
  for (const blob of bushBlobs) blob.material = toon(0x3f8a38)
  addYuzuLeaves(group, `${seed}:bush`, { count: 3600, tones: [0x5fae48, 0x6cbc52, 0x55a040, 0x7cc95f], size: 0.42, lean: 0.25, low: 0.08 })
  addTopSnow(group, bushBlobs, seed, { height: 0.3, patch: 0.22, from: 0.15, to: 0.6 })
  for (let i = 0; i < 6; i += 1) {
    const dot = hideInSnow(new THREE.Mesh(FLOWER_PETAL_GEO, toon(rand() < 0.5 ? 0xffffff : 0xffb3c7)))
    const a = rand() * Math.PI * 2
    dot.position.set(Math.cos(a) * size[0] * 0.4, rand() * size[1] * 0.4, Math.sin(a) * size[2] * 0.4)
    group.add(dot)
  }
  return group
}

// 角の取れた石（半径 1）
const pebbleCache = new Map()
function pebbleGeometry(seed) {
  if (!pebbleCache.has(seed)) {
    const geo = new THREE.SphereGeometry(1, 20, 14)
    const p = geo.attributes.position
    const n = makeNoise(`${seed}:pebble`)
    for (let i = 0; i < p.count; i += 1) {
      const x = p.getX(i); const y = p.getY(i); const z = p.getZ(i)
      const k = 0.8 + 0.38 * n(x * 0.9 + y * 0.5 + 4, z * 0.9 - y * 0.6 + 4)
      p.setXYZ(i, x * k, y * k, z * k)
    }
    geo.computeVertexNormals()
    pebbleCache.set(seed, geo)
  }
  return pebbleCache.get(seed)
}
// 水: 縁は明るく真ん中は深い青。細かいさざ波で空の光が揺れる
let waterMat = null
function waterMaterial() {
  if (waterMat) return waterMat
  waterMat = new THREE.MeshStandardMaterial({ color: 0x4fa6d8, roughness: 0.16, metalness: 0 })
  waterMat.onBeforeCompile = (shader) => {
    shader.uniforms.uSkyTop = WATER_SKY.top
    shader.uniforms.uSkyLow = WATER_SKY.low
    shader.vertexShader = shader.vertexShader.replace('#include <common>', '#include <common>\nvarying vec3 vLocalP;\nvarying vec3 vWorldP;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvLocalP = position;\nvWorldP = (modelMatrix * vec4(position, 1.0)).xyz;')
    shader.fragmentShader = shader.fragmentShader.replace('#include <common>', `#include <common>
varying vec3 vLocalP;
varying vec3 vWorldP;
uniform vec3 uSkyTop;
uniform vec3 uSkyLow;
${NOISE_GLSL}`)
      .replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
float rr = length(vLocalP.xz);
diffuseColor.rgb = mix(vec3(0.03, 0.20, 0.36), vec3(0.17, 0.46, 0.55), smoothstep(0.35, 1.0, rr + (snowNoise(vWorldP.xz * 1.3) - 0.5) * 0.25));
vec2 wq = vWorldP.xz * vec2(1.6, 3.4);
float w0 = snowNoise(wq) + 0.5 * snowNoise(wq * 2.7);
vec2 wg = vec2(snowNoise(wq + vec2(0.2, 0.0)) + 0.5 * snowNoise((wq + vec2(0.2, 0.0)) * 2.7) - w0, snowNoise(wq + vec2(0.0, 0.2)) + 0.5 * snowNoise((wq + vec2(0.0, 0.2)) * 2.7) - w0);
vec3 wwn = normalize(vec3(-wg.x * 0.16, 1.0, -wg.y * 0.16));
normal = normalize((viewMatrix * vec4(wwn, 0.0)).xyz);`)
      .replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
{ // 空の映り込み（浅い角度ほど強い）
  vec3 vd = normalize(cameraPosition - vWorldP);
  float fres = 0.03 + 0.97 * pow(1.0 - max(0.0, dot(vd, wwn)), 4.0);
  vec3 rd = reflect(-vd, wwn);
  totalEmissiveRadiance += mix(uSkyLow, uSkyTop, smoothstep(0.0, 0.7, rd.y)) * fres * 0.8;
}`)
  }
  return waterMat
}
const WATER_SKY = { top: { value: new THREE.Color(0x9cc8f0) }, low: { value: new THREE.Color(0xe6f0fa) } }

function buildPond(size, seed, padsAttr) {
  const group = new THREE.Group()
  const rand = seededRandom(seed)
  const rx = size[0] / 2
  const rz = size[2] / 2
  // 水は透かさない（透かすと下の芝生の格子が水の中に見えていた。2026-11-07 カノン）。雪も積もらせない
  const water = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 0.06, 72), waterMaterial())
  water.scale.set(rx, 1, rz)
  water.receiveShadow = true
  group.add(water)
  const stones = 30
  for (let i = 0; i < stones; i += 1) {
    const a = ((i + (rand() - 0.5) * 0.35) / stones) * Math.PI * 2
    const s = 0.4 + rand() * 0.26
    const geo = pebbleGeometry(`${seed}:${i % 7}`)
    const stone = shadowed(new THREE.Mesh(geo, toon([0xc9c3b8, 0xb5afa6, 0xd6cfc2, 0xa9a59f][Math.floor(rand() * 4)])))
    const out = (rand() - 0.3) * 0.16
    stone.position.set(Math.cos(a) * (rx + 0.2 + out), 0.05, Math.sin(a) * (rz + 0.2 + out))
    stone.scale.set(s * 1.25, s * 0.62, s)
    stone.rotation.y = -a + Math.PI / 2 + (rand() - 0.5) * 0.5
    group.add(stone)
    const cap = snowCap(s * 2.1, s * 1.7, `${seed}:cap${i}`, { k: 0.85, over: 0, round: true })
    cap.position.set(stone.position.x, 0.05 + s * 0.42, stone.position.z)
    cap.rotation.y = stone.rotation.y
    group.add(cap)
  }
  // 睡蓮の葉。場所は、庭の台本が池の属性 Pads（"x,z;x,z;…"。池の真ん中から見た場所）で渡す（2026-11-17。
  // 庭に来るカエルが葉の上に乗るので、台本と絵で同じ場所にする。main.lua の池の行）。
  // 属性が無いとき（古い台本）は、重ならないように置く（池の縁の石にもかからない内側で、ほかの葉と葉一枚分以上あける）
  const PAD_R = 0.45
  const pads = []
  for (const m of String(padsAttr || '').matchAll(/(-?[0-9.]+),(-?[0-9.]+)/g)) {
    const x = Number(m[1])
    const z = Number(m[2])
    if (Number.isFinite(x) && Number.isFinite(z)) pads.push([x, z, null]) // 数字として読めない組は捨てる（台本の側も同じ）
  }
  const given = pads.length > 0
  for (let tries = 0; !given && pads.length < 4 && tries < 200; tries += 1) {
    const x = (rand() * 2 - 1) * (rx - 1.0)
    const z = (rand() * 2 - 1) * (rz - 1.0)
    if ((x / (rx - 0.9)) ** 2 + (z / (rz - 0.9)) ** 2 > 1) continue
    if (pads.some(([px, pz]) => Math.hypot(px - x, pz - z) < PAD_R * 2 + 0.35)) continue
    // 葉の向きも、置くたびにここで引く（前と同じ順。あとでまとめて引くと、次の葉の場所に使う乱数がずれて、並びが変わる）
    pads.push([x, z, rand() * Math.PI * 2])
  }
  for (const [x, z, rot] of pads) {
    const pad = new THREE.Mesh(new THREE.CylinderGeometry(PAD_R, PAD_R, 0.04, 14, 1, false, 0.3, Math.PI * 1.8), toon(0x5fbf63))
    pad.position.set(x, 0.06, z)
    pad.rotation.y = rot === null ? rand() * Math.PI * 2 : rot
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
// 物置: 家とそろいの板壁・瓦・白い枠。0.62 倍に縮めた座標で組む（板の幅も瓦も、家より細かくなる）
function buildShed(size) {
  const group = new THREE.Group()
  const K = 0.62 * (size[1] > 4 ? 1.45 : 1) // 大きい物置は、板や瓦も家に近い大きさにする
  const roofH = 0.95 * (size[0] / 3)
  const body = new THREE.Group()
  body.scale.setScalar(K)
  group.add(body)
  const [w, h, d] = size.map((v) => v / K)
  const G = -h / 2
  const batch = makeBatch()
  const box = (mat, s, p, o) => (SOFT_GPU ? batch.add(UNIT_BOX, mat, s, p, o) : batch.add(softBox(s), mat, [1, 1, 1], p, o))
  const wall = houseMaterial('boards', 0xeecf92)
  const white = toon(0xf5eee0)
  const timbers = SOFT_GPU ? null : makeTimbers('shed', TRIM_PAINT) // 母屋と同じ、塗った木
  const wood = (s, p, o) => (timbers ? timbers.add(s, p, o) : box(white, s, p, o))
  const stone = houseMaterial('stone', 0xc4b19a)
  const iron = softMaterial({ color: 0x3b3532, roughness: 0.5, metalness: 0.3 })
  // 屋根の面は、前の屋根（軒の張り出し 0.25・高さ 0.95）と同じ所に置く
  const over = (0.25 * (size[0] / 3)) / K
  const tanP = roofH / (size[0] / 2 + over * K)
  const cosP = Math.cos(Math.atan(tanP)); const sinP = Math.sin(Math.atan(tanP))
  const ridgeY = h / 2 + roofH / K - 0.12
  const eaveY = ridgeY - (w / 2) * tanP - 0.08 - G
  const geo = new THREE.ExtrudeGeometry(gableShape(w / 2, eaveY, (w / 2) * tanP), { depth: d, bevelEnabled: false })
  geo.translate(0, G, -d / 2)
  body.add(shadowed(new THREE.Mesh(geo, wall)))
  box(stone, [w + 0.2, 0.42, d + 0.2], [0, G + 0.21, 0])
  for (const s of [-1, 1]) {
    wood([w + 0.12, 0.2, 0.12], [0, G + 0.5, s * (d / 2 + 0.04)])
    wood([0.12, 0.2, d + 0.12], [s * (w / 2 + 0.04), G + 0.5, 0])
    wood([w + 0.1, 0.2, 0.1], [0, G + eaveY, s * (d / 2 + 0.04)])
    for (const z of [-1, 1]) {
      wood([0.3, eaveY - 0.4, 0.1], [s * (w / 2 - 0.1), G + 0.4 + (eaveY - 0.4) / 2, z * (d / 2 + 0.04)])
      wood([0.1, eaveY - 0.4, 0.3], [s * (w / 2 + 0.04), G + 0.4 + (eaveY - 0.4) / 2, z * (d / 2 - 0.1)])
    }
  }
  const mats = { tile: tileMaterial(), under: houseMaterial('boards', 0xe6d3ab), trim: white, group: body, snow: { thick: 2.2 }, timbers, slim: 1.05 }
  const ridge = new THREE.Vector3(0, ridgeY, 0)
  const len = d + over * 2
  for (const sx of [1, -1]) addRoofSlope(batch, mats, { ridge, along: new THREE.Vector3(0, 0, 1), down: new THREE.Vector3(sx * cosP, -sinP, 0), len, run: (w / 2 + over) / cosP, seed: `shed${sx}` })
  if (timbers) {
    const gap = toon(0x5b4a3a, { noSnow: true })
    for (const sz of [-1, 1]) {
      box(gap, [0.02, 0.252 / cosP - 0.03, 0.03], [0, ridgeY - 0.105 / cosP, sz * (len / 2 - 0.004)])
      box(gap, [0.02, 0.12 / cosP - 0.03, 0.03], [0, ridgeY + 0.05 / cosP, sz * (len / 2 + 0.102)])
    }
  }
  const lie = new THREE.Quaternion().setFromUnitVectors(BRANCH_UP, new THREE.Vector3(0, 0, 1))
  const rand = seededRandom('shedridge')
  const n = Math.round(len / 0.55)
  for (let i = 0; i < n; i += 1) {
    const rr = i % 2 ? 0.34 : 0.38
    batch.add(RIDGE_TILE_GEO, tileMaterial(), [rr, (len / n) * 1.14, rr], [0, ridgeY + 0.12, -len / 2 + (i + 0.5) * (len / n)], { quat: lie, color: HOUSE_TILES[Math.floor(rand() * HOUSE_TILES.length)] })
  }
  body.add(capAt(null, 0, ridgeY + 0.22, 0, 0.42, len - 0.2, 'shed:ridge', { k: 1.6, over: 0.03 }))

  // 扉（-X の面＝庭の側）: 縦の板を、横木 2 本と筋かいで留めた木の扉
  const dh = h * (size[1] > 4 ? 0.88 : 0.74); const dw = d * (size[1] > 4 ? 0.4 : 0.46)
  const o = { frame: new THREE.Matrix4().makeRotationY(-Math.PI / 2).setPosition(-w / 2, G + 0.12, 0) } // 絵の右が +Z、手前が -X
  const teal = paintMaterial(0x2f8079, 'y', 0.5)
  box(toon(0x1d5550, { noSnow: true }), [dw, dh, 0.04], [0, dh / 2, 0.03], o)
  const planks = 5
  for (let i = 0; i < planks; i += 1) box(teal, [dw / planks - 0.025, dh, 0.1], [-dw / 2 + (i + 0.5) * (dw / planks), dh / 2, 0.07], o)
  const batten = paintMaterial(0x286f69, 'x', 0.5)
  for (const y of [0.17, 0.83]) box(batten, [dw - 0.12, 0.26, 0.08], [0, dh * y, 0.14], o)
  const diag = Math.hypot(dw - 0.4, dh * 0.66 - 0.2)
  box(batten, [diag, 0.22, 0.07], [0, dh / 2, 0.135], { ...o, quat: new THREE.Quaternion().setFromEuler(new THREE.Euler(0, 0, Math.atan2(dh * 0.66 - 0.2, dw - 0.4))) })
  for (const s of [-1, 1]) wood([0.24, dh + 0.1, 0.16], [s * (dw / 2 + 0.13), dh / 2 + 0.02, 0.08], o)
  wood([dw + 0.62, 0.28, 0.2], [0, dh + 0.17, 0.1], o)
  for (const y of [0.17, 0.83]) box(iron, [0.62, 0.09, 0.04], [-dw / 2 + 0.36, dh * y, 0.2], o)
  box(iron, [0.1, 0.42, 0.05], [dw / 2 - 0.22, dh * 0.5, 0.15], o)
  body.add(houseTube([[-w / 2 - 0.17, G + 0.12 + dh * 0.5 - 0.14, dw / 2 - 0.22], [-w / 2 - 0.3, G + 0.12 + dh * 0.5 - 0.1, dw / 2 - 0.22], [-w / 2 - 0.3, G + 0.12 + dh * 0.5 + 0.1, dw / 2 - 0.22], [-w / 2 - 0.17, G + 0.12 + dh * 0.5 + 0.14, dw / 2 - 0.22]], 0.035, iron))
  box(toon(0xcdb596), [0.7, 0.14, dw + 0.5], [-w / 2 - 0.4, G + 0.05, 0])

  // 小さな窓（+Z の面）: 白い枠に、十字の桟
  const ww = w * 0.34; const wh = h * 0.28; const wy = h * 0.1
  const glass = softMaterial({ color: 0x7f9fae, roughness: 0.18, metalness: 0.1 })
  const z = d / 2
  box(glass, [ww, wh, 0.04], [0, wy, z + 0.02])
  wood([0.08, wh, 0.08], [0, wy, z + 0.06])
  wood([ww, 0.08, 0.08], [0, wy, z + 0.06])
  for (const s of [-1, 1]) wood([0.2, wh + 0.1, 0.16], [s * (ww / 2 + 0.08), wy, z + 0.07])
  wood([ww + 0.5, 0.24, 0.18], [0, wy + wh / 2 + 0.1, z + 0.08])
  wood([ww + 0.6, 0.14, 0.34], [0, wy - wh / 2 - 0.07, z + 0.14])
  body.add(capAt(null, 0, wy - wh / 2, z + 0.18, ww + 0.4, 0.24, 'shed:sill', { k: 0.9, over: 0.02 }))
  if (timbers) timbers.build(body)
  batch.build(body)
  return group
}

// 柵: カノンの絵に合わせた、雨風に晒れた太い角材（当たり判定の箱より少し太く・高く見せる）
const FENCE_POST_GEO = new RoundedBoxGeometry(0.62, 1.85, 0.62, 2, 0.08)
function buildFencePost(size, seed = 'post') {
  const rand = seededRandom(`${seed}:post`)
  const group = new THREE.Group()
  const post = shadowed(new THREE.Mesh(FENCE_POST_GEO, woodMaterial(0x9a7552, 'y')))
  post.position.y = 0.125
  post.rotation.set((rand() - 0.5) * 0.05, (rand() - 0.5) * 0.12, (rand() - 0.5) * 0.05)
  post.scale.set(0.94 + rand() * 0.1, 0.95 + rand() * 0.09, 0.94 + rand() * 0.1)
  group.add(post)
  const cap = snowCap(0.6, 0.6, seed, { k: 1.05, over: 0.05 })
  cap.position.y = 0.125 + 1.85 / 2 * post.scale.y - 0.01
  cap.rotation.copy(post.rotation)
  group.add(cap)
  return group
}

function buildFenceRail(size, seed = 'rail') {
  const alongX = size[0] > size[2]
  const len = Math.max(size[0], size[2])
  const group = new THREE.Group()
  const geo = new RoundedBoxGeometry(alongX ? len : 0.2, 0.3, alongX ? 0.2 : len, 2, 0.06)
  group.add(shadowed(new THREE.Mesh(geo, woodMaterial(0xad8a66, alongX ? 'x' : 'z'))))
  const cap = snowCap(alongX ? len : 0.2, alongX ? 0.2 : len, seed, { k: 0.75, over: 0.035 })
  cap.position.y = 0.14
  group.add(cap)
  return group
}

function createGardenVisual(entity, role, size) {
  const seed = String(entity.attributes?.PropSeed || entity.name || entity.id)
  if (role === 'Meadow') return buildMeadow(size, seed)
  if (role === 'Lawn') return buildLawnTiles(size, seed)
  if (role === 'House') return buildHouse(size)
  if (role === 'Hidden') return new THREE.Group() // 当たり判定だけの部品（家の屋根のくさびなど）
  if (role === 'PathStone') {
    const mesh = new THREE.Mesh(pebbleGeometry(`path:${seed}`), toon(0xcfc6b6))
    mesh.scale.set(size[0] / 2, size[1] * 0.62, size[2] / 2)
    mesh.receiveShadow = true
    return mesh
  }
  if (role === 'FencePost') return buildFencePost(size, seed)
  if (role === 'FenceRail') return buildFenceRail(size, seed)
  if (role === 'Sign') {
    // 腕を +X（飛び石の側）へ向ける。板は両面同じ絵なので、反転ではなく回して向きを変える
    const outer = new THREE.Group()
    const sign = buildSign(size)
    sign.rotation.y = Math.PI
    outer.add(sign)
    return outer
  }
  if (role === 'GardenLamp') return buildGardenLamp(size)
  if (role === 'Tree') {
    const rand = seededRandom(`${seed}:prop`)
    const variant = Math.floor(rand() * 3)
    const yaw = rand() * Math.PI * 2
    // 柚子の花（属性 Blossom）。小物の形に差し替わる前の木にも、差し替わった後の木にも付ける
    const blossom = Number(entity.attributes?.Blossom) || 0
    // 柚子の木は、茂みを濃い緑にして葉を重ねる（addYuzuLeaves）
    const yuzu = entity.attributes?.Fruit === 'yuzu'
    // 柚子ではない庭の木は、季節で姿が替わる（属性 Leaf。届いていなければ夏の緑。dressSeasonTree）
    const leafAttr = typeof entity.attributes?.Leaf === 'number' ? entity.attributes.Leaf : NaN // 数でなければ夏の緑
    const leaf = yuzu || !Number.isFinite(leafAttr) ? 3 : Math.min(6, Math.max(0, Math.round(leafAttr)))
    // 桜（属性 Sakura。数で届かなければ 0）
    const sakura = !yuzu && typeof entity.attributes?.Sakura === 'number' ? Math.min(4, Math.max(0, Math.round(entity.attributes.Sakura))) : 0
    const dress = (g, trunks, crowns, leafy = true) => {
      if (blossom > 0) addYuzuBlossoms(g, seed, blossom)
      if (yuzu) {
        const blobs = []
        g.traverse((c) => { if (c.isMesh && !c.userData.yuzuBlossom) blobs.push(c) })
        addYuzuLeaves(g, seed)
        addTopSnow(g, blobs, seed, { height: 0.42, patch: 0.44, from: 0.42, to: 0.85, scale: 0.75 })
      }
      else dressSeasonTree(g, trunks, crowns, seed, leaf, size, Number(entity.attributes?.LeafTone), sakura > 0,
        typeof entity.attributes?.FallenLeft === 'number' ? Math.max(0, Math.min(1, entity.attributes.FallenLeft)) : 1, entity.attributes?.Rime === true, leafy)
      if (sakura > 0) dressSakura(g, seed, sakura, size) // 桜の花は、枝の姿の上に付ける
    }
    const tree = buildTree(size, seed)
    dress(tree, [tree.children[0]], tree.children.slice(1), false) // 形が届くまでの姿には、葉を重ねない（重いので）
    return useProp(tree, `tree_${variant}`, yaw, (g, model) => {
      if (yuzu || leaf === 3) deepenYuzuCrown(model)
      const parts = yuzu || leaf === 3 ? { trunks: [], crowns: [] } : splitTreeModel(model)
      if (!yuzu && leaf !== 3 && !parts.crowns.length) {
        // 小物の形を幹と茂みに分けられなかった（色や index の無い形・緑の所が無い形）。夏の茂みを残すと、
        // 木の説明（枝だけ・紅葉など）と絵が食い違うので、季節の姿にできる単純な形の木に戻す（Codex 1 巡目）
        g.clear()
        const plain = buildTree(size, seed)
        g.userData.ownGeos = plain.userData.ownGeos
        const kids = [...plain.children]
        for (const kid of kids) g.add(kid)
        dress(g, [kids[0]], kids.slice(1))
        return
      }
      dress(g, parts.trunks, parts.crowns)
    })
  }
  if (role === 'Bush') return buildBush(size, seed)
  if (role === 'FlowerBed') return buildFlowerBed(size, seed, entity.attributes?.FlowerKind || 'mixed')
  if (role === 'Pond') return buildPond(size, seed, entity.attributes?.Pads)
  if (role === 'Bench') {
    return useProp(buildBench(size), 'bench', 0, (g, model) => {
      model.scale.set(size[0] / 3.2, size[1] / 0.9, size[2] / 1.1)
      const seat = snowCap(size[0] - 0.5, size[2] * 0.72, `${seed}:seat`, { k: 0.8, over: 0 })
      seat.position.set(0, size[1] / 2 - 0.02, 0)
      g.add(seat)
    })
  }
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
    return useProp(group, 'rock', 0, (g, model) => {
      const parts = []
      model.traverse((c) => { if (c.isMesh) parts.push(c) })
      addTopSnow(g, parts, 'rock', { height: 0.34, patch: 0.1, from: 0.35, to: 0.8 })
    })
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
    const body = new THREE.Mesh(new THREE.BoxGeometry(sx * 0.96, sy * 0.96, sz * 0.96), woodMaterial(0xb98350, 'x'))
    body.castShadow = true
    body.receiveShadow = true
    group.add(body)
    const frameMat = woodMaterial(0x7a5434, 'y')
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

  // ---- 冬の庭（main.lua の「冬の庭」の節）: バケツ・ろうそく・氷の殻・つらら・雪の足あと ----
  if (role === 'Bucket') {
    // ブリキのバケツ。当たり判定の箱（0.8）の中に、口の広い筒を描く。中身は本体の属性 Ice
    // （empty / little 雨水が少し / half 雨水が半分ほど / water / thin / shell）
    const group = new THREE.Group()
    const h = size[1]
    const tin = toon(0xb4bfca, { noSnow: true, side: THREE.DoubleSide })
    const wall = new THREE.Mesh(new THREE.CylinderGeometry(h * 0.48, h * 0.36, h, 18, 1, true), tin)
    wall.castShadow = true
    group.add(wall)
    const bottom = new THREE.Mesh(new THREE.CircleGeometry(h * 0.36, 18), tin)
    bottom.rotation.x = -Math.PI / 2
    bottom.position.y = -h / 2 + 0.02
    group.add(bottom)
    const rim = new THREE.Mesh(new THREE.TorusGeometry(h * 0.48, 0.025, 6, 20), toon(0x8d99a6, { noSnow: true }))
    rim.rotation.x = Math.PI / 2
    rim.position.y = h / 2
    group.add(rim)
    const handle = new THREE.Mesh(new THREE.TorusGeometry(h * 0.47, 0.018, 5, 16, Math.PI), toon(0x7d8894, { noSnow: true }))
    handle.position.y = h / 2
    handle.rotation.x = -0.5
    group.add(handle)
    const stage = entity.attributes?.Ice || 'empty'
    if (stage !== 'empty') {
      const color = stage === 'thin' ? 0xbfdcf0 : stage === 'shell' ? 0xeaf5fc : 0x5f9fd4
      // 水面の高さ: 雨水が少しのうちは底のほう、半分ほどで真ん中
      const y = stage === 'shell' ? h * 0.42 : stage === 'little' ? -h * 0.3 : stage === 'half' ? 0 : h * 0.36
      const top = new THREE.Mesh(new THREE.CircleGeometry(h * (0.36 + 0.12 * ((y + h / 2) / h)) - 0.01, 18), toon(color, { noSnow: true }))
      top.rotation.x = -Math.PI / 2
      top.position.y = y
      top.receiveShadow = true
      group.add(top)
      if (stage === 'shell') {
        // 殻ができたら、縁に白い氷の輪
        const ring = new THREE.Mesh(new THREE.TorusGeometry(h * 0.4, 0.04, 6, 20), WINTER_ICE)
        ring.rotation.x = Math.PI / 2
        ring.position.y = y + 0.01
        group.add(ring)
      }
    }
    return group
  }

  if (role === 'Candle') {
    const group = new THREE.Group()
    const h = size[1]
    const body = new THREE.Mesh(CANDLE_GEO, entity.attributes?.Lit ? CANDLE_LIT : CANDLE_OUT)
    body.scale.set(0.105, h * 0.86, 0.105)
    body.position.y = -h * 0.07
    body.castShadow = true
    group.add(body)
    const wick = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, 0.08, 4), toon(0x3a3330, { noSnow: true }))
    wick.position.y = h * 0.33 + 0.02
    group.add(wick)
    if (entity.attributes?.Lit) {
      const flame = candleFlame(0.075)
      flame.position.y = h * 0.36 + 0.14
      group.add(flame)
      nightLamp(group, 0, h * 0.36 + 0.2, 0, 2.2, 5)
    }
    return group
  }

  if (role === 'IceLantern') {
    // 氷の殻（バケツの形に凍った氷。中は空）。大きさ 1 で作り、溶けて小さくなるのに合わせて伸び縮みさせる。
    // ろうそくが灯っている間は、殻ごと暖かい色に光る（夜ほど明るい）
    const group = new THREE.Group()
    const lit = !!entity.attributes?.Lit
    const has = !!entity.attributes?.HasCandle
    const mat = lit ? ICE_SHELL_LIT : ICE_SHELL
    const wall = new THREE.Mesh(ICE_SHELL_GEOS.wall, mat)
    const floor = new THREE.Mesh(ICE_SHELL_GEOS.floor, mat)
    floor.position.y = -0.42
    for (const part of [wall, floor]) {
      part.userData.gardenNoAO = true // 透ける物は、陰の計算から外す（中のろうそくが見えるように）
      part.renderOrder = 2
      group.add(part)
    }
    wall.castShadow = !lit
    if (has) {
      const candle = new THREE.Mesh(CANDLE_GEO, lit ? CANDLE_LIT : CANDLE_OUT)
      candle.scale.set(0.095, 0.42, 0.095)
      candle.position.y = -0.14
      group.add(candle)
      if (lit) {
        const flame = candleFlame(0.085)
        flame.position.y = 0.17
        group.add(flame)
        nightLamp(group, 0, 0.25, 0, 4.5, 8)
      }
    }
    group.userData.scaleWithSize = true
    return group
  }

  if (role === 'Icicle') {
    // 軒から折ったつらら（大きさ 1 で作り、長さに合わせて伸び縮みさせる）。細い方が下
    const group = new THREE.Group()
    const cone = new THREE.Mesh(ICICLE_GEO, ICICLE_MAT)
    cone.userData.gardenNoAO = true
    cone.castShadow = true
    group.add(cone)
    group.userData.scaleWithSize = true
    return group
  }

  if (role === 'Icicles') {
    // 軒に下がったつらら。本体の属性 Lengths（1本ごとの長さ）で描く。箱の上面が軒先、z の向きに並ぶ
    const group = new THREE.Group()
    const lens = String(entity.attributes?.Lengths || '').split(',').map(Number).filter((v) => Number.isFinite(v))
    if (lens.length === 0) return group
    const rand = seededRandom(`icicles:${entity.attributes?.Description ? '' : ''}${size[2]}:${Math.sign(entity.position?.[0] || 1)}`)
    const step = size[2] / lens.length
    const spots = []
    lens.forEach((len, i) => {
      const z = -size[2] / 2 + (i + 0.5) * step
      const jx = (rand() - 0.5) * 0.1
      const jz = (rand() - 0.5) * step * 0.3
      const sub = 0.35 + rand() * 0.3
      const subZ = (rand() < 0.5 ? -1 : 1) * step * (0.3 + rand() * 0.15)
      if (len > 0.04) spots.push([jx, z + jz, len])
      if (len * sub > 0.08) spots.push([jx * 0.5, z + subZ, len * sub])
      if (step > 1) { // 軒の長い家: 間にもう 2 本
        for (const f of [-0.12 - rand() * 0.08, 0.14 + rand() * 0.08]) {
          const l = len * (0.45 + rand() * 0.4)
          if (l > 0.08) spots.push([jx * 0.7, z + step * f * Math.sign(-subZ), l])
        }
      }
    })
    if (spots.length === 0) return group
    const mesh = new THREE.InstancedMesh(ICICLE_GEO, ICICLE_MAT, spots.length)
    mesh.userData.gardenNoAO = true
    const m = new THREE.Matrix4()
    const q = new THREE.Quaternion()
    spots.forEach(([x, z, len], i) => {
      const r = 0.05 + len * 0.07
      m.compose(new THREE.Vector3(x, size[1] / 2 - len / 2, z), q, new THREE.Vector3(r * 2, len, r * 2))
      mesh.setMatrixAt(i, m)
    })
    mesh.castShadow = true
    group.add(mesh)
    return group
  }

  if (role === 'Animal') return buildAnimal(entity, size)

  if (role === 'Tracks') return new THREE.Group() // 足あとは、雪の面のくぼみとして描く（updateGround）

  if (role === 'Snowball') {
    // 雪玉（直径 1 で作り、毎回の大きさに合わせて伸び縮みさせる）。少しでこぼこにして雪の塊らしく
    const group = new THREE.Group()
    const body = new THREE.Mesh(snowballGeo(seededRandom(`snowball:${entity.id}`)), toon(0xf2f6ff))
    body.castShadow = true
    body.receiveShadow = true
    group.add(body)
    const part = entity.attributes?.SnowmanPart
    const coal = toon(0x34333a, { flatShading: true, roughness: 0.6, noSnow: true })
    const dot = (x, y, z, r) => {
      const m = shadowed(new THREE.Mesh(COAL_GEO, coal))
      m.scale.set(r * 1.08, r, r * 0.8)
      m.rotation.set(x * 31, y * 47, x * 19)
      m.position.set(x, y, z)
      m.userData.preserveColor = true
      group.add(m)
    }
    if (part === 'head') {
      // 顔は -Z（本体が雪だるまを作った人の方へ向けている）
      dot(-0.15, 0.1, -0.46, 0.045)
      dot(0.15, 0.1, -0.46, 0.045)
      const nose = shadowed(new THREE.Mesh(CARROT_GEO, toon(0xee8130, { roughness: 0.7, noSnow: true })))
      nose.rotation.x = -Math.PI / 2
      nose.position.set(0, -0.02, -0.46)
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

  if (role === 'Yuzu') return buildYuzuFruit(entity, size) // 柚子の実（本体の物）。色は本体が暦で決めた色づき（Ripeness）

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
      // 茂みは、庭の柚子の木と同じ濃い緑の玉に、葉を重ねる（addYuzuLeaves）
      const canopy = new THREE.Mesh(new THREE.IcosahedronGeometry(cr, 1), toon(0x2f7533, { flatShading: true }))
      canopy.position.set(0, center, 0)
      canopy.castShadow = true
      group.add(canopy)
      // 芽から育ちきった木にも、柚子の花が付く（属性 Blossom）。花を先に付けて、葉は花のまわりを空ける
      const blossom = Number(entity.attributes?.Blossom) || 0
      const sproutSeed = String(entity.attributes?.PropSeed || entity.name || entity.id)
      if (blossom > 0) addYuzuBlossoms(group, sproutSeed, blossom)
      addYuzuLeaves(group, sproutSeed)
    }
    group.userData.dynamicRole = 'YuzuSprout'
    return group
  }

  if (role === 'Sunflower') return buildSpilledSunflower(entity, size)

  if (role === 'NestBox') return buildNestBox(entity, size)

  // 木の下の落ち葉（名前と説明だけの物。葉は、木の飾りが描く）と、落ち葉の山
  if (role === 'FallenLeaves') return new THREE.Group()
  if (role === 'LeafPile') return buildLeafPile(entity, size)

  // 畑と種まき: 畑・畑の株・朝顔の種とかぼちゃの種・かぼちゃの実
  if (role === 'Field') return buildField(entity, size)
  if (role === 'FieldPlant') return buildFieldPlant(entity, size)
  if (role === 'AsagaoSeeds' || role === 'PumpkinSeeds') return buildCropSeeds(entity, size, role)
  if (role === 'Pumpkin') return buildPumpkin(entity, size)

  if (role === 'FeedTable') {
    // 餌台: 柱の上に、縁のある四角い盆。当たり判定は箱（size）で、盆の上の面が箱の上の面。
    // Husks（食べたあとの種の殻）が付いている間は、盆の上に割れた殻を散らす
    const group = new THREE.Group()
    const [sx, sy, sz] = size
    const color = resolveEntityColorHex(entity)
    const top = sy / 2
    const part = (s, at, mat, rot = null, r = 0.02) => {
      const m = shadowed(new THREE.Mesh(new RoundedBoxGeometry(...s, 2, r), mat))
      m.position.set(...at)
      if (rot) m.rotation.set(...rot)
      group.add(m)
    }
    const dark = 0xa06f43
    part([0.22, sy - 0.1, 0.22], [0, -0.05, 0], woodMaterial(dark, 'y'), null, 0.03)
    part([0.95, 0.14, 0.17], [0, -top + 0.07, 0], woodMaterial(dark, 'x'), null, 0.03)
    part([0.17, 0.14, 0.95], [0, -top + 0.07, 0], woodMaterial(dark, 'z'), null, 0.03)
    for (const [x, z] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) { // 盆を支える斜めの木
      part(x ? [0.11, 0.62, 0.09] : [0.09, 0.62, 0.11], [x * 0.3, top - 0.36, z * 0.3], woodMaterial(dark, 'y'), [z * 0.78, 0, -x * 0.78], 0.015)
    }
    for (const x of [-1, 1]) part([0.12, 0.08, sz - 0.12], [x * sx * 0.28, top - 0.13, 0], woodMaterial(dark, 'z'))
    const floor = woodMaterial(color, 'x', { roughness: 0.9 }).clone() // 盆の床: 雪が薄く、まだらに残る
    addSnowCover(floor, 1, { tile: true })
    const n = 5
    for (let i = 0; i < n; i += 1) part([sx - 0.1, 0.09, (sz - 0.1) / n - 0.012], [0, top - 0.045, -sz / 2 + 0.05 + ((i + 0.5) * (sz - 0.1)) / n], floor, null, 0.012)
    for (const s of [-1, 1]) {
      part([sx, 0.25, 0.09], [0, top + 0.015, s * (sz / 2 - 0.045)], woodMaterial(0xb98350, 'x'), null, 0.025)
      part([0.09, 0.25, sz - 0.18], [s * (sx / 2 - 0.045), top + 0.015, 0], woodMaterial(0xb98350, 'z'), null, 0.025)
      group.add(capAt(null, 0, top + 0.135, s * (sz / 2 - 0.045), sx, 0.09, `feed:x${s}`, { k: 0.55, over: 0.012 }))
      group.add(capAt(null, s * (sx / 2 - 0.045), top + 0.135, 0, 0.09, sz - 0.18, `feed:z${s}`, { k: 0.55, over: 0.012 }))
    }
    if (entity.attributes?.Husks) {
      const rand = seededRandom(`husks:${entity.id}`)
      const shells = shadowed(new THREE.InstancedMesh(HUSK_GEO, seedMaterial('sunflower'), 26))
      const m = new THREE.Matrix4()
      for (let i = 0; i < 26; i++) {
        const open = i % 3 !== 0 // 中を上に向けて転がった殻と、伏せた殻
        shells.setMatrixAt(i, m.multiplyMatrices(
          placeM((rand() - 0.5) * (sx - 0.4), top + (open ? 0.03 : 0.004), (rand() - 0.5) * (sz - 0.4), 0, rand() * Math.PI * 2, 0),
          placeM(0, 0, 0, open ? Math.PI + (rand() - 0.5) * 0.5 : (rand() - 0.5) * 0.3, 0, 0)))
      }
      group.add(shells)
    }
    group.userData.dynamicRole = 'FeedTable'
    return group
  }

  if (role === 'Seeds') return seedHeap(size, `seeds:${entity.id}`, 'sunflower') // ひまわりの種（ひとつかみ分）

  if (role === 'Ball') {
    // 遊び用のボール。色と白を 6 枚に塗り分け、上下に白い丸を置く（昔ながらのビーチボールの柄）。
    // 転がると柄が回って見える。前は白い帯を 2 本巻いていたが、何の柄か分からなかった（2026-11-13 カノン「謎のデザイン」）
    const group = new THREE.Group()
    const radius = size[0] / 2
    const PANELS = 6
    const colorMat = toon(resolveEntityColorHex(entity))
    const whiteMat = toon(0xfff6ec)
    const panelGeo = new THREE.SphereGeometry(radius, 6, 16, 0, (Math.PI * 2) / PANELS)
    for (let i = 0; i < PANELS; i++) {
      const panel = shadowed(new THREE.Mesh(panelGeo, i % 2 === 0 ? colorMat : whiteMat))
      panel.rotation.y = (i / PANELS) * Math.PI * 2
      if (i % 2 === 1) panel.userData.preserveColor = true
      group.add(panel)
    }
    const capGeo = new THREE.SphereGeometry(radius * 1.006, 20, 3, 0, Math.PI * 2, 0, 0.3)
    for (const flip of [0, Math.PI]) {
      const cap = shadowed(new THREE.Mesh(capGeo, whiteMat))
      cap.rotation.x = flip
      cap.userData.preserveColor = true
      group.add(cap)
    }
    group.userData.dynamicRole = 'Ball'
    return group
  }

  if (role === 'PickupObject') {
    // 積み木は辺を面取りした形で描く（当たり判定は箱のまま）
    const mesh = new THREE.Mesh(
      new RoundedBoxGeometry(size[0], size[1], size[2], 4, Math.min(size[0], size[1], size[2]) * BLOCK_CHAMFER),
      paintedBlockMaterial(resolveEntityColor(entity)),
    )
    mesh.castShadow = true
    mesh.receiveShadow = true
    mesh.userData.dynamicRole = 'PickupObject'
    addBlockSnow(mesh, size, `block:${entity.name || entity.id}`)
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

// ---- 柚月の新しい体（輪郭線・角度で変える形）----
// 体の GLB の部品には、影を落とすか・受けるかの印（castShadow / receiveShadow）が付いている。輪郭線の殻は影を落とすと顔が黒くなる
function bodyShadowMark(o, key) {
  for (let p = o; p; p = p.parent) if (p.userData && p.userData[key] !== undefined) return p.userData[key]
  return undefined
}
const bodyShadowFlag = (o, key) => bodyShadowMark(o, key) !== 0
function bodyIsMarked(root) {
  let marked = false
  if (root) root.traverse((o) => { if (!marked && o.isMesh && bodyShadowMark(o, 'castShadow') !== undefined) marked = true })
  return marked
}
// カメラが体のどちら側から見ているかで、横顔用の形（Side）と、斜めで顔を少し振り向かせる形（TurnR / TurnL）を効かせる。
// 数字は garden_lab の yuzuki_v2/pose.py の weights() と同じ（変えるときは両方）
const BODY_TURN = 18
const BODY_TURN_X = [0, 36, 44, 50, 59, 68, 76, 83, 90, 180]
const BODY_TURN_Y = [0, 0, 1.5, 5, 11.5, 16.5, 17.5, 12, 0, 0]
function bodyMorphWeights(yaw) {
  const t = Math.abs(yaw)
  let i = 0
  while (i < BODY_TURN_X.length - 2 && t > BODY_TURN_X[i + 1]) i++
  const u = Math.min(1, Math.max(0, (t - BODY_TURN_X[i]) / (BODY_TURN_X[i + 1] - BODY_TURN_X[i])))
  const d = BODY_TURN_Y[i] + (BODY_TURN_Y[i + 1] - BODY_TURN_Y[i]) * u
  let s = Math.min(1, Math.max(0, (t - d - 50) / 30))
  s = s * s * (3 - 2 * s)
  return { Side: s, TurnR: yaw < 0 ? d / BODY_TURN : 0, TurnL: yaw > 0 ? d / BODY_TURN : 0 }
}
const bodyMorphV = new THREE.Vector3()
const bodyScreen = new THREE.Vector2()
// 顔が画面で小さく写るときは、口の線が消えて不機嫌に見えるので、口と目をはっきりさせた形（Far）を効かせる。
// 頭の高さ（あごから飾りの上まで）が BODY_FAR_PX[0] 画素以下で全部、[1] 画素以上で無し
const BODY_FAR_PX = [100, 190]
const BODY_HEAD = 0.53 // 体の高さを 2 としたときの頭の高さ
const BODY_HEAD_Y = 0.73 // 同じく頭の真ん中の高さ（立ち姿。原点は体の真ん中）
const BODY_HEAD_Y_SIT = 0.9 // 座った姿（原点は座面）
function bodyFarWeight(mesh, camera, screenH, headY) {
  bodyMorphV.set(0, headY, 0)
  mesh.localToWorld(bodyMorphV)
  const d = bodyMorphV.distanceTo(camera.position)
  const px = (BODY_HEAD * mesh.matrixWorld.getMaxScaleOnAxis() * screenH) / (2 * Math.max(d, 0.01) * Math.tan((camera.fov * Math.PI) / 360))
  const t = Math.min(1, Math.max(0, (BODY_FAR_PX[1] - px) / (BODY_FAR_PX[1] - BODY_FAR_PX[0])))
  return t * t * (3 - 2 * t)
}
// 「前から」の自撮りを撮る側（main.lua の FRONT_SIDES と同じ名前。度。柚月から見て右が正）
const FRONT_SIDE_DEG = { left: -30, right: 30, center: 0, left_side: -80, right_side: 80 }
// 柚月が選んだ表情（main.lua の「表情」の節の FACES と同じ名前）。体の形に同じ名前の変形が入っている。途中の値は使わない
const BODY_FACES = ['Happy', 'Laugh', 'Wink', 'Shy', 'Pout', 'Sad', 'Yawn', 'Surprised', 'Closed']
function updateBodyMorph(root, camera, screenH, seated) {
  if (!root) return
  const face = root.userData.gardenFace // 表情の入った体にだけ付く（無い体の変形には触らない）
  root.updateWorldMatrix(true, true)
  root.traverse((o) => {
    if (!o.isMesh || !o.morphTargetDictionary || !o.morphTargetInfluences) return
    bodyMorphV.copy(camera.position)
    o.worldToLocal(bodyMorphV) // 体の座標: 正面が +Z、柚月の左が +X
    const w = bodyMorphWeights(Math.atan2(bodyMorphV.x, bodyMorphV.z) * 180 / Math.PI)
    w.Far = bodyFarWeight(o, camera, screenH, seated ? BODY_HEAD_Y_SIT : BODY_HEAD_Y) * (1 - w.Side) // 真横では使わない
    for (const k of Object.keys(w)) {
      const n = o.morphTargetDictionary[k]
      if (n !== undefined) o.morphTargetInfluences[n] = w[k]
    }
    if (typeof face === 'string') for (const k of BODY_FACES) {
      const n = o.morphTargetDictionary[k]
      if (n !== undefined) o.morphTargetInfluences[n] = k === face ? 1 : 0
    }
  })
}

// 体を透かす間だけ、同じ形を「奥行きだけ」先に描く（印の付いた体だけ。輪郭線の殻は透かすとき描かないので要らない）。
// 後から描く本体は、いちばん手前の面しか通らなくなり、体全体が1枚の絵のように均一に透ける
function updateFadeDepth(o, faded) {
  let twin = o.userData.gardenFadeTwin
  if (!twin) {
    if (!faded || Array.isArray(o.material) || !bodyShadowMark(o, 'castShadow')) return
    const m = o.material.clone()
    m.opacity = 1
    m.alphaTest = o.material.userData.gardenBaseAlphaTest ?? o.material.alphaTest
    m.transparent = true // 透ける物の組で描く（地面や家の後）
    m.colorWrite = false
    m.depthWrite = true
    m.polygonOffset = true
    m.polygonOffsetFactor = 1
    m.polygonOffsetUnits = 1
    twin = new THREE.Mesh(o.geometry, m)
    twin.morphTargetDictionary = o.morphTargetDictionary
    twin.morphTargetInfluences = o.morphTargetInfluences // 形の変わり方は本体と同じ物を見る
    twin.renderOrder = 900
    Object.assign(twin.userData, { gardenFadeDepth: true, gardenNoAO: true, castShadow: 0, receiveShadow: 0 })
    o.add(twin)
    // traverse の途中で足しても、足した子は gardenFadeDepth の印で飛ばされる
    Object.defineProperty(o.userData, 'gardenFadeTwin', { value: twin, enumerable: false })
  }
  twin.visible = faded
  o.renderOrder = faded ? 901 : 0
}

// 体の塗りは、昼は「元の絵の色を自分で光らせる」分を多くしてある（prepareBodyModel）。そのままだと夜に体だけ昼のように浮くので、
// 夜は自分で光る分を減らし、そのぶん周りの光（夜空の青み・玄関や窓の灯り）を受けるようにする。
// 真っ暗な所でも顔が見えるよう、少しだけ残す。night は空の計算と同じ 0（昼）〜1（夜）
const BODY_DAY = { lit: 0.55, glow: 0.78, tint: [1, 1, 1] }
const BODY_NIGHT = { lit: 1.0, glow: 0.25, tint: [0.88, 0.90, 1.0] }
let bodyNight = 0
// 夜の庭の暗さ（1 = 月の出ている夜。月が雲の向こうや地平線の下のときは、地面へ届く光が減るのと同じだけ小さい）。残す光も、これに合わせて弱める
let bodyDim = 1
const BODY_NIGHT_LIGHT = 0.30 // 月の出ている夜に、地面へ届いている光の合計（空・一様な光・月）
const lightness = (c) => c.r * 0.2126 + c.g * 0.7152 + c.b * 0.0722
const BODY_DIM_MIN = 0.3 // いちばん暗い夜でも、顔の見分けがつくように
// 素材の userData.gardenBodyBase { color, emissive } に、昼も夜も掛ける前の色を持たせる
function paintBody(mat) {
  const base = mat.userData.gardenBodyBase
  if (!base) return
  mat.userData.gardenBodyNight = bodyNight
  mat.userData.gardenBodyDim = bodyDim
  const o = globalThis.__bodyNight || BODY_NIGHT // 撮影の確かめ用
  const mix = (a, b) => a + (b - a) * bodyNight
  mat.color.copy(base.color).multiplyScalar(mix(BODY_DAY.lit, o.lit))
  mat.emissive.copy(base.emissive)
  mat.emissive.r *= mix(1, o.tint[0])
  mat.emissive.g *= mix(1, o.tint[1])
  mat.emissive.b *= mix(1, o.tint[2])
  mat.emissiveIntensity = mix(BODY_DAY.glow, o.glow * bodyDim)
}
// 描く直前に呼ぶ: 夜の度合いが替わっていた素材だけ塗り直す（座った姿も、体の子なので一緒に）
function updateBodyNight(root) {
  if (!root) return
  root.traverse((o) => {
    if (!o.isMesh || !o.material || o.userData.gardenFadeDepth) return
    for (const m of Array.isArray(o.material) ? o.material : [o.material]) {
      if (m.userData.gardenBodyBase && (m.userData.gardenBodyNight !== bodyNight || m.userData.gardenBodyDim !== bodyDim || globalThis.__bodyNight !== undefined)) paintBody(m)
    }
  })
}

function prepareBodyModel(root) {
  // 生成モデルは金属度 1.0 の PBR 素材で、庭の光だと黒く沈む。金属感を消して布や肌の質感にする
  root.traverse((child) => {
    if (!child.isMesh || !child.material || !child.material.isMeshStandardMaterial) return
    if (child.material.metalness !== 0 || child.material.roughness !== 1
      || (!child.material.userData.gardenBodyTuned && bodyShadowMark(child, 'castShadow') !== undefined)) { // 印の付いた体は最初からつやなしなので、上の条件だけでは掛からない（印の無い人形などは今までどおり）
      child.material.userData.gardenBodyTuned = true
      child.material.metalness = 0
      child.material.roughness = 1
      if (child.material.map) {
        // 庭の光は影が緑になるよう草の照り返しを強くしてあり、体にそのまま当てると肌が灰緑に沈む。
        // 光の分を減らし、元の絵の色を自分で光らせる分を増やしてイラストの色に寄せる
        child.material.emissiveMap = child.material.map
        child.material.userData.gardenBodyBase = { color: new THREE.Color(1, 1, 1), emissive: new THREE.Color(1, 1, 1) }
      }
      else child.material.userData.gardenBodyBase = { color: child.material.color.clone(), emissive: child.material.color.clone() }
      paintBody(child.material)
      child.material.needsUpdate = true
    }
    child.castShadow = bodyShadowFlag(child, 'castShadow')
    child.receiveShadow = bodyShadowFlag(child, 'receiveShadow')
  })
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
  renderer.toneMapping = THREE.ReinhardToneMapping // 中身は上で差し替えた、色あいを保つ丸め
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
  dirLight.shadow.mapSize.setScalar(SOFT_GPU || renderer.capabilities.maxTextureSize < 8192 ? 4096 : 8192)
  dirLight.shadow.normalBias = 0.02
  dirLight.shadow.camera.left = -80
  dirLight.shadow.camera.right = 80
  dirLight.shadow.camera.top = 80
  dirLight.shadow.camera.bottom = -80
  dirLight.shadow.camera.near = 1
  dirLight.shadow.camera.far = 200
  dirLight.shadow.bias = -0.00005
  scene.add(dirLight)
  scene.add(dirLight.target)

  buildSnowSurface(scene)
  // Sky and clouds
  const sky = buildSky(scene)
  const skyBodyObjs = buildSkyBodies(sky)
  const clouds = buildClouds(scene)
  const cloudMat = clouds[0].mesh.children[0].material
  const forestSeason = buildDistantLand(scene)
  const paintGround = buildGroundWeather(scene, sky)
  const paintPassers = buildPassers(scene) // 蝶・とんぼ・蛍・渡り鳥の群れ
  // 空気遠近: 庭の中（〜90）は霧を掛けず、遠くの丘ほど地平線の色に溶ける
  scene.fog = new THREE.Fog(HORIZON_COLOR, 90, 900)

  // 天気: assets/weather.json を2分おきに読み直す（撮影の前に読み終わっていなければ、その1枚は前の天気のまま）
  let weatherData = null
  let weatherPolledAt = 0
  // 庭の本体（main.lua）が GardenSky の属性に載せた天気。テキストの観察と同じ値で描くため、こちらを優先する
  let gardenSkyAttrs = null
  let gardenFlowerStage = null // GardenSky の属性 FlowerStage（花の季節の段階。まだ届いていなければ null）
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
  // 花の季節の段階（0〜3）。本体が載せていなければ（古い本体・まだ数えていない間）、今までどおり「咲いている」
  function currentFlowerStage() {
    const o = globalThis.__gardenWeather
    const v = o && typeof o === 'object' && o.flower_stage != null ? o.flower_stage : gardenFlowerStage
    const n = Number(v)
    return v == null || !Number.isFinite(n) ? 3 : Math.min(3, Math.max(0, Math.round(n)))
  }
  pollWeather()
  const precip = buildPrecip(scene)

  // 今の時刻の太陽・月・星・空の色・光を当てる。anchor は影を落とす範囲の中心
  const skyTmp = new THREE.Vector3()
  const skyTmp2 = new THREE.Vector3()
  const lightDir = new THREE.Vector3()
  const MOON_LIGHT = new THREE.Color(0x9fb2e6)
  const FOG_WHITE = new THREE.Color(0xd4dae2)
  const RAIN_DAY = new THREE.Color(0x8996ac)
  const RAIN_NIGHT = new THREE.Color(0x5c6a84)
  const SNOW_NIGHT = new THREE.Color(0x8e9ab4)
  const SHADE_BLUE = new THREE.Color(0x86b4ff)
  const BOUNCE_WARM = new THREE.Color(0xe6d3b2)
  const SHADE_SOFT = new THREE.Color(0xf0ecec)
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
    const flowerStage = currentFlowerStage()
    forestSeason(seasonDay()) // 林の色（日が変わったときだけ塗り直す）
    paintGrass() // 芝・野原・丘の草の色（替わったときだけ塗り直す）
    for (const [obj, stages] of SNOW_HIDDEN) obj.visible = flowersOut && stages.includes(flowerStage)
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
      look.amb += g * 0.1
      look.hemiGround.lerp(SNOW_GROUND, glare * 0.45)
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
    // 模型風の光（2026-12-23）: 晴れるほど、日差しを強く、一様な光を弱くして、影を空の青で満たす
    const crisp = (1 - o) * (1 - night)
    SNOW_SPARK.value = 0.4 * crisp
    renderer.toneMappingExposure = 1 + 0.16 * crisp
    look.amb *= 1 - 0.75 * crisp
    look.hemi *= 1 - 0.18 * crisp
    look.sunI *= 1 + 0.55 * crisp
    look.hemiSky.lerp(SHADE_BLUE, (0.12 + 0.33 * SNOW_COVER.value) * crisp)
    look.hemiSky.lerp(SHADE_SOFT, 0.55 * crisp * (1 - SNOW_COVER.value))
    // 晴れた昼は、空からの一様な光を減らして影を深くする。日差しの色は変えない（雪が白く見えるように）
    const mellow = crisp
    look.sunI *= 1 + 0.24 * mellow
    look.hemi *= 1 - 0.30 * mellow
    look.hemiSky.lerp(SHADE_BLUE, 0.30 * SNOW_COVER.value * mellow)
    look.hemiGround.lerp(BOUNCE_WARM, 0.8 * crisp * (1 - SNOW_COVER.value)) // 草の照り返しで、日陰の壁が緑に沈まないように

    const u = sky.material.uniforms
    u.topColor.value.copy(look.top)
    u.bottomColor.value.copy(look.horizon)
    WATER_SKY.top.value.copy(look.top)
    WATER_SKY.low.value.copy(look.horizon)
    u.glowColor.value.copy(look.glow)
    skyDirection(sun.alt, sun.az, u.sunDir.value)
    scene.fog.color.copy(look.horizon)
    scene.fog.near = wl.fogNear
    scene.fog.far = wl.fogFar
    setMountainHaze(wl, night)
    paintGround({ look, night, sunDir: u.sunDir.value, overcast: wl.overcast }) // 霜・水たまり・虹・朝もや
    paintPassers({ night, overcast: wl.overcast }) // 蝶・とんぼ・蛍・渡り鳥の群れ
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

    const { sun: sunSprite, moon: moonSprite, moonTex, moonHalo, stars } = skyBodyObjs
    sunSprite.visible = sun.alt > 0.5 && o < 0.5
    sunSprite.position.copy(skyDirection(sun.alt, sun.az, skyTmp)).multiplyScalar(480)
    moonSprite.visible = moon.alt > 0.5 && o < 0.7 && !moonIsNew(phase)
    // 明るい側を太陽のほうへ向ける（月の傾き）。太陽の向きは、絵を置く前に取っておく
    moonSprite.material.rotation = moonTilt(skyDirection(moon.alt, moon.az, skyTmp), skyDirection(sun.alt, sun.az, skyTmp2))
    moonSprite.position.copy(skyDirection(moon.alt, moon.az, skyTmp)).multiplyScalar(470)
    // 昼の月は白く薄い。雲では、星ほどは薄れない（薄曇りの夜も月は見える。0.7 から先は「雲の向こう」で描かない）
    moonSprite.material.opacity = (0.55 + 0.45 * night) * (1 - 0.6 * o)
    drawMoon(moonTex, phase, night)
    moonHalo.position.copy(moonSprite.position)
    moonHalo.material.opacity = night * (0.2 + 0.8 * moonLit) * (1 - 0.5 * o) * 0.6
    moonHalo.visible = moonSprite.visible && moonHalo.material.opacity > 0.02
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

    for (const light of NIGHT_LAMPS) light.intensity = light.userData.nightIntensity * Math.max(night, light.userData.dayShare || 0)
    for (const [mat, v] of NIGHT_GLOW) mat.emissiveIntensity = v.day + (v.night - v.day) * night
    const moonUp = skyTmp.copy(dirLight.position).sub(dirLight.target.position).normalize().y
    const onGround = lightness(hemiLight.color) * hemiLight.intensity + lightness(ambLight.color) * ambLight.intensity + lightness(dirLight.color) * dirLight.intensity * Math.max(0, moonUp)
    bodyDim = Math.min(1, Math.max(BODY_DIM_MIN, onGround / BODY_NIGHT_LIGHT))
    bodyNight = Math.min(1, night * 1.8) // 夕暮れは、周りが暗くなる早さに合わせる（日の入りのすぐ後には、もう庭がかなり暗い）
  }

  // 物の足元や重なりの暗がり（AO）を、描いた後の画面から足す。点群（柚月の Idol の体）は AO の計算から外れる
  let shownFine = 1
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
  // 撮影のときは、倍の大きさで描いて縮める（輪郭と細い枝をなめらかに。onState の fine）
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

  // ---- 腰かけた姿（main.lua の「ベンチに腰かける」の節。2026-11-12） ----
  // 体は骨の無い一つの形で曲げられないので、腰かけている間（体の属性 Sitting にベンチの名前）は立ち姿を隠して、
  // 座った姿の形（assets/player_sit.glb）を描く。この形の決まり（garden_lab の blender/prep_sit.py が整える）:
  //   立ち姿（player.glb）と同じ縮尺・正面は +Z・原点は「腰の真下の、座面に触れる高さ」。
  // 当たり判定の体は座面の上に立っているので、足もと（体の中心から SIT_FEET_OFFSET 下）が座面になる。
  // 向きは体の属性 SitYaw（度）。Look で当たり判定の体が回っても、描く体はベンチに座った向きのまま。
  // 形が読めない間（ファイルがまだ無い間）は、立ち姿のまま描く。
  const SIT_DROP = 2.1 // 立っているときより目が下がる量。main.lua の SIT_DROP と同じ値にする
  const SIT_FEET_OFFSET = 2.55 // main.lua の FEET_OFFSET と同じ値
  const SIT_FORWARD = 0.0 // 描く形だけを前へ出す量（腰を下ろす位置そのものは main.lua の SIT_FORWARD が決める。ふだんは 0）
  const sitBody = { state: 'none', model: null }
  const sitQuat = new THREE.Quaternion()
  const sitInv = new THREE.Quaternion()
  const sitUp = new THREE.Vector3(0, 1, 0)
  function isSitting(root) {
    const s = root?.attributes?.Sitting
    return typeof s === 'string' && s.length > 0
  }
  function updateSitBody(root, bodyObj) {
    const stand = bodyObj.children.find((c) => c !== sitBody.model) || null
    const want = isSitting(root)
    // 体が描かれたらすぐ読み始める（腰かけてから読むと、読み終わるまでの絵にベンチの上の立ち姿が写る）
    if (sitBody.state === 'none') {
      sitBody.state = 'loading'
      propLoader.loadAsync('/assets/player_sit.glb').then((gltf) => {
        prepareBodyModel(gltf.scene)
        sitBody.model = gltf.scene
        sitBody.state = 'ready'
      }).catch(() => { sitBody.state = 'missing' })
    }
    const model = sitBody.model
    if (!want || !model || !stand) {
      if (model && model.parent) model.parent.remove(model)
      for (const c of bodyObj.children) c.visible = true
      return false
    }
    if (model.parent !== bodyObj) bodyObj.add(model)
    stand.visible = false
    model.visible = true
    const yaw = (Number(root.attributes?.SitYaw) || 0) * Math.PI / 180
    sitInv.copy(bodyObj.quaternion).invert()
    sitQuat.setFromAxisAngle(sitUp, yaw)
    model.quaternion.copy(sitInv).multiply(sitQuat)
    model.scale.copy(stand.scale)
    model.position.set(Math.sin(yaw) * SIT_FORWARD, -SIT_FEET_OFFSET, Math.cos(yaw) * SIT_FORWARD).applyQuaternion(sitInv)
    return true
  }

  // 体の GLB の外接箱に合わせて点群を置き、GLB は見えなくする（影は落とす）
  // GLB の体をそのまま描くとき: 自分の目で見る間はカメラが頭の中に入るので、画面からは消して影だけ落とす
  function updateBodyGlb(obs) {
    const player = (obs.players || [])[0]
    const rootId = player?.root_part_id
    const root = rootId != null ? (obs.entities || []).find((e) => String(e?.id) === String(rootId)) : null
    const bodyObj = rootId != null ? (entityObjects.get(String(rootId)) || entityObjects.get(rootId)) : null
    if (!root || !bodyObj) return
    updateSitBody(root, bodyObj)
    const mode = root.attributes?.CameraView || 'eyes'
    const eyes = Boolean(gardenAttach) && mode !== 'front' && mode !== 'behind'
    bodyObj.userData.gardenFace = typeof root.attributes?.Face === 'string' ? root.attributes.Face : undefined
    globalThis.__gardenBody = bodyObj  // 調査用: 体の素材を外から覗けるように
    bodyObj.traverse((o) => {
      if (!o.isMesh || !o.material) return
      if (o.userData.gardenFadeDepth) return
      const mats = Array.isArray(o.material) ? o.material : [o.material]
      const faded = !eyes && bodyFade
      updateFadeDepth(o, faded)
      for (const m of mats) {
        if (m.userData.gardenBaseOpacity === undefined) {
          m.userData.gardenBaseOpacity = m.opacity
          m.userData.gardenBaseTransparent = m.transparent
          m.userData.gardenBaseAlphaTest = m.alphaTest
        }
        const wantTransparent = faded ? true : m.userData.gardenBaseTransparent
        if (m.transparent !== wantTransparent) { m.transparent = wantTransparent; m.needsUpdate = true }
        m.opacity = faded ? m.userData.gardenBaseOpacity * (bodyShadowMark(o, 'castShadow') !== undefined ? 0.6 : 0.3) : m.userData.gardenBaseOpacity
        m.alphaTest = faded ? m.userData.gardenBaseAlphaTest * 0.3 : m.userData.gardenBaseAlphaTest
        m.colorWrite = !eyes && !(faded && !bodyShadowFlag(o, 'castShadow'))
        m.depthWrite = !eyes && !faded
      }
      // AO の計算から体を外すのは、体を描かない自分の目のときだけ（2026-11-07）。
      // 外したまま体を描くと、体の後ろの地面のタイルの継ぎ目の暗がりが体の上に重なり、体が透けて見えた（暗い時刻ほど目立つ）
      o.userData.gardenNoAO = eyes || !bodyShadowFlag(o, 'castShadow')
      o.castShadow = bodyShadowFlag(o, 'castShadow')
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

  const three = (v) => Array.isArray(v) && v.length === 3 && v.every((n) => Number.isFinite(n))
  const drawable = (e) => e && three(e.position) && (e.size == null || (three(e.size) && e.size.every((n) => n >= 0)))
  function updateScene(obs, dt) {
    if ((obs.entities || []).some((e) => !drawable(e))) obs = { ...obs, entities: obs.entities.filter(drawable) }
    const activeIds = new Set()
    const stateByRootPartId = new Map()
    for (const player of obs.players || []) {
      if (typeof player.root_part_id === 'number' && typeof player.humanoid_state === 'string') {
        stateByRootPartId.set(player.root_part_id, player.humanoid_state)
      }
    }

    // 雪の面と足あと（物を作る前に、今の雪の厚みを決めておく）
    const skyEntity = (obs.entities || []).find((e) => typeof e.attributes?.FlowerStage === 'number' || e.name === 'GardenSky')
    if (skyEntity) gardenSkyAttrs = skyEntity.attributes || null
    updateGround(obs.entities || [], Number(currentWeather()?.snow_depth_cm) || 0)
    const opening = entityObjects.size === 0 // 画面を開いて最初の一コマ
    const snowmen = snowmanLifts(obs.entities || [])
    notePassers(obs.entities || []) // 虫と渡り鳥（来ている物と、群れの場所を拾う）
    for (const entity of obs.entities || []) {
      activeIds.add(entity.id)
      if (entity.name === 'GardenSky') gardenSkyAttrs = entity.attributes || null
      // 花の季節の段階は、属性 FlowerStage を持つ物（GardenSky）から読む（下の庭の場所と同じく、名前では探さない）
      if (typeof entity.attributes?.FlowerStage === 'number') gardenFlowerStage = entity.attributes.FlowerStage
      // 木の一年の暦も、属性を持つ物（GardenSky）から読む
      if (typeof entity.attributes?.SeasonDay === 'number') SEASON.day = entity.attributes.SeasonDay
      if (typeof entity.attributes?.GrassTone === 'number') SEASON.grass = entity.attributes.GrassTone
      // 丘の畑と山の雪（「丘の畑と山の雪」の節）
      if (typeof entity.attributes?.HillFields === 'string') SEASON.fields = entity.attributes.HillFields
      if (typeof entity.attributes?.MountainSnow === 'number') SEASON.mount = entity.attributes.MountainSnow
      // 空と地面に起きること（「空と地面に起きること」の節）。GroundPuddles を持つ物（GardenSky）から、5 つまとめて読む
      if (typeof entity.attributes?.GroundPuddles === 'number') {
        const a = entity.attributes
        GROUND_NOW.frost = a.GroundFrost === true
        GROUND_NOW.puddles = a.GroundPuddles
        GROUND_NOW.ice = a.GroundIce === true
        GROUND_NOW.rainbow = a.Rainbow === true
        GROUND_NOW.mist = a.MorningMist === true
        GROUND_NOW.dust = a.DiamondDust === true
        GROUND_NOW.rime = a.RimeIce === true
      }
      if (typeof entity.attributes?.LeafCalendar === 'string' && entity.attributes.LeafCalendar !== SEASON.leafCalText) {
        SEASON.leafCalText = entity.attributes.LeafCalendar
        const cal = SEASON.leafCalText.split(',').map(Number)
        SEASON.leafCal = cal.length === 7 && cal.every((n) => Number.isFinite(n)) ? cal : null
      }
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
          : rr === 'YuzuSprout' ? `sprout:${entity.attributes?.SproutStage ?? ''}:${(entity.size || [])[1] ?? ''}:${entity.attributes?.Blossom ?? 0}`
            : rr === 'Tree' ? `tree:${entity.attributes?.Blossom ?? 0}:${entity.attributes?.Fruit ?? ''}:${entity.attributes?.Leaf ?? ''}:${entity.attributes?.LeafTone ?? ''}:${entity.attributes?.Sakura ?? ''}:${entity.attributes?.FallenLeft ?? ''}:${entity.attributes?.Rime === true ? 1 : 0}` // 柚子の花が付いた・終わったら作り直す（柚子の木の印 Fruit があとから付いたときも。葉を重ねるため）
            : rr === 'FlowerBed' ? `bed:${entity.attributes?.FlowerKind ?? ''}` // 花の種類が替わったら作り直す
            : rr === 'Sunflower' ? `sun:${entity.attributes?.SunStage ?? ''}:${(entity.size || [])[1] ?? ''}:${entity.attributes?.Pecked ?? 0}` // こぼれた種のひまわり（段階が替わったら作り直す）
            : rr === 'Bucket' ? `bucket:${entity.attributes?.Ice ?? ''}`
              : rr === 'Candle' ? `candle:${entity.attributes?.Lit ? 1 : 0}`
                : rr === 'IceLantern' ? `lantern:${entity.attributes?.HasCandle ? 1 : 0}:${entity.attributes?.Lit ? 1 : 0}`
                  : rr === 'Icicles' ? `icicles:${entity.attributes?.Lengths ?? ''}`
                    : rr === 'Tracks' ? `tracks:${entity.attributes?.Fade ?? 0}:${entity.attributes?.Points ?? ''}`
                      : rr === 'Animal' ? `animal:${entity.attributes?.Kind ?? ''}:${entity.attributes?.Pose ?? ''}`
                        : rr === 'FeedTable' ? `feed:${entity.attributes?.Husks ? 1 : 0}`
                        : rr === 'LeafPile' ? `pile:${entity.attributes?.Amount ?? 1}:${entity.attributes?.Tone ?? ''}:${entity.attributes?.Stage ?? ''}:${entity.attributes?.Wet ? 1 : 0}:${entity.attributes?.Frost ? 1 : 0}:${entity.attributes?.Bloom ? 1 : 0}:${(entity.size || [])[1] ?? ''}` // 落ち葉の山
                        : rr === 'FieldPlant' ? `crop:${entity.attributes?.Crop ?? ''}:${entity.attributes?.CropStage ?? ''}:${entity.attributes?.Open ? 1 : 0}:${entity.attributes?.Tone ?? ''}:${entity.attributes?.Fruits ?? ''}:${entity.attributes?.FruitsMade ?? ''}:${(entity.size || [])[1] ?? ''}:${entity.attributes?.Pecked ?? 0}` // 畑の株（段階・朝顔の花の開閉・かぼちゃの実の数が替わったら作り直す）
                        : rr === 'NestBox' ? `nest:${entity.attributes?.NestStage ?? ''}:${entity.attributes?.NestScene ?? ''}:${entity.attributes?.NestKind ?? ''}` // 巣箱（小鳥の姿が替わったら作り直す）
                        : undefined
      if (obj && obj.userData.snowKey !== snowKey) {
        dropNightLamps(obj)
        forgetSnowHidden(obj)
        disposeYuzuBlossoms(obj)
        forgetSnowPieces(obj)
        scene.remove(obj)
        entityObjects.delete(entity.id)
        obj = null
      }
      if (!obj) {
        obj = createOwnedVisual(entity)
        obj.userData.snowKey = snowKey
        entityObjects.set(entity.id, obj)
        scene.add(obj)
      }
      // 雪玉は転がすと大きくなり、溶けると小さくなるので、毎回の大きさに合わせる
      if (obj.userData.scaleWithSize && Array.isArray(entity.size)) obj.scale.set(entity.size[0], entity.size[1], entity.size[2])

      obj.position.set(entity.position[0], entity.position[1] + (entity.attributes?.SnowmanPart === 'head' ? snowmen.get(entity.attributes.SnowmanId) || 0 : snowLift(entity, entity.render?.role || rr)), entity.position[2])
      if (entity.rotation) obj.quaternion.copy(rotationToQuaternion(entity.rotation))
      else obj.quaternion.identity()
      // AtHome … 柚月が家に戻っている間の体と持っている物（main.lua の GoIn が付け、StepOut が外す）。描かない
      // 雪に埋もれた柚子の芽・苗（本体が属性 Absent を立てる。見回しの一覧に出ないのと同じ値で、描かない）
      obj.visible = !(entity.render && entity.render.visible === false) && !entity.attributes?.AtHome
        && !(rr === 'YuzuSprout' && entity.attributes?.Absent === true)
      applyEntityAppearance(obj, entity)
      updateBlockSnow(obj, entity, obs.entities || [], obs.players || [], opening)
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
          prepareBodyModel(obj)
        }
      }
    }

    for (const [id, obj] of entityObjects.entries()) {
      if (!activeIds.has(id)) {
        dropNightLamps(obj)
        forgetSnowHidden(obj)
        disposeYuzuBlossoms(obj)
        forgetSnowPieces(obj)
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
      // 腰かけている間は、描いている座った姿の大きさで決める（隠している立ち姿は数えない）
      // 先に姿を切り替えておく（後回しにすると、座った・立ったすぐ後の1枚が、前の姿の大きさで写る）
      const seated = updateSitBody(root, bodyObj)
      // 腰かけて見回している間も、座った姿はベンチに座った向きのまま（SitYaw）。「前から」は、顔のある側から写す。
      // 座った姿が無い体（配布版の人形）や、まだ読み込めていない間は、立ち姿が Look の向きを向いているので、そのまま
      if (mode === 'front' && seated) {
        const yaw = (Number(root.attributes?.SitYaw) || 0) * Math.PI / 180
        fx = Math.sin(yaw)
        fz = Math.cos(yaw)
      }
      bodyObj.updateWorldMatrix(true, false) // 座面へ移ったばかりの位置を、外接箱に間に合わせる
      viewBox.setFromObject(seated ? sitBody.model : bodyObj)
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
      // 腰かけている間は、体が下がった分だけ目も低い
      const eye = new THREE.Vector3(base[0], base[1] + gardenAttach.eyeHeight - (isSitting(root) ? SIT_DROP : 0), base[2])
      camera.position.copy(eye)
      // 目線の上下（Look で見た先の高さ。main.lua が体の属性 LookPitch に度で書く。下が負）
      const pitch = Number(root?.attributes?.LookPitch) || 0
      // 上は 80 度まで（庭の物を見るときは main.lua が 45 度で止める。月を見るときだけ、それより上へ傾く: snowHooks.SKY_PITCH_MAX）
      const pr = Math.max(-60, Math.min(80, pitch)) * Math.PI / 180
      camera.lookAt(eye.clone().add(forward.clone().multiplyScalar(Math.cos(pr))).add(new THREE.Vector3(0, Math.sin(pr), 0)))
      // 写真（main.lua の Photo）: 体の属性 PhotoZoom の分だけ寄せる（画角を狭める）。属性が無ければ、いつもの画角
      const baseFov = Number.isFinite(gardenAttach.fovDeg) ? gardenAttach.fovDeg : 60
      const zoom = Number(root?.attributes?.PhotoZoom)
      const eyeFov = Number.isFinite(zoom) && zoom > 1
        ? 2 * Math.atan(Math.tan(baseFov * Math.PI / 360) / Math.min(zoom, 16)) * 180 / Math.PI
        : baseFov
      if ((Number.isFinite(gardenAttach.fovDeg) || eyeFov !== baseFov) && camera.fov !== eyeFov) {
        camera.fov = eyeFov
        camera.updateProjectionMatrix()
      }
      return
    }
    let target
    let desired
    let fov
    let frontDeg = 0 // 「前から」を撮る向き（度。正面が 0、柚月から見て右が正）
    if (mode === 'front') {
      // 斜め前・目線より少し上から、全身と後ろの景色が入る距離。どちら側からかは柚月が選べる（main.lua の View の side → 属性 CameraSide）。
      // 選んでいなければ、柚月の体は左前（左の髪の三日月と、左肩のロブスターが写る）、ほかの体は今までどおり右前
      // 頭の小さい体（印の付いた体）は、顔が見えるように近づけて低くする（2026-12-25）
      const near = bodyIsMarked(bodyObj)
      frontDeg = FRONT_SIDE_DEG[root?.attributes?.CameraSide] ?? (near ? -30 : 30)
      const dir = forward.clone().multiplyScalar(Math.cos(frontDeg * Math.PI / 180)).add(right.clone().multiplyScalar(Math.sin(frontDeg * Math.PI / 180)))
      target = new THREE.Vector3(base[0], bottom + height * 0.5, base[2])
      desired = target.clone().add(dir.multiplyScalar(height * (near ? 2.0 : 2.6))).add(new THREE.Vector3(0, height * (near ? 0.27 : 0.45), 0))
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
    if (mode === 'front') {
      const head = new THREE.Vector3(base[0], bottom + height * 0.85, base[2])
      const hidden = (c) => blockedAt(target, c) != null || blockedAt(head, c) != null
      if (hidden(desired)) {
        const arm = desired.clone().sub(target)
        const up = new THREE.Vector3(0, 1, 0)
        // 決めた向きに近い順。同じ側が写るうちは近くへ寄ってでもそちらから撮り、どうしても塞がっていれば反対の側へ（真横より後ろへは回らない）
        const turns = [90, 70, 50, 30, 15, 0, -15, -30, -50, -70, -90].sort((a, b) => Math.abs(a - frontDeg) - Math.abs(b - frontDeg))
        const same = turns.filter((deg) => Math.abs(deg - frontDeg) <= 25)
        const others = turns.filter((deg) => Math.abs(deg - frontDeg) > 25)
        const keep = others.filter((deg) => deg * frontDeg > 0) // 左を選んだら、まず左の中で
        const flip = others.filter((deg) => deg * frontDeg <= 0)
        search: for (const [list, near] of [[[frontDeg, ...same], 1], [[frontDeg, ...same], 0.62], [keep, 1], [keep, 0.62], [flip, 1], [flip, 0.62]]) {
          for (const deg of list) {
            const turned = target.clone().add(arm.clone().multiplyScalar(near).applyAxisAngle(up, (frontDeg - deg) * Math.PI / 180))
            if (!hidden(turned)) { desired = turned; hitDist = null; break search }
          }
        }
      }
    }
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
    // 「後ろから」で、ふさいでいる物が体より前にあるとき（扉・壁・木のすぐ前で、そちらを向いている）は、体の所から後ろを調べ直す。
    // 見る先（体の少し前）が家や木の中に入り、カメラが壁の内側や体の前に置かれて、体の写らない絵になっていた（2026-12-28）。
    // InHouse の印が付いた体は、別の決まりで撮るので触らない
    if (mode === 'behind' && hitDist != null && !root?.attributes?.InHouse) {
      const hitAt = target.clone().add(desired.clone().sub(target).normalize().multiplyScalar(hitDist))
      if ((hitAt.x - base[0]) * fx + (hitAt.z - base[2]) * fz > 0) {
        const chest = new THREE.Vector3(base[0], bottom + height * 0.6, base[2])
        const back = blockedAt(chest, desired)
        hitDist = null
        if (back != null) { // 後ろもふさがっている: 斜め後ろ・横へ回って、頭・胸・両肩が見える所から撮る。真後ろに近い順・離れて撮れる順
          const seen = [chest, new THREE.Vector3(base[0], bottom + height * 0.85, base[2]),
            ...[-0.22, 0.22].map((k) => chest.clone().add(right.clone().multiplyScalar(height * k)))]
          const arm = desired.clone().sub(chest)
          const up = new THREE.Vector3(0, 1, 0)
          let found = null
          for (const near of [1, 0.75, 0.55]) {
            for (const deg of [20, -20, 40, -40, 60, -60, 80, -80]) {
              const to = chest.clone().add(arm.clone().multiplyScalar(near).applyAxisAngle(up, deg * Math.PI / 180))
              if (seen.every((p) => blockedAt(p, to) == null)) { found = to; break }
            }
            if (found) break
          }
          if (found) desired = found
          else { // どこも空いていなければ、体のすぐ後ろまで寄せて、体を透かす（下の寄せ方と同じ考え）
            desired = chest.clone().add(arm.normalize().multiplyScalar(Math.max(0.2, back - 0.4)))
            if (desired.distanceTo(chest) < height * 1.1) bodyFade = true
          }
        }
      }
    }
    if (hitDist != null) {
      const toCam = desired.clone().sub(target)
      desired = target.clone().add(toCam.normalize().multiplyScalar(Math.max(height * 0.6, hitDist - 0.4)))
      // 寄せた結果、カメラが体のすぐ近くなら体を透かす（髪や背中で絵が埋まらないように）
      const headPos = new THREE.Vector3(base[0], bottom + height * 0.75, base[2])
      if (mode === 'behind' && desired.distanceTo(headPos) < height * 1.1) bodyFade = true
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
      updateBodyNight(globalThis.__gardenBody)
      updateBodyMorph(globalThis.__gardenBody, camera, renderer.getSize(bodyScreen).y, Boolean(sitBody.model && sitBody.model.parent))
      sky.position.copy(camera.position)
      const fine = gardenAttach && !SOFT_GPU && renderer.capabilities.maxTextureSize >= 8192 ? 2 : 1
      if (fine !== shownFine) { shownFine = fine; composer.setPixelRatio(fine) }
      composer.render()
    },

    unmount() {
      if (ctx.runtime?.internal?.remove) ctx.runtime.internal.remove('camera')
      if (cameraModes?.dispose) cameraModes.dispose()
      for (const obj of entityObjects.values()) { forgetSnowPieces(obj); scene.remove(obj) }
      NIGHT_LAMPS.clear()
      for (const obj of colliderDebugObjects.values()) scene.remove(obj)
      entityObjects.clear()
      colliderDebugObjects.clear()
      modelController.clear()
      // 空と地面に起きることの、届いていた値も空にする
      Object.assign(GROUND_NOW, { frost: false, puddles: 0, ice: false, rainbow: false, mist: false, dust: false, rime: false })
      FROST_COVER.value = 0
      // 虫と渡り鳥の、届いていた値も空にする
      Object.assign(PASSERS, { beds: [], posts: [], pond: null, lawn: null, flock: null })
      // 丘の畑と山の雪の、届いていた値と、山並みの登録も空にする
      SEASON.fields = null
      SEASON.mount = null
      MOUNTAINS.clear()
      // 雪で隠す物・草の色の登録と、届いていた草の色を空にする（同じ画面で庭を作り直したとき、外した物を塗り直し続けない・
      // 前の庭の色を次の庭に出さないように。Codex 3 巡目）
      SNOW_PIECES.clear()
      Object.assign(GROUND_MAP, { key: '', shape: '', holes: [], nests: [] })
      Object.assign(SEASON, { day: null, leafCal: null, leafCalText: null })
      SNOW_HIDDEN.clear()
      GRASS.clear()
      SEASON.grass = null
      renderer.dispose()
    },
  }
}
