<script setup lang="ts">
import type { VRM } from '@pixiv/three-vrm'
import type { AvatarModelMessage } from '@/services/protocol'
import type { SceneHost } from '@/composables/vrm/scene'

import { useElementSize } from '@vueuse/core'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'

import type { AvatarDriver } from '@/composables/vrm/avatar-driver'

import type { BlendshapeMap } from '@/composables/vrm/face'

import { joinAssetUrl, lipLevelFromVisemes, P2lRenderer, createP2lRenderer } from '@/composables/p2l'
import { createAvatarDriver } from '@/composables/vrm/avatar-driver'
import { EyeSaccadeDriver } from '@/composables/vrm/eye-saccade'
import { FacialDriver } from '@/composables/vrm/face'
import { disposeVrm, loadVrm } from '@/composables/vrm/loader'
import { CAMERA_PRESETS, createSceneHost } from '@/composables/vrm/scene'
import LoadingScreen from '@/components/system/LoadingScreen.vue'
import { fetchFullState, fetchSkins } from '@/services/karada-rest'
import { useAudioStore } from '@/stores/audio'
import { useAvatarStore } from '@/stores/avatar'
import { useConnectionStore } from '@/stores/connection'
import { useSettingsStore } from '@/stores/settings'

declare global {
  interface Window {
    __stage?: Record<string, unknown> & { p2l?: P2lRenderer }
  }
}

const canvasRef = ref<HTMLCanvasElement | null>(null)
const p2lCanvasRef = ref<HTMLCanvasElement | null>(null)
const containerRef = ref<HTMLElement | null>(null)
const loadError = ref<string | null>(null)
const modelLoading = ref(false)
const rigLoading = ref(false)
/** 0–1 during VRM download, null while retargeting animations afterward
 * (that phase has no measurable byte size). */
const loadProgress = ref<number | null>(0)
const loadLabel = ref('summoning…')

/** Stage zoom/pan for the p2l renderer. VRM keeps its OrbitControls. */
const stageZoom = ref(1)
const stagePan = ref({ x: 0, y: 0 })
const stagePointers = new Map<number, { x: number, y: number }>()
const stageDrag = ref<{ id: number, x: number, y: number, panX: number, panY: number } | null>(null)
const stagePinch = ref<{
  startDist: number
  startZoom: number
  startPan: { x: number, y: number }
  startMid: { x: number, y: number }
} | null>(null)
const stageDragging = computed(() => stageDrag.value !== null || stagePinch.value !== null)
const lastTap = ref<{ time: number, x: number, y: number } | null>(null)

function applyStageView(): void {
  p2l.value?.setView(stageZoom.value, stagePan.value.x, stagePan.value.y)
}

function clampZoom(value: number): number {
  return Math.min(6, Math.max(0.5, value))
}

/** Keep the point under `anchor` fixed while zoom changes. */
function anchoredPan(
  anchor: { x: number, y: number },
  before: number,
  after: number,
  base: { x: number, y: number },
): { x: number, y: number } {
  const rect = containerRef.value?.getBoundingClientRect()
  if (!rect) return { ...base }
  const sx = anchor.x - (rect.left + rect.width / 2)
  const sy = anchor.y - (rect.top + rect.height / 2)
  const ratio = after / before
  return {
    x: sx - (sx - base.x) * ratio,
    y: sy - (sy - base.y) * ratio,
  }
}

function pointerMidpoint(): { x: number, y: number } {
  const pts = [...stagePointers.values()]
  const a = pts[0]!
  const b = pts[1]!
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
}

function pointerDistance(): number {
  const pts = [...stagePointers.values()]
  const a = pts[0]!
  const b = pts[1]!
  return Math.hypot(a.x - b.x, a.y - b.y)
}

function onStageWheel(event: WheelEvent): void {
  if (rendererKind.value !== 'p2lrt') return
  event.preventDefault()
  const before = stageZoom.value
  const after = clampZoom(before * Math.exp(-event.deltaY * 0.0015))
  if (after === before) return
  stagePan.value = anchoredPan({ x: event.clientX, y: event.clientY }, before, after, stagePan.value)
  stageZoom.value = after
  applyStageView()
}

