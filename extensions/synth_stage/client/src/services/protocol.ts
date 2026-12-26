/**
 * Typed contract for the SyntH `/ws` socket.
 *
 * This is the single choke point between the Stage app and the backend's WS
 * schema. The shapes mirror the dispatch in `res/synth_webui/js/chat-window.mjs`
 * (client) and `core/webui.py` / `core/animation_handler.py` (server). If the
 * backend adds a message type, add it here — unknown types are logged, not
 * dropped silently.
 */

// ── Server → client ──────────────────────────────────────────────────────────

export interface SessionMessage {
  type: 'session'
  session_id: string
  /** Renderer the server wants this client to use, when it has an opinion.
   * Absent means "keep whatever you already do" (the VRM path today). */
  renderer?: AvatarRendererKind
}

export interface ChatMessage {
  type: 'message'
  sender: 'synth' | 'user' | string
  text: string
  ts?: number
  timestamp?: number
  attachments?: AttachmentMeta[]
  tts_url?: string
}

export interface MessageAck {
  type: 'message_ack'
}

export type ActionPhase = 'THINKING' | 'WRITING' | 'TALKING' | 'IDLE'

export interface ActionStateMessage {
  type: 'action_state'
  phase: ActionPhase | string
  action_id?: string | null
  component?: string | null
}

/** Karada v2: server sends only state + descriptor id + start time; the
 * client resolves the descriptor and owns intro→loop→outro playback. */
export interface VrmAnimationV2Message {
  type: 'vrm_animation_v2'
  state: string
  descriptor: string | null
  started_at: number
}

export interface VrmPreloadMessage {
  type: 'vrm_preload'
  state: string
  file: string | null
  /** Unlike `vrm_animation_v2`, the server puts the parsed descriptor-data
   * *object* here (`animation_handler.py::_preload_animation`), not an id
   * string. Treat a string as a resolvable id, anything else as opaque. */
  descriptor?: string | Record<string, unknown> | null
}

export interface VrmFaceMessage {
  type: 'vrm_face'
  values: Record<string, number>
}

export interface VrmExpressionSetMessage {
  type: 'vrm_expression_set'
  targets?: Record<string, number>
  name?: string
  intensity?: number
}

export interface VrmExpressionClearMessage {
  type: 'vrm_expression_clear'
}

export interface VrmModelMessage {
  type: 'vrm_model'
  name: string
  url: string
}

// ── Renderer-neutral avatar family (Phase 1 contract) ────────────────────────
//
// Mirrors the payloads built in `core/avatar_contract.py`. A renderer that is not
// VRM (a PSD2Live rig today) is driven by these; the `vrm_*` shapes above stay
// exactly as they are for the legacy path. Nothing dispatches them yet — Phase 3
// does, behind the capability handshake. `restore: true` carries the same meaning
// as it does on the VRM replay: this is the current state, not a new transition.

/** Renderer kinds the neutral family defines. Only PSD2Live's `p2lrt` so far. */
export type AvatarRendererKind = 'p2lrt'

export interface AvatarModelMessage {
  type: 'avatar_model'
  kind: AvatarRendererKind
  name: string
  url: string
  /** Content hash for client-cache validation, when the server has one. */
  hash?: string
  /** Logical Karada state (`idle`, `think`, `touch`, `write`, `talk`, `skin_change`) -> p2l clip ID. */
  clip_map: Record<string, string>
  /** Logical expression name -> p2l expression ID. */
  expression_map: Record<string, string>
  restore?: boolean
}

/** One clip, addressed by rig clip ID instead of a `.fbx.json` descriptor. */
export interface AvatarClipMessage {
  type: 'avatar_clip'
  state: string
  clip_id: string
  started_at: number
  /** p2l priority layer, 0..15 (`p2l_play_layer`). */
  layer: number
  restore?: boolean
}

/** One expression, addressed by p2l expression ID; several may be active at once. */
export interface AvatarExpressionMessage {
  type: 'avatar_expression'
  id: string
  /** 0..1, as in `core.avatar_contract`. */
  intensity: number
  restore?: boolean
}

export interface AvatarExpressionClearMessage {
  type: 'avatar_expression_clear'
}

export interface TtsPlayMessage {
  type: 'tts-play'
  url: string
  text?: string
  audio_duration_s?: number
  lipsync?: LipsyncData | null
  /** Present only in late-join replays (GET /api/karada/state/audio). */
  offset_s?: number
  /**
   * Shared by every chunk of one sentence-streamed reply (see
   * `plugins/vox_plugin.py::_speak_chunked`); absent on single-shot replies,
   * where each `tts-play` is its own turn. Used to queue same-turn chunks
   * for gapless playback instead of each one interrupting the last — see
   * `stores/audio.ts::scheduleTts`.
   */
  turn_id?: string
}

export type ServerMessage =
  | SessionMessage
  | ChatMessage
  | MessageAck
  | ActionStateMessage
  | VrmAnimationV2Message
  | VrmPreloadMessage
  | VrmFaceMessage
  | VrmExpressionSetMessage
  | VrmExpressionClearMessage
  | VrmModelMessage
  | AvatarModelMessage
  | AvatarClipMessage
  | AvatarExpressionMessage
  | AvatarExpressionClearMessage
  | TtsPlayMessage

// ── Client → server ──────────────────────────────────────────────────────────

export interface HelloMessage {
  type: 'hello'
  client_type: string
  capabilities?: string[]
  has_assets?: string[]
  /** Renderer kinds this client can draw, e.g. `['p2lrt']`. Absent means the
   * legacy VRM path only. This is the kill switch: the server picks a renderer
   * per session from this list and never has to cut every client over at once. */
  avatar_capabilities?: AvatarRendererKind[]
}

export interface UserTextMessage {
  text: string
  attachments?: AttachmentMeta[]
  is_voice_input?: boolean
}

export type ClientMessage = HelloMessage | UserTextMessage

// ── Shared payload fragments ─────────────────────────────────────────────────

export interface AttachmentMeta {
  url?: string
  name?: string
  [key: string]: unknown
}

/** Server-precomputed lipsync payload attached to tts-play. Treated as an
 * opaque frame container by the transport; interpreted in lib/lipsync. */
export interface LipsyncData {
  [key: string]: unknown
}
