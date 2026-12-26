/**
 * PSD2Live (`p2lrt`) Stage renderer.
 *
 * A thin wrapper around the vendored MIT WebAssembly player
 * (`frontend/public/p2l/p2l.js`, `P2LPlayer.create(canvas, wasmUrl, rigUrl)`),
 * translating the renderer-neutral avatar events (`avatar_model`, `avatar_clip`,
 * `avatar_expression`, `avatar_expression_clear`) into the player's calls.
 *
 * The player is not an npm dependency: `p2l.js` is served as a static ES module
 * and loaded with a dynamic `import()` of its URL. That keeps the bundler out of
 * the WASM module and lets the runtime be swapped by replacing public/p2l/.
 *
 * The vendored player owns its own requestAnimationFrame loop (it calls
 * `start()` itself), so this wrapper has no `update()`: the host only pushes
 * input (clips, expressions, lip-sync level) and disposes it.
 */
import type {
  AvatarClipMessage,
  AvatarExpressionMessage,
  AvatarModelMessage,
} from '@/services/protocol'

import { clampLipLevel, resolveClipId, resolveExpressionId } from './mapping'

/** The subset of the vendored `P2LPlayer` this wrapper uses. */
export interface P2LPlayerHandle {
  readonly clips: string[]
  readonly parameters: string[]
  readonly expressions: string[]
  readonly width: number
  readonly height: number
  /** Native view transform in CSS pixels, used for zoom and pan. */
  view: { zoom: number, x: number, y: number }
  play: (id: string | null) => void
  expression: (id: string | null) => void
  lipSync: (level: number) => void
  lookAt: (x: number, y: number) => void
  setParameter: (id: string, value: number) => void
  behaviors: (flags: number) => void
  stop: () => void
  start: () => void
  update: (dt: number) => void
  draw: () => void
  dispose: () => void
}

interface P2LPlayerModule {
  P2LPlayer: {
    create: (canvas: HTMLCanvasElement, wasmUrl: string, rigUrl: string) => Promise<P2LPlayerHandle>
  }
}

export interface CreateP2lRendererOptions {
  /** URL of the vendored `p2l.js` ES module. */
  playerUrl: string
  /** URL of the vendored `p2l_runtime.wasm`. */
  wasmUrl: string
  /** URL of the `.p2lrt` rig. */
  rigUrl: string
  /** Logical Karada state -> p2l clip ID. */
  clipMap?: Record<string, string>
  /** Logical expression name -> p2l expression ID. */
  expressionMap?: Record<string, string>
}

export class P2lRenderer {
  private disposed = false

  constructor(
    private readonly player: P2LPlayerHandle,
    private clipMap: Record<string, string>,
    private expressionMap: Record<string, string>,
  ) {}

  get clips(): readonly string[] {
    return this.player.clips
  }

  get expressions(): readonly string[] {
    return this.player.expressions
  }

  get parameters(): readonly string[] {
    return this.player.parameters
  }

  get width(): number {
    return this.player.width
  }

  get height(): number {
    return this.player.height
  }

  /** Apply a native zoom/pan transform without upscaling the rendered canvas. */
  setView(zoom: number, x: number, y: number): void {
    this.player.view.zoom = zoom
    this.player.view.x = x
    this.player.view.y = y
  }

  /** Replace the maps when a new `avatar_model` arrives for the same rig. */
  updateMaps(clipMap: Record<string, string>, expressionMap: Record<string, string>): void {
    this.clipMap = clipMap
    this.expressionMap = expressionMap
  }

  /** Play the clip a logical state maps to (used for the initial idle). */
  playState(state: string): void {
    this.play(resolveClipId({ clip_map: this.clipMap }, state))
  }

  /** Play one `avatar_clip` event's clip. */
  applyClipEvent(event: AvatarClipMessage): void {
    this.play(event.clip_id)
  }

  /** Fade to one `avatar_expression` event's expression. */
  applyExpressionEvent(event: AvatarExpressionMessage): void {
    const id = resolveExpressionId({ expression_map: this.expressionMap }, event.id) ?? event.id
    if (this.player.expressions.includes(id))
      this.player.expression(id)
  }

  /**
   * Apply a full expression set (logical name or raw p2l ID -> intensity).
   *
   * The vendored player exposes a single `expression(id)` call, so several
   * simultaneous expressions collapse to the highest-intensity one. That is a
   * player-API limit, not a contract limit (`core/avatar_contract.py` allows
   * several); it is recorded here rather than silently dropping the set.
   */
  setExpressions(expressions: Record<string, number>): void {
    let bestId: string | null = null
    let bestIntensity = 0
    for (const [name, intensity] of Object.entries(expressions)) {
      if (!(intensity > bestIntensity))
        continue
      const id = resolveExpressionId({ expression_map: this.expressionMap }, name) ?? name
      if (this.player.expressions.includes(id)) {
        bestId = id
        bestIntensity = intensity
      }
    }
    this.player.expression(bestId)
  }

  clearExpressions(): void {
    this.player.expression(null)
  }

  /** Push the neutral 0..1 lip-sync scalar to the runtime. */
  setLipSync(level: number): void {
    const value = clampLipLevel(level)
    this.player.lipSync(value)
    // lipSync() re-enables BLINK | BREATH | LOOK | LIP_SYNC internally.
    // BLINK does not drive this rig's eye-opacity channels, and BREATH drives
    // ParamAngleX/Y/Z into a large head sway that separates the jaw from the
    // neck (the head and neck deformers rotate about different pivots). Keep
    // LOOK and LIP_SYNC only, so Stage owns blinking and the gentle body idle.
    this.player.behaviors(4 | 8)
    // Some exports ship a mouth warp but no parameter with the LipSync role;
    // p2l_lip_sync is then a no-op. Drive the standard Cubism mouth parameter
    // as well so those rigs still talk. Harmless when the role is present.
    this.player.setParameter('ParamMouthOpenY', value)
  }

  lookAt(x: number, y: number): void {
    this.player.lookAt(x, y)
  }

  setParameter(id: string, value: number): void {
    this.player.setParameter(id, value)
  }

  dispose(): void {
    if (this.disposed)
      return
    this.disposed = true
    this.player.dispose()
  }

  private play(id: string | null): void {
    if (this.disposed)
      return
    if (id != null && !this.player.clips.includes(id))
      return
    this.player.play(id)
  }
}

/**
 * Load the vendored player module, create a player on `canvas`, and wrap it.
 * The player starts its own frame loop; dispose it with `P2lRenderer.dispose()`.
 */
export async function createP2lRenderer(
  canvas: HTMLCanvasElement,
  options: CreateP2lRendererOptions,
): Promise<P2lRenderer> {
  const module = (await import(/* @vite-ignore */ options.playerUrl)) as P2LPlayerModule
  const create = module?.P2LPlayer?.create
  if (typeof create !== 'function')
    throw new Error('p2l player module did not export P2LPlayer.create')
  const player = await create(canvas, options.wasmUrl, options.rigUrl)
  return new P2lRenderer(player, options.clipMap ?? {}, options.expressionMap ?? {})
}

export type { AvatarModelMessage }
