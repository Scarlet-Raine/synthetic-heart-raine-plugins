# Chutes (TEE)

This is the extension version of Scarlet-Raine's [Synthetic Heart #441](https://github.com/XargonWan/Synthetic_Heart/pull/441). The transport helper was extracted from `bc3f218d` and adapted for the SDK. See LICENSE and LICENSE_ADDENDUM.md. The extension requires a Core with `endpoints.protocol` and `endpoints.manage`.

1. Disable the old OpenAI-based Chutes endpoint. If its internal name is `chutes`, rename it before starting this extension. No existing endpoint, API key or configuration is overwritten or migrated.
2. Install the package and grant `config`, `endpoints.manage` (creates the `chutes` endpoint) and `endpoints.protocol` (handles requests for this protocol, including messages, images and any endpoint credentials). Configure a **direct** account key in the extension's secret `CHUTES_API_KEY` setting, not in the endpoint. Only `llm.chutes.ai` and `api.chutes.ai` are used; custom proxies are not supported.
3. Set `CHUTES_MODEL` to one exact catalog ID. Choose `CHUTES_REASONING` (`default` omits overrides, `none` requests thinking off, `low`, `medium` mapped to `high`, `high`, `max`). Models can ignore unsupported settings.
4. Start the extension. Probe **Chutes (TEE)** in Engines: the catalog should contain only the pin, and ping runs a short, billable inference. Select it for Cortex and, for image-capable pins, Iris. After changing the pin re-probe and align any stored model selections. If a stale model is still selected, requests fail rather than silently switching models.

`CHUTES_E2EE` defaults to **on**. Every operation checks the current catalog. Encrypted requests require `confidential_compute: true` and use the bundled official `chutes-e2ee` transport. There is no plaintext retry. The catalog flag is not an independent hardware attestation: the transport does not verify a TEE quote by default. Switching this setting off deliberately permits ordinary HTTPS inference. Aggregate aliases and missing pins are rejected even in that mode.

The SDK returns one completed response rather than progressive tokens. Large inline chat payloads are subject to the Core RPC limit; use the Iris file path for images. When disabling or removing the extension, switch engines first; the `chutes` protocol does not fall back to OpenAI.

### Shared Grillo trial (0.1.4)

When Core emits the common Grillo system header, internal and observer calls share one worker preference and comparable-prefix score. Existing prompts keep the 0.1.3 split. This changes neither permissions nor the encrypted payload and makes no refresh requests.

### Encrypted route affinity trial (0.1.3)

One client per credential and model. Chat, Recon, internal beats, outbound beats and temporal extraction prefer separate offered instances when possible. Classification uses only the first system message. After two explicit misses following a matching prefix on that route and instance, prefer an alternative if available. The process keeps keyed fingerprints of the first 4,000 system characters, not prompt bodies. Unreported counts do not count as misses. No extra inference or keepalives. Crowded or single-instance offers may share workers. Reinstall 0.1.2 to restore single-worker preference.