function onStagePointerDown(event: PointerEvent): void {
  if (rendererKind.value !== 'p2lrt' || (event.pointerType === 'mouse' && event.button !== 0)) return
  event.preventDefault()
  stagePointers.set(event.pointerId, { x: event.clientX, y: event.clientY })
  const target = event.currentTarget as HTMLElement
  try { target.setPointerCapture(event.pointerId) } catch { /* capture is best effort */ }
  if (stagePointers.size >= 2) {
    lastTap.value = null
    stagePinch.value = {
      startDist: pointerDistance(),
      startZoom: stageZoom.value,
      startPan: { ...stagePan.value },
      startMid: pointerMidpoint(),
    }
    stageDrag.value = null
  }
  else if (stagePointers.size === 1) {
    stageDrag.value = {
      id: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      panX: stagePan.value.x,
      panY: stagePan.value.y,
    }
    stagePinch.value = null
  }
}

function onStagePointerMove(event: PointerEvent): void {
  if (!stagePointers.has(event.pointerId)) return
  event.preventDefault()
  stagePointers.set(event.pointerId, { x: event.clientX, y: event.clientY })
  if (stagePinch.value && stagePointers.size >= 2) {
    const mid = pointerMidpoint()
    const after = clampZoom(stagePinch.value.startZoom * (pointerDistance() / stagePinch.value.startDist))
    const base = anchoredPan(stagePinch.value.startMid, stagePinch.value.startZoom, after, stagePinch.value.startPan)
    stagePan.value = {
      x: base.x + (mid.x - stagePinch.value.startMid.x),
      y: base.y + (mid.y - stagePinch.value.startMid.y),
    }
    stageZoom.value = after
    applyStageView()
    return
  }
  const drag = stageDrag.value
  if (drag && drag.id === event.pointerId) {
    stagePan.value = {
      x: drag.panX + event.clientX - drag.x,
      y: drag.panY + event.clientY - drag.y,
    }
    applyStageView()
  }
}

function onStagePointerUp(event: PointerEvent): void {
  if (!stagePointers.has(event.pointerId)) return
  stagePointers.delete(event.pointerId)
  const target = event.currentTarget as HTMLElement
  try { if (target.hasPointerCapture(event.pointerId)) target.releasePointerCapture(event.pointerId) } catch { /* best effort */ }
  if (event.type === 'pointerup' && event.pointerType === 'touch' && !stagePinch.value) {
    const now = Date.now()
    const last = lastTap.value
    if (last && now - last.time < 450 && Math.hypot(event.clientX - last.x, event.clientY - last.y) < 28) {
      resetStageView()
      lastTap.value = null
    }
    else {
      lastTap.value = { time: now, x: event.clientX, y: event.clientY }
    }
  }
  if (stagePointers.size >= 2) {
    lastTap.value = null
    stagePinch.value = {
      startDist: pointerDistance(),
      startZoom: stageZoom.value,
      startPan: { ...stagePan.value },
      startMid: pointerMidpoint(),
    }
    stageDrag.value = null
  }
  else if (stagePointers.size === 1) {
    const [id, pt] = [...stagePointers.entries()][0]!
    stageDrag.value = { id, x: pt.x, y: pt.y, panX: stagePan.value.x, panY: stagePan.value.y }
    stagePinch.value = null
  }
  else {
    stageDrag.value = null
    stagePinch.value = null
  }
}

function resetStageView(): void {
  stageZoom.value = 1
  stagePan.value = { x: 0, y: 0 }
  applyStageView()
}

const audio = useAudioStore()
const avatar = useAvatarStore()
const connection = useConnectionStore()
const settings = useSettingsStore()

const host = shallowRef<SceneHost | null>(null)
const currentVrm = shallowRef<VRM | null>(null)
const driver = shallowRef<AvatarDriver | null>(null)
const facial = shallowRef<FacialDriver | null>(null)
const eyes = shallowRef<EyeSaccadeDriver | null>(null)
const p2l = shallowRef<P2lRenderer | null>(null)

