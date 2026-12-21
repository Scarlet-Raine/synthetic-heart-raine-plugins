# Vendored PSD2Live web player (MIT)

`p2l.js`, `p2l_runtime.wasm` and `index.html` in this folder are vendored
verbatim from the PSD2Live project's Gradle module `:targets:web`:

- Upstream: https://github.com/tsunehimatoi/psd2live
- Path: `targets/web/src/main/resources/io/github/psd2live/targets/web/`
- Taken from branch `master` on 2026-11-30.
- License: MIT (`runtime/` and `:targets:web` are MIT; only the editor and the
  Cubism/PSD export targets are GPL-3.0). See the upstream `LICENSE`.

| File | sha256 |
| --- | --- |
| `p2l.js` | `d4732ce620d7bf5cb37495f16a8129f8df2ca352ea40b27640dbdd49e771878d` |
| `p2l_runtime.wasm` | `d8bbff52f27aebd40baca94139f9eca5af0f9d2a07c1c70fc5c15633121862a7` |
| `index.html` | `d6e9b2647505a49f99bd6ef3a2ae06fe7b94a936028fc213e52a4cd18705e18f` |

`index.html` is the upstream demo page kept as a reference for the player's own
controls; Stage does not serve it as a route. `p2l.js` is loaded at runtime by
`src/composables/p2l/player.ts` with a dynamic `import()` of its URL, so the
player is **not** an npm dependency and is not bundled.

## Refreshing the runtime

When the runtime changes upstream, either copy the files again from
`targets/web/src/main/resources/io/github/psd2live/targets/web/`, or rebuild the
WASM from the runtime source in a checkout of the upstream repository:

```sh
rustup target add wasm32-unknown-unknown
./gradlew :targets:web:updateWasm
```

`p2l.js` calls `P2LPlayer.create(canvas, wasmUrl, rigUrl)` and expects the
runtime exports to match `runtime/include/p2l_runtime.h`. The upstream unit test
that checks every function the player calls is exported by this build is the
guard for a mismatched pair.
