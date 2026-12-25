# Little Farm vessel plugin (archived)

Archived on 2026-12-25 from the Synthetic_Heart main repository after PR #446 was closed unmerged. It is preserved here so the work is not lost, but it is not an installable extension and is not part of the build: this folder sits outside `extensions/`.

## What this is

The in-tree `plugins/rift_vessel/little_farm/` plugin from commits `e82e6886`, `37446712`, `d9d8a7df`, `2e933043` and `dff661c5`. It registered a Rift Vessel connector for the Little Farm game and supplied snapshot lines and verb menu entries through the vessel plugin API.

`core-vessel-beat.patch` is the matching change to `core/vessel_beat.py` from `dff661c5`, kept with the plugin because it only exists to support this connector.

## Why it is archived

It was written against the in-tree plugin API and the vehicle plugin registry, both of which belong in Synth Core, not in this extension repository. The plugin needs a rework before it can ship as an extension:

- replace direct Core imports with gateway calls through `synth_sdk`;
- move connector discovery and beat registration behind extension APIs;
- declare its settings, actions and interfaces in `synth-extension.toml`;
- bundle tests inside `extensions/little_farm/tests/` against a fake Little Farm bridge.

Until that rework happens, keep this folder out of `extensions/`.