/**
 * Which renderer draws this Stage. `p2lrt` requires both the user flag and a
 * server-supplied `avatar_model` of that kind; anything else is the legacy VRM
 * path, which keeps its exact behaviour.
 */
const rendererKind = computed<'vrm' | 'p2lrt'>(() =>
  settings.avatarRenderer === 'p2lrt' && avatar.avatarModel?.kind === 'p2lrt' ? 'p2lrt' : 'vrm',
)

/**
 * Local rig fallback for the Stage-only build. The full integration sends
 * `avatar_model` from Karada; here the settings drawer supplies it so the
 * renderer switch works without DevTools. No clip map: the rig's modifier
 * motion clips are not idle animations and drive the hair and eyelashes
 * together, which looks wrong. Built-in blink, breathing and gaze stay on.
 */
const LOCAL_EXPRESSION_MAP: Record<string, string> = {
  idle: 'expr_idle',
  think: 'expr_think',
  touch: 'expr_touch',
  write: 'expr_write',
  talk: 'expr_talk',
  skin_change: 'expr_skin_change',
}
watch(
  () => [settings.avatarRenderer, settings.p2lRigUrl] as const,
  ([kind, url]) => {
    if (kind !== 'p2lrt' || !url)
      return
    avatar.handleMessage({
      type: 'avatar_model',
      kind: 'p2lrt',
      name: '2b',
      url,
      clip_map: {},
      expression_map: { ...LOCAL_EXPRESSION_MAP },
    })
  },
  { immediate: true },
)

let loadSequence = 0
let rigSequence = 0
let loadedRigUrl: string | null = null
let p2lIdleTime = 0

// The PSD2Live runtime BLINK behaviour does not drive this rig's eye-opacity
// channels, so Stage owns blinking with the standard Cubism eye parameters.
const P2L_BLINK_CLOSE_S = 0.08
const P2L_BLINK_HOLD_S = 0.04
const P2L_BLINK_OPEN_S = 0.1
let p2lBlinkNextIn = 2.5 + Math.random() * 3.5
let p2lBlinkPhase: 'idle' | 'close' | 'hold' | 'open' = 'idle'
let p2lBlinkPhaseTime = 0

function updateP2lBlink(delta: number): void {
  const renderer = p2l.value
  if (!renderer || rendererKind.value !== 'p2lrt')
    return
  let openness = 1
  if (p2lBlinkPhase === 'idle') {
    p2lBlinkNextIn -= delta
    if (p2lBlinkNextIn <= 0) {
      p2lBlinkPhase = 'close'
      p2lBlinkPhaseTime = 0
    }
  }
  else {
    p2lBlinkPhaseTime += delta
    if (p2lBlinkPhase === 'close') {
      openness = Math.max(0, 1 - p2lBlinkPhaseTime / P2L_BLINK_CLOSE_S)
      if (p2lBlinkPhaseTime >= P2L_BLINK_CLOSE_S) {
        p2lBlinkPhase = 'hold'
        p2lBlinkPhaseTime = 0
      }
    }
    else if (p2lBlinkPhase === 'hold') {
      openness = 0
      if (p2lBlinkPhaseTime >= P2L_BLINK_HOLD_S) {
        p2lBlinkPhase = 'open'
        p2lBlinkPhaseTime = 0
      }
    }
    else {
      openness = Math.min(1, p2lBlinkPhaseTime / P2L_BLINK_OPEN_S)
      if (p2lBlinkPhaseTime >= P2L_BLINK_OPEN_S) {
        p2lBlinkPhase = 'idle'
        p2lBlinkPhaseTime = 0
        p2lBlinkNextIn = 2.5 + Math.random() * 3.5
      }
    }
  }
  renderer.setParameter('ParamEyeLOpen', openness)
  renderer.setParameter('ParamEyeROpen', openness)
}

