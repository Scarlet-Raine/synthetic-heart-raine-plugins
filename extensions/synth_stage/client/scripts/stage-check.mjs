// Visual smoke check for SyntH Stage.
//
// Default (VRM): loads the app, waits for the VRM to render, probes the
// three.js canvas, captures console + a screenshot.
//
// Rig mode (p2lrt): pass a `.p2lrt` rig URL with `--rig=<url>` (or STAGE_RIG)
// and the script flips the avatar store to a p2lrt model, waits for the
// vendored WebAssembly player to attach, and reports its clip/expression
// counts plus a screenshot. This exercises the Phase 2/3b renderer selection
// without needing the backend to advertise a rig.
//
//   node scripts/stage-check.mjs http://127.0.0.1:8088/stage/ shot.png 15000
//   node scripts/stage-check.mjs http://127.0.0.1:8088/stage/ rig.png 20000 --rig=/skins/2b/avatar.p2lrt
import { chromium } from 'playwright'

const positional = process.argv.slice(2).filter(a => !a.startsWith('--'))
const rigArg = process.argv.find(a => a.startsWith('--rig='))?.slice('--rig='.length)
  ?? process.env.STAGE_RIG
  ?? null

const url = positional[0] ?? 'http://127.0.0.1:8088/stage/'
const shot = positional[1] ?? 'stage-check.png'
const waitMs = Number(positional[2] ?? 15000)

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } })

const logs = []
page.on('console', msg => logs.push(`[${msg.type()}] ${msg.text()}`))
page.on('pageerror', err => logs.push(`[pageerror] ${err.message}`))

await page.goto(url, { waitUntil: 'domcontentloaded' })

let rigInfo = null
if (rigArg) {
  // Drive the renderer selection the same way the server would: set the flag
  // and hand the store an `avatar_model`. Stage then loads the rig.
  await page.evaluate((rigUrl) => {
    const stage = window.__stage
    if (!stage?.settings || !stage?.avatar)
      throw new Error('window.__stage debug hook missing (avatar/settings)')
    stage.settings.avatarRenderer = 'p2lrt'
    stage.avatar.handleMessage({
      type: 'avatar_model',
      kind: 'p2lrt',
      name: 'smoke',
      url: rigUrl,
      clip_map: { idle: 'idle_loop' },
      expression_map: {},
    })
  }, rigArg)

  const deadline = Date.now() + waitMs
  while (Date.now() < deadline) {
    rigInfo = await page.evaluate(() => {
      const player = window.__stage?.p2l
      if (!player)
        return null
      return {
        clips: player.clips.length,
        expressions: player.expressions.length,
        parameters: player.parameters.length,
        width: player.width,
        height: player.height,
      }
    })
    if (rigInfo)
      break
    await page.waitForTimeout(250)
  }
}
else {
  await page.waitForTimeout(waitMs)
}

const canvasInfo = await page.evaluate(() => {
  const canvases = Array.from(document.querySelectorAll('canvas'))
  return canvases.map((canvas) => {
    const style = getComputedStyle(canvas)
    return {
      w: canvas.width,
      h: canvas.height,
      visible: style.display !== 'none' && canvas.clientWidth > 0,
    }
  })
})

await page.screenshot({ path: shot })
await browser.close()

console.log('canvases:', JSON.stringify(canvasInfo))
if (rigArg)
  console.log('rig:', rigInfo ? JSON.stringify(rigInfo) : 'MISSING (player never attached)')
console.log('--- console output ---')
for (const l of logs.slice(0, 60)) console.log(l)

if (rigArg && !rigInfo) {
  console.error('rig smoke failed: no p2l player attached')
  process.exitCode = 1
}
