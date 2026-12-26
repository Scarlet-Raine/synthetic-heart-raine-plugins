/**
 * PSD2Live lip sync: an analyser-backed driver that produces the runtime's
 * single neutral scalar (`p2l_lip_sync(level)`) instead of VRM viseme weights.
 *
 * Two entry points share the same pure conversion (see `./mapping`):
 *
 * - `P2lLipSyncDriver` attaches to an `AudioNode` and produces the scalar per
 *   frame. It keeps the `LipSyncDriver` shape (so it can stand in anywhere a
 *   viseme driver is accepted) and adds `sampleLevel()` for the p2l path.
 * - `lipLevelFromVisemes` converts the sample the audio store already computes
 *   (`analyser -> VisemeWeights`) into the same scalar, which is what Stage
 *   uses on the existing per-utterance analyser without a second audio graph.
 */
import type { LipsyncData } from '@/services/protocol'
import type { LipSyncDriver } from '@/lib/lipsync'
import type { VisemeWeights } from '@/composables/vrm/face'

import { clampLipLevel, lipLevelFromSamples, MOUTH_OPEN_VISEME_CAP } from './mapping'

const SMOOTHING = 0.35

export class P2lLipSyncDriver implements LipSyncDriver {
  private analyser: AnalyserNode | null = null
  private buffer: Uint8Array<ArrayBuffer> | null = null
  private smoothed = 0

  attach(source: AudioNode, context: AudioContext, _meta?: LipsyncData | null): void {
    this.detach()
    const analyser = context.createAnalyser()
    analyser.fftSize = 256
    analyser.smoothingTimeConstant = 0.2
    source.connect(analyser)
    // Pull the graph: an analyser with no output reads silence in some browsers.
    analyser.connect(context.destination)
    this.analyser = analyser
    this.buffer = new Uint8Array(analyser.frequencyBinCount)
  }

  /** The neutral scalar for `p2l_lip_sync`, 0..1, smoothed across frames. */
  sampleLevel(): number {
    if (!this.analyser || !this.buffer)
      return 0
    this.analyser.getByteTimeDomainData(this.buffer)
    const target = lipLevelFromSamples(this.buffer) * MOUTH_OPEN_VISEME_CAP
    this.smoothed += (target - this.smoothed) * SMOOTHING
    return clampLipLevel(this.smoothed / MOUTH_OPEN_VISEME_CAP)
  }

  /** `LipSyncDriver` parity: the same level as the mouth-open viseme. */
  sample(): VisemeWeights {
    const level = this.sampleLevel()
    return level < 0.02 ? {} : { A: level * MOUTH_OPEN_VISEME_CAP }
  }

  detach(): void {
    this.analyser?.disconnect()
    this.analyser = null
    this.buffer = null
    this.smoothed = 0
  }
}