async function loadBlendshapeMap(modelUrl: string): Promise<BlendshapeMap> {
  try {
    const skinName = /\/skins\/([^/]+)\//.exec(modelUrl)?.[1]?.toLowerCase()
    const skins = await fetchSkins()
    const skin = skins.find(s => s.name.toLowerCase() === skinName) ?? skins[0]
    const persona = skin?.persona as { blendshape_map?: BlendshapeMap } | undefined
    return persona?.blendshape_map ?? {}
  }
  catch {
    return {}
  }
}

const { width, height } = useElementSize(containerRef)

async function switchModel(url: string): Promise<void> {
  const sceneHost = host.value
  if (!sceneHost)
    return
  const seq = ++loadSequence
  modelLoading.value = true
  loadError.value = null
  loadProgress.value = 0
  loadLabel.value = 'downloading model…'
  try {
    const vrm = await loadVrm(url, (fraction) => {
      if (seq === loadSequence)
        loadProgress.value = fraction
    })
    if (seq !== loadSequence) {
      // A newer model swap superseded this load.
      disposeVrm(vrm)
      return
    }
    loadProgress.value = null
    loadLabel.value = 'preparing animations…'
    if (currentVrm.value) {
      driver.value?.dispose()
      driver.value = null
      facial.value?.dispose()
      facial.value = null
      eyes.value = null
      sceneHost.avatarRoot.remove(currentVrm.value.scene)
      disposeVrm(currentVrm.value)
    }
    sceneHost.avatarRoot.add(vrm.scene)
    currentVrm.value = vrm

    const newFacial = new FacialDriver(vrm, await loadBlendshapeMap(url))
    newFacial.setFaceValues(avatar.faceValues)
    newFacial.setOverlay(avatar.expressionTargets)

    // The driver preloads idle + replays the server's current animation, so
    // the model is added already animating (no visible T-pose).
    const newDriver = await createAvatarDriver(vrm, {
      modelUrl: url,
      onDescriptorState: state => newFacial.setDescriptorState(state),
    })
    if (seq !== loadSequence) {
      newDriver.dispose()
      newFacial.dispose()
      return
    }
    facial.value = newFacial
    driver.value = newDriver
    eyes.value = new EyeSaccadeDriver(vrm)
  }
  catch (err) {
    if (seq === loadSequence)
      loadError.value = err instanceof Error ? err.message : String(err)
  }
  finally {
    if (seq === loadSequence)
      modelLoading.value = false
  }
}

// ── p2lrt rig lifecycle ──────────────────────────────────────────────────────

function disposeRig(): void {
  rigSequence++
  p2l.value?.dispose()
  p2l.value = null
  loadedRigUrl = null
  rigLoading.value = false
  if (window.__stage)
    delete window.__stage.p2l
}

async function ensureRig(model: AvatarModelMessage): Promise<void> {
  const canvas = p2lCanvasRef.value
  if (!canvas)
    return
  if (p2l.value && loadedRigUrl === model.url) {
    p2l.value.updateMaps(model.clip_map, model.expression_map)
    return
  }
  const seq = ++rigSequence
  rigLoading.value = true
  loadError.value = null
  loadLabel.value = 'loading rig…'
  try {
    const renderer = await createP2lRenderer(canvas, {
      playerUrl: joinAssetUrl(import.meta.env.BASE_URL, 'p2l/p2l.js'),
      wasmUrl: joinAssetUrl(import.meta.env.BASE_URL, 'p2l/p2l_runtime.wasm'),
      rigUrl: model.url,
      clipMap: model.clip_map,
      expressionMap: model.expression_map,
    })
    if (seq !== rigSequence) {
      // A newer rig swap superseded this load.
      renderer.dispose()
      return
    }
    p2l.value?.dispose()
    p2l.value = renderer
    loadedRigUrl = model.url
    applyStageView()
    renderer.playState(avatar.avatarClip?.state ?? 'idle')
    renderer.setExpressions(avatar.avatarExpressions)
    if (window.__stage)
      window.__stage.p2l = renderer
  }
  catch (err) {
    if (seq === rigSequence)
      loadError.value = err instanceof Error ? err.message : String(err)
  }
  finally {
    if (seq === rigSequence)
      rigLoading.value = false
  }
}

