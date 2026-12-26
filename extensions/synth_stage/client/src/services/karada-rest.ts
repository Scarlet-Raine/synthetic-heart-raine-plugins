/**
 * Typed client for the public Karada REST surface (`core/karada_api.py`).
 * All URLs are relative — same-origin in production (/stage) and proxied by
 * Vite in development. Every call goes through `withApiToken()` since this
 * whole surface sits behind `rest_router`'s `_require_api_token` dependency
 * when `settings.apiToken` is configured — see lib/api-token.ts.
 */
import { withApiToken } from '@/lib/api-token'

export interface KaradaAnimationState {
  state?: string
  descriptor?: string | null
  started_at?: number
  [key: string]: unknown
}

// ── Renderer-neutral avatar state (Phase 1 contract) ────────────────────────
//
// The Karada state endpoint and the socket replay carry these alongside the VRM
// fields until the legacy path is retired (Phase 5). Shapes mirror
// `core/avatar_contract.py`; nothing dispatches them yet.

export type AvatarRendererKind = 'p2lrt'

/** `p2l` behavior names a rig manifest may enable (runtime bits 1, 2, 4, 8). */
export type P2lBehavior = 'blink' | 'breathing' | 'gaze' | 'lip_sync'

/** Parameter roles a manifest may bind to rig parameters. All optional. */
export type P2lParameterRole =
  | 'lip_sync'
  | 'angle_x'
  | 'angle_y'
  | 'eye_l_open'
  | 'eye_r_open'
  | 'breath'

/**
 * `/skins/<skin>/avatar.json`, the manifest that sits beside the rig. It is the
 * only place a logical Karada state becomes a p2l clip ID, so `clip_map.idle` is
 * required.
 */
export interface P2lRigManifest {
  version: 1
  kind?: AvatarRendererKind
  /** File name inside the skin folder, e.g. `avatar.p2lrt`. Not a path. */
  rig: string
  /** Logical state (`idle`, `think`, `touch`, `write`, `talk`, `skin_change`) -> clip ID. */
  clip_map: Record<string, string>
  /** Logical expression name -> p2l expression ID. */
  expression_map?: Record<string, string>
  /** Rig parameter names that drive host-side behavior. */
  parameters?: Partial<Record<P2lParameterRole, string>>
  behaviors?: P2lBehavior[]
}

/** The rig currently active on the character, as the state endpoint reports it. */
export interface KaradaAvatarModelState {
  kind: AvatarRendererKind
  name?: string
  url: string
  hash?: string | null
  clip_map?: Record<string, string>
  expression_map?: Record<string, string>
}

export interface KaradaAvatarClipState {
  state: string
  clip_id: string
  started_at: number
  layer: number
}

export interface KaradaAvatarExpressionState {
  id: string
  intensity: number
}

export interface KaradaAvatarState {
  avatar_model?: KaradaAvatarModelState | null
  avatar_clip?: KaradaAvatarClipState | null
  avatar_expressions?: KaradaAvatarExpressionState[] | null
}

export interface KaradaFullState {
  vrm_model?: { name?: string, url?: string } | null
  animation?: KaradaAnimationState | null
  face_values?: Record<string, number> | null
  audio?: Record<string, unknown> | null
  /** Present once a p2l rig is the active avatar, alongside the VRM fields. */
  avatar?: KaradaAvatarState | null
  [key: string]: unknown
}

export interface AnimationManifestEntry {
  id?: string
  state?: string
  skin?: string
  animation_file?: string
  animation_url?: string | null
  descriptor_data?: DescriptorData | null
  category?: string
  [key: string]: unknown
}

export interface AnimationManifest {
  version: number
  animations: Record<string, AnimationManifestEntry>
}

export interface DescriptorSection {
  start_frame: number
  end_frame: number
}

/** `.fbx.json` descriptor sidecar — intro/loop/outro frame ranges plus
 * facial metadata. Consumed by the animation engine (composables/vrm). */
export interface DescriptorData {
  fps?: number
  intro?: DescriptorSection | null
  loop?: DescriptorSection | null
  outro?: DescriptorSection | null
  play_once?: boolean
  lipsync?: boolean
  blink?: unknown
  eye_movement?: unknown
  expressions?: Array<Record<string, unknown>>
  [key: string]: unknown
}

export interface SkinInfo {
  name: string
  has_model?: boolean
  has_animations?: boolean
  persona?: Record<string, unknown> | null
  preview_url?: string | null
  [key: string]: unknown
}

async function getJson<T>(url: string): Promise<T> {
  const resp = await fetch(withApiToken(url), { cache: 'no-store' })
  if (!resp.ok)
    throw new Error(`GET ${url} -> ${resp.status}`)
  return await resp.json() as T
}

export async function fetchFullState(): Promise<KaradaFullState> {
  return getJson<KaradaFullState>('/api/karada/state')
}

export async function fetchAnimationManifest(): Promise<AnimationManifest> {
  return getJson<AnimationManifest>('/api/karada/animations/manifest')
}

export async function resolveDescriptor(descriptorId: string): Promise<AnimationManifestEntry | null> {
  try {
    return await getJson<AnimationManifestEntry>(
      `/api/karada/animations/resolve?descriptor_id=${encodeURIComponent(descriptorId)}`,
    )
  }
  catch {
    return null
  }
}

export async function fetchSkins(): Promise<SkinInfo[]> {
  return getJson<SkinInfo[]>('/api/karada/skins')
}

/**
 * Switch the active skin/persona. Lives on the webui router
 * (`POST /api/skins/{name}/activate`), not the Karada action endpoint —
 * `/api/karada/action` only accepts `AnimationState` values (idle, think,
 * touch, write, talk, skin_change) and merely plays the skin_change
 * *animation*, it does not swap the model. The server broadcasts the
 * resulting `vrm_model` event to every connected client, this one included.
 * Token-gated on the backend (same `_require_api_token` as this file's other
 * routes) even though it doesn't live on the Karada router.
 */
export async function activateSkin(name: string): Promise<void> {
  const resp = await fetch(withApiToken(`/api/skins/${encodeURIComponent(name)}/activate`), { method: 'POST' })
  if (!resp.ok)
    throw new Error(`POST /api/skins/${name}/activate -> ${resp.status}`)
}

export async function postAction(
  action: string,
  options: { priority?: number, context_id?: string, loop?: boolean } = {},
): Promise<void> {
  const resp = await fetch(withApiToken('/api/karada/action'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action, ...options }),
  })
  if (!resp.ok)
    throw new Error(`POST /api/karada/action -> ${resp.status}`)
}

/**
 * Manifest cache with per-descriptor fallback resolution, mirroring
 * `_resolveKaradaAnimationDescriptor` in the legacy viewer.
 */
let manifestCache: AnimationManifest | null = null

export async function resolveAnimationDescriptor(
  descriptorId: string,
  forceRefresh = false,
): Promise<AnimationManifestEntry | null> {
  if (forceRefresh)
    manifestCache = null

  if (!manifestCache) {
    try {
      manifestCache = await fetchAnimationManifest()
    }
    catch {
      manifestCache = { version: 2, animations: {} }
    }
  }

  const cached = manifestCache.animations[descriptorId]
  if (cached)
    return cached

  const entry = await resolveDescriptor(descriptorId)
  if (entry)
    manifestCache.animations[descriptorId] = entry
  return entry
}
