# MEMORY

## User preferences / conventions
- The user frequently requests **layout-only** generations (no 3D assets) and often **without any attached image** — e.g. "generate a room layout with U shape", "L shape", "square room with sofa/TV/table/chairs/windows/doors/bicycle".
  - In those cases: call `call_layout_agent` only, pass a short task (<=8 words), and **omit** `image_path` (text mode). Do not browse `input/` for an image.
  - Layouts go to `BaseAgent/output/layoutagent/*.json`; report the output path plus a brief node/edge summary.

## Verified tool quirks
- A text-only dining-room `reconstruct_scene` (dining table, 4 dining chairs, sideboard, pendant lamp, rug, potted plant, wall clock, serving cart, floor lamp, framed picture) completed in ONE call with all objects `ok: true` — the pipeline seems able to absorb the slow items above, so try the single call first before planning manual retries.
- **serving cart** as the ArtiAgent task consistently hits the 1200s timeout (both in `reconstruct_scene` and a retry). Using the shorter task `"cart"` (same box constraint) succeeds. If a `serving cart` asset times out, retry with `"cart"`.
- **office chair** as the ArtiAgent task can hit the 1200s timeout in `reconstruct_scene`. Retrying with the shorter task `"chair"` (same box constraint) succeeds.
- **table lamp** and **potted plant** as ArtiAgent tasks can hit the 1200s timeout in `reconstruct_scene`. Retrying with the shorter task `"lamp"` / `"plant"` (same box constraint) succeeds.
- **pendant lamp** as an ArtiAgent task can fail in `reconstruct_scene` (validation error while building the shade/suspension model). Retrying with the shorter task `"lamp"` (same box constraint) succeeds.
- **microwave** / **microwave oven** as ArtiAgent tasks hit the 1200s timeout twice (in `reconstruct_scene` and in a manual retry with the same box). No successful workaround yet — report the microwave as a known failure after one retry.
- **keyboard** / **computer keyboard** as ArtiAgent tasks consistently fail with `returncode: -9` (process killed — the ~100+ individual keycap parts during model build). Retries with both `"keyboard"` and `"computer keyboard"` fail the same way. No successful workaround found; report as a known failure rather than repeating more attempts.
