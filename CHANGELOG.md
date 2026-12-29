# Changelog

All notable changes to `vizreview` are documented in this file.

## [1.0.0] - 2026-12-29

### Added
- Zero-dependency Python 3.11+ stdlib package (`vizreview`) enforced by `scripts/check_stdlib_only.py`.
- Authoritative Draft 2020-12 JSON Schemas (`schemas/payload.v1.schema.json`, `schemas/feedback.v1.schema.json`) and strict zero-dep validator (`vizreview.schema`) with unknown-key rejection, strict JSON (`NaN`/`Infinity` rejection), global block-ID uniqueness, Kahn's algorithm task DAG cycle detection, and prior-round `resolutions[]` verification.
- Atomic JSON storage (`fsync` + `os.replace`), `docs/reviews/` session/round discovery, and `$TMPDIR/vizreview/` hashed runtime state with dead-PID reaping (`vizreview.storage`).
- Best-effort cross-platform browser launch, clipboard copy (`pbcopy`/`wl-copy`/`xclip`/`xsel`), and desktop notifications (`osascript`/`notify-send`) with 2s timeouts (`vizreview.platform_hooks`).
- Hardened localhost `ThreadingHTTPServer` worker (`vizreview.server`) bound to `127.0.0.1:0` with `Host`/`Origin` validation, 128-bit `X-VizReview-Token` CSRF guard, per-run CSP script nonces, single-submit lock (`409 Conflict` on repeat), read-only `view` mode, and idle TTL watchdog.
- Hybrid foreground/detached CLI (`vizreview open|validate|status|view|ls`) with zero pipe-inheritance hangs, idempotent live-worker reuse, standardized JSON envelopes, and canonical exit codes (`0`/`1`/`2`/`3`).
- Single-file zero-build interactive HTML/CSS/JS review shell (`src/vizreview/ui/index.html`) supporting `brainstorm`, `architecture`, and `plan` views, progressive Mermaid CDN loading with offline fallback, semantic `r1 → r2` diffing, closed-loop resolution callouts, `localStorage` draft autosave, light/dark themes, keyboard navigation, and the `ReviewBridge` transport shim.
- Language-agnostic black-box CLI contract and performance budget test suite (`tests/contract/`, verifying <80 ms cold start and <25 MB active RSS).
- Standalone companion skill (`skills/visualized-review/SKILL.md`) pairing with `superpowers` without forking it.
- Committed 3-round dogfooding walkthrough in `docs/reviews/2026-12-29-vizreview-dogfood/`.
