/**
 * Pure mapping helpers for the PSD2Live (`p2lrt`) renderer.
 *
 * Kept free of runtime imports (types only) so the narrow unit test can run
 * under `node --test` against the TypeScript source without a bundler. These
 * are the decisions the renderer wrapper makes: how a logical Karada state
 * becomes a clip ID, how an expression name becomes a p2l expression ID, and
 * how an analyser sample becomes the runtime's single lip-sync level.
 */
import type { AvatarModelMessage } from '@/services/protocol'

/** The runtime's `p2l_lip_sync` takes one level in this range. */
export const LIP_LEVEL_MAX = 1

/** `AnalyserLipSyncDriver` caps mouth-open at 0.7; rescale to the runtime's 0..1. */
export const MOUTH_OPEN_VISEME_CAP = 0.7

/** Clamp any analyser output to the runtime's 0..1 lip-sync level. NaN rests closed. */
export function clampLipLevel(value: number): number {
  if (!Number.isFinite(value) || value <= 0)
    return 0
  if (value >= LIP_LEVEL_MAX)
    return LIP_LEVEL_MAX
  return value
}

/** Mouth openness (0..cap) from a time-domain analyser buffer, before smoothing. */
export function mouthOpenFromSamples(samples: Uint8Array): number {
  if (samples.length === 0)
    return 0
  let sumSquares = 0
  for (const value of samples) {
    const centered = (value - 128) / 128
    sumSquares += centered * centered
  }
  const rms = Math.sqrt(sumSquares / samples.length)
  // Perceptual curve, matching the legacy viewer: quiet speech still moves the mouth.
  return Math.sqrt(rms) * 1.6
}

/** The neutral scalar for `p2l_lip_sync`, 0..1, from a time-domain analyser buffer. */
export function lipLevelFromSamples(samples: Uint8Array): number {
  return clampLipLevel(mouthOpenFromSamples(samples) / MOUTH_OPEN_VISEME_CAP)
}

/** The neutral scalar from the VRM viseme sample the audio store already computes. */
export function lipLevelFromVisemes(visemes: Readonly<Record<string, number | undefined>>): number {
  const open = visemes.A ?? visemes.a ?? 0
  return clampLipLevel(open / MOUTH_OPEN_VISEME_CAP)
}

/**
 * Logical Karada state -> p2l clip ID, via the model's `clip_map`.
 * Falls back to `idle` so a rig missing an optional state still rests rather
 * than freezing. Unknown model -> null (nothing to play).
 */
export function resolveClipId(
  model: Pick<AvatarModelMessage, 'clip_map'> | null | undefined,
  state: string,
): string | null {
  if (!model)
    return null
  return model.clip_map[state] ?? model.clip_map.idle ?? null
}

/** Logical expression name -> p2l expression ID. Unknown name -> null. */
export function resolveExpressionId(
  model: Pick<AvatarModelMessage, 'expression_map'> | null | undefined,
  name: string,
): string | null {
  if (!model)
    return null
  return model.expression_map[name] ?? null
}

/** Join a Vite `BASE_URL` with a static asset path, tolerating a missing trailing slash. */
export function joinAssetUrl(base: string, file: string): string {
  const prefix = base.endsWith('/') ? base : `${base}/`
  return `${prefix}${file.replace(/^\/+/, '')}`
}