/** Keep the active renderer in sync with the flag + the server's model. */
function syncRenderer(): void {
  if (rendererKind.value === 'p2lrt' && avatar.avatarModel)
    void ensureRig(avatar.avatarModel)
  else
    disposeRig()
}

onMounted(async () => {
  const canvas = canvasRef.value
  if (!canvas)
    return

  const sceneHost = createSceneHost(canvas)
  host.value = sceneHost
  sceneHost.applyCameraPreset(CAMERA_PRESETS[settings.cameraPreset])

  sceneHost.onFrame((delta) => {
    driver.value?.update(delta)
    facial.value?.setVisemes(audio.sampleVisemes())
    facial.value?.update(delta)
    eyes.value?.update(delta)
    currentVrm.value?.update(delta)
    // The p2l player self-drives its own frame loop; the host only feeds it
    // the neutral lip-sync scalar from the audio analyser.
    p2l.value?.setLipSync(lipLevelFromVisemes(audio.sampleVisemes()))
    // The export has body deformers but no idle clip drives them, so without
    // this the skirt, legs and hands stay frozen. Keep it gentle: the head and
    // neck deformers rotate about different pivots, so ParamBodyAngleX and the
    // runtime BREATH sway (ParamAngleX/Y/Z) slide the jaw off the neck.
    // ParamBodyAngleY and ParamBreath move head and neck together.
    if (p2l.value && rendererKind.value === 'p2lrt') {
      p2lIdleTime += delta
      p2l.value.setParameter('ParamBodyAngleX', 0)
      p2l.value.setParameter('ParamBodyAngleY', Math.sin(p2lIdleTime * 0.55) * 1.5)
      p2l.value.setParameter('ParamBreath', (Math.sin(p2lIdleTime * 1.1) + 1) * 0.2)
      updateP2lBlink(delta)
    }
  })

  connection.connect()

  // Initial avatar state comes from REST (works even before the WS handshake
  // finishes and regardless of which socket variant we ride).
  try {
    const state = await fetchFullState()
    if (!avatar.model && state.vrm_model?.url) {
      avatar.model = {
        name: state.vrm_model.name ?? '',
        url: state.vrm_model.url,
      }
    }
    if (state.face_values)
      avatar.faceValues = state.face_values

    // Renderer-neutral late join: the state endpoint reports the active rig and
    // its clip alongside the VRM fields. Seed it only if the socket hasn't
    // already delivered a fresher model.
    const rig = state.avatar?.avatar_model
    if (!avatar.avatarModel && rig?.kind === 'p2lrt' && rig.url) {
      const model: AvatarModelMessage = {
        type: 'avatar_model',
        kind: rig.kind,
        name: rig.name ?? '',
        url: rig.url,
        clip_map: rig.clip_map ?? {},
        expression_map: rig.expression_map ?? {},
        ...(rig.hash ? { hash: rig.hash } : {}),
        restore: true,
      }
      avatar.handleMessage(model)
      const clip = state.avatar?.avatar_clip
      if (clip) {
        avatar.handleMessage({
          type: 'avatar_clip',
          state: clip.state,
          clip_id: clip.clip_id,
          started_at: clip.started_at,
          layer: clip.layer,
          restore: true,
        })
      }
      for (const expression of state.avatar?.avatar_expressions ?? [])
        avatar.handleMessage({ type: 'avatar_expression', id: expression.id, intensity: expression.intensity, restore: true })
    }

    syncRenderer()

    // Late join mid-utterance: replay the current TTS clip seeked to where
    // the server says it is (may be blocked by autoplay policy until the
    // first user gesture — that's fine, the next utterance will play).
    const currentAudio = state.audio as { url?: string, offset_s?: number } | null
    if (currentAudio?.url) {
      audio.scheduleTts(
        { type: 'tts-play', ...currentAudio, url: currentAudio.url },
        currentAudio.offset_s ?? 0,
      )
    }
  }
  catch (err) {
    loadError.value = `Backend unreachable: ${err instanceof Error ? err.message : String(err)}`
    syncRenderer()
  }
})

