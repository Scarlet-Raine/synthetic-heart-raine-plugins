// Theme-hue mechanism (chromatic CSS variable) adapted from Project AIRI's
// stage-web App.vue — https://github.com/moeru-ai/airi (MIT). See NOTICE.md.
import { useLocalStorage } from '@vueuse/core'
import { defineStore } from 'pinia'
import { watchEffect } from 'vue'

export const DEFAULT_THEME_HUE = 220.44

export type MicMode = 'off' | 'push-to-talk' | 'open'

export const useSettingsStore = defineStore('settings', () => {
  const themeHue = useLocalStorage('synth-stage/theme-hue', DEFAULT_THEME_HUE)
  const micMode = useLocalStorage<MicMode>('synth-stage/mic-mode', 'off')
  const apiToken = useLocalStorage('synth-stage/api-token', '')
  const cameraPreset = useLocalStorage<'portrait' | 'full-body'>(
    'synth-stage/camera-preset',
    'portrait',
  )

  const transparent = new URLSearchParams(window.location.search).get('transparent') === '1'

  /**
   * Renderer flag. `vrm` is the legacy path and stays fully live; `p2lrt`
   * enables the PSD2Live rig renderer *only when the active avatar model is
   * that kind* (`avatar_model.kind === 'p2lrt'`). Default `vrm` is the safe
   * fallback: a client with no rig still draws the VRM.
   */
  const avatarRenderer = useLocalStorage<'vrm' | 'p2lrt'>(
    'synth-stage/avatar-renderer',
    'vrm',
  )
  /** Local rig used when p2lrt is selected and the server sends no avatar_model. */
  const p2lRigUrl = useLocalStorage(
    'synth-stage/p2l-rig-url-v2',
    '/stage/p2l/avatar.p2lrt',
  )

  watchEffect(() => {
    document.documentElement.style.setProperty('--chromatic-hue', themeHue.value.toString())
  })

  if (transparent)
    document.body.classList.add('transparent')

  return { themeHue, micMode, apiToken, cameraPreset, transparent, avatarRenderer, p2lRigUrl }
})
