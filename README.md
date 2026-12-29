# vizreview

Zero-dependency Python 3.11+ ephemeral CLI that turns `superpowers`-style **brainstorm**, **baseline-vs-delta architecture**, and **execution plan** approval gates into interactive local browser reviews backed by committed `docs/reviews/` design history.

## Highlights

- **Zero runtime dependencies:** `src/vizreview/` uses Python 3.11+ standard library only (enforced by `scripts/check_stdlib_only.py`).
- **0 MB idle RAM, <25 MB active RSS, <80 ms cold start:** Ephemeral `127.0.0.1:0` worker exits automatically after submit or idle TTL.
- **Hybrid timeout lifecycle:** Blocks up to `--timeout` (default `180s`) and returns structured JSON on `stdout`; if exceeded, detaches cleanly with closed `stdout` (zero shell pipe hangs), stays live until submit, copies a one-line resume prompt to the clipboard, and sends a native OS notification.
- **Three stage-aware views in one zero-build HTML shell:**
  - `brainstorm`: Problem statement, constraints, single/multi-select option cards with tradeoffs, and open questions.
  - `architecture`: Progressive Mermaid diagrams (CDN with 2.5s timeout, `securityLevel: "strict"`, and clean offline text fallback), baseline-vs-delta component cards, file change pills, risks, and invariants.
  - `plan`: Execution waves (parallel/sequential), clickable task `depends_on` jump tags, verification gates, and global gates.
- **Multi-round revision diffing (`r1 → r2`):** Semantic block-ID diffs (`+ NEW`, `~ CHANGED` field diffs, `- REMOVED` drawer), `"Changed / Unresolved Only"` filter, closed-loop `"Prior Feedback → Agent Resolution"` cards, and cross-stage locked decisions banner.
- **Localhost security hardening:** Strictly binds `127.0.0.1:0`, validates `Host` and `Origin` headers, enforces per-run 128-bit `X-VizReview-Token` CSRF tokens, injects per-run CSP script nonces, and never uses `innerHTML` on agent-authored text.

## Installation

```bash
# Install the CLI from GitHub with uv (recommended)
uv tool install git+https://github.com/jasonwmcswain/super-viz-review

# Or from a local checkout
uv tool install .
# pipx install .

# Verify installation
vizreview --version
```

## Quick Start

```bash
# 1. Validate a payload against schema v1.0
vizreview validate docs/reviews/2026-12-29-vizreview-dogfood/r1.payload.json

# 2. Open an interactive review (blocks up to 180s, then cleanly detaches)
vizreview open docs/reviews/2026-12-29-vizreview-dogfood/r1.payload.json --timeout 180

# 3. Inspect a completed historical review in read-only mode
vizreview view docs/reviews/2026-12-29-vizreview-dogfood/r2.payload.json

# 4. Check status or list all sessions
vizreview status docs/reviews/2026-12-29-vizreview-dogfood/r2.payload.json
vizreview ls docs/reviews --format table
```

## CLI Subcommands & Exit Codes

| Command | Purpose |
| --- | --- |
| `vizreview open <payload.json> [flags]` | Validate, start detached server, open browser, wait up to `--timeout`, emit `submitted` or `pending` JSON |
| `vizreview validate <payload.json> [--prev <path>]` | Strict v1 schema + DAG cycle + prior-round resolution validation |
| `vizreview status <payload.json>` | Report `submitted`, `pending`, or `not_started` JSON status |
| `vizreview view <payload.json>` | Open a review and its feedback/diff in read-only mode |
| `vizreview ls [docs/reviews] [--format json\|table]` | List sessions, latest round, stage, and status |

Key flags on `vizreview open`: `--timeout <sec>` (default `180`), `--idle-ttl <sec>` (default `1800`), `--prev <path>`, `--no-open`, `--no-notify`, `--no-clipboard`, `--strict-exit`.

| Exit Code | Meaning |
| --- | --- |
| `0` | Success (`submitted`, `pending` default, valid schema, `ls`/`status`/`view` OK) |
| `1` | Validation error, malformed JSON, missing file, already-submitted round, or invalid CLI usage |
| `2` | `pending` timeout reached when `--strict-exit` is passed |
| `3` | Runtime/system error (worker failed to start, port bind failure, IO write failure) |

## Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `j` / `k` | Focus next / previous review block |
| `a` | Approve focused block |
| `r` | Open revise annotation & comment box on focused block |
| `d` | Toggle "Changed / Unresolved Only" diff filter |
| `Cmd+Enter` / `Ctrl+Enter` | Submit review |
| `?` | Toggle keyboard shortcuts dialog |

## Companion Skill Installation (Cursor & Claude Code)

`skills/visualized-review/SKILL.md` pairs with `superpowers` without forking it and is packaged for the open `npx skills` CLI (installs both `SKILL.md` and its bundled `references/payload.v1.schema.json`).

```bash
# Inspect available skills in this repository
npx skills add jasonwmcswain/super-viz-review --list

# Cursor (project-level)
npx skills add jasonwmcswain/super-viz-review -a cursor -y

# Cursor (global / user-level across all projects)
npx skills add jasonwmcswain/super-viz-review -a cursor -g -y

# Claude Code (project-level)
npx skills add jasonwmcswain/super-viz-review -a claude-code -y

# Claude Code (global / user-level across all projects)
npx skills add jasonwmcswain/super-viz-review -a claude-code -g -y

# Both Cursor and Claude Code at once (global)
npx skills add jasonwmcswain/super-viz-review --skill visualized-review -a cursor claude-code -g -y
```

### Manual Symlink (Local Checkout)

```bash
# Claude Code (personal skills)
mkdir -p ~/.claude/skills
ln -s "$(pwd)/skills/visualized-review" ~/.claude/skills/visualized-review

# Cursor (project skills)
mkdir -p .cursor/skills
ln -s "$(pwd)/skills/visualized-review" .cursor/skills/visualized-review
```

## Go v2 Parity Contract

The repository is structured for a 1:1 drop-in Go rewrite (`net/http` + `//go:embed ui/index.html`) without changing a single skill, schema, or frontend line:

- **Schemas:** `schemas/payload.v1.schema.json` and `schemas/feedback.v1.schema.json` (Draft 2020-12) define the exact JSON wire contracts.
- **Shared Frontend:** `src/vizreview/ui/index.html` is a single self-contained asset that can be embedded verbatim with `//go:embed`.
- **Portable Black-Box Contract Suite:** Run the exact same subprocess contract & performance tests against any binary:

```bash
VIZREVIEW_BIN=/path/to/vizreview make test-contract
```

## Development Gates

```bash
make check   # runs lint, typecheck, check-deps, test, and test-contract
```