watch(() => avatar.model?.url, (url) => {
  // The legacy VRM path only runs when it is the selected renderer.
  if (url && rendererKind.value === 'vrm')
    void switchModel(url)
})

watch([() => avatar.avatarModel, () => settings.avatarRenderer], () => {
  syncRenderer()
})

watch(rendererKind, (kind) => {
  if (kind === 'vrm' && avatar.model?.url && !currentVrm.value)
    void switchModel(avatar.model.url)
})

watch(() => avatar.avatarClip, (event) => {
  if (event)
    p2l.value?.applyClipEvent(event)
})

watch(() => avatar.avatarExpressions, (expressions) => {
  p2l.value?.setExpressions(expressions)
})

watch(() => avatar.animationEvent, (event) => {
  if (event && driver.value)
    void driver.value.applyAnimationEvent(event)
})

watch(() => avatar.preloadEvent, (event) => {
  if (event && driver.value)
    driver.value.applyPreloadEvent(event)
})

watch(() => avatar.faceValues, (values) => {
  facial.value?.setFaceValues(values)
})

watch(() => avatar.expressionTargets, (targets) => {
  facial.value?.setOverlay(targets)
})

watch(() => settings.cameraPreset, (preset) => {
  host.value?.applyCameraPreset(CAMERA_PRESETS[preset])
})

watch([width, height], ([w, h]) => {
  if (w && h)
    host.value?.setSize(w, h)
})

onBeforeUnmount(() => {
  loadSequence++
  disposeRig()
  driver.value?.dispose()
  driver.value = null
  facial.value?.dispose()
  facial.value = null
  eyes.value = null
  if (currentVrm.value) {
    host.value?.avatarRoot.remove(currentVrm.value.scene)
    disposeVrm(currentVrm.value)
    currentVrm.value = null
  }
  host.value?.dispose()
  host.value = null
  connection.disconnect()
})
</script>

<template>
  <div ref="containerRef" class="relative h-full w-full">
    <canvas ref="canvasRef" v-show="rendererKind !== 'p2lrt'" class="block h-full w-full" />
    <div
      v-show="rendererKind === 'p2lrt'"
      class="stage-zoom-layer absolute inset-0"
      :class="{ 'stage-dragging': stageDragging }"
      @wheel="onStageWheel"
      @pointerdown="onStagePointerDown"
      @pointermove="onStagePointerMove"
      @pointerup="onStagePointerUp"
      @pointercancel="onStagePointerUp"
      @dblclick="resetStageView"
    >
      <canvas ref="p2lCanvasRef" class="block h-full w-full" />
    </div>
    <div
      v-if="rendererKind === 'p2lrt'"
      class="pointer-events-none absolute left-3 top-3 inline-flex items-center gap-2 rounded-md bg-slate-950/70 px-2 py-1 text-xs text-slate-200 sm:left-auto sm:right-3 sm:top-auto sm:bottom-3"
    >
      <span>
        {{ Math.round(stageZoom * 100) }}%
        <span class="hidden sm:inline"> · wheel/pinch to zoom · drag to pan</span>
      </span>
      <button
        type="button"
        class="pointer-events-auto rounded bg-slate-800 px-1.5 py-0.5 text-slate-100 hover:bg-slate-700"
        aria-label="Reset stage zoom"
        @click.stop="resetStageView"
      >
        reset
      </button>
    </div>
    <LoadingScreen v-if="modelLoading || rigLoading" :progress="loadProgress" :label="loadLabel" />
    <div
      v-if="loadError"
      class="absolute bottom-4 left-1/2 max-w-lg -translate-x-1/2 rounded-lg bg-red-900/80 px-4 py-2 text-sm text-red-100"
    >
      {{ loadError }}
    </div>
  </div>
</template>

<style scoped>
.stage-zoom-layer {
  cursor: grab;
  touch-action: none;
}

.stage-zoom-layer.stage-dragging {
  cursor: grabbing;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.3s ease;
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>
