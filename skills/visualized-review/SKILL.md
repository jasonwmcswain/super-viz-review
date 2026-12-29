---
name: visualized-review
description: Companion skill for superpowers that presents brainstorms, baseline-vs-delta architecture specs, and wave execution plans as interactive browser reviews via the vizreview CLI instead of walls of Markdown text.
---

# Visualized Review (Companion to `superpowers`)

Use this skill alongside `superpowers` (without forking it) at every human approval gate in `brainstorming`, architecture design, or `writing-plans`, or whenever your human partner asks for a visual review.

## When to Activate

- Before asking your human partner to review and approve a multi-option brainstorm matrix.
- Before asking for approval on a baseline-vs-delta architecture specification.
- Before asking for approval on a multi-wave implementation plan (`writing-plans`).
- Whenever the user explicitly asks to review a spec, plan, or options visually.

## Step 1: Capability Check (Graceful Fallback)

Verify `vizreview` is installed on `$PATH`:

```bash
vizreview --version
```

- If `vizreview` is not installed or exits non-zero, **silently fall back** to the standard `superpowers` text review flow. Do not block the user or ask them to install tools unless they explicitly asked to use `vizreview`.

## Step 2: Determine Session Directory & Round

All review artifacts live in repo-local `docs/reviews/` so design history is committed cleanly alongside the code:

```text
docs/reviews/
└── YYYY-MM-DD-<kebab-slug>/
    ├── meta.json               # Optional: {slug, branch, base_sha, created_at}
    ├── r1.payload.json         # Round 1 proposal
    ├── r1.feedback.json        # Round 1 human feedback (immutable once written)
    ├── r2.payload.json         # Round 2 revision (with resolutions[] for r1)
    └── r2.feedback.json        # Round 2 human feedback
```

- For a new topic, create `docs/reviews/YYYY-MM-DD-<short-kebab-slug>/` and start at `r1.payload.json`. Write `meta.json` with `slug`, current git `branch`, `base_sha`, and UTC `created_at` (`YYYY-MM-DDTHH:MM:SSZ`).
- For follow-up rounds or stage transitions in the same session, **never overwrite** a round whose `r<N>.feedback.json` already exists. Increment to `r<N+1>.payload.json`.

## Step 3: Author Compact Structured JSON (`schema_version: "1.0"`)

Do **not** generate raw HTML/CSS/JS. Emit compact structured JSON matching [references/payload.v1.schema.json](references/payload.v1.schema.json):

- Top-level fields: `schema_version` (`"1.0"`), `review_id`, `round` (integer >= 1), `stage` (`"brainstorm" | "architecture" | "plan"`), `title`, `summary`, optional `git_context` (`branch`, `base_sha`), optional `resolutions[]`, and `body`.
- **Stable Block IDs:** Every interactive block (`decision_groups[].id`, `options[].id`, `open_questions[].id`, `diagrams[].id`, `components[].id`, `invariants[].id`, `waves[].id`, `tasks[].id`, `global_gates[].id`) must match `^[a-z0-9][a-z0-9_-]{1,63}$` and be unique across the payload.
- **Stage Mapping:**
  - `brainstorm`: `problem_statement`, `constraints[]`, `decision_groups[]` (`selection_mode`: `"single" | "multi"`, `options[]` with `pros`, `cons`, optional `recommended`, `effort`, `tradeoffs`), optional `open_questions[]`.
  - `architecture`: optional `diagrams[]` (`format: "mermaid"`, `source`, and non-empty `fallback_summary` for offline mode), `components[]` (`change_type`: `"unchanged" | "modified" | "added" | "removed"`, `baseline`, `delta`, `files[]`, optional `risks[]`), optional `invariants[]`.
  - `plan`: `waves[]` (`parallel`, `tasks[]` with acyclic `depends_on[]`, `files[]`, `verification_gate`, `estimate`: `"XS" | "S" | "M" | "L" | "XL"`, `details`), optional `global_gates[]`.
- **Round 2+ Continuity Rules:**
  - Preserve the exact `id` of unchanged and modified blocks from `r<N-1>.payload.json` so the UI highlights `+ NEW`, `~ CHANGED`, and `- REMOVED` blocks cleanly.
  - Populate `resolutions[]` with an entry (`prior_block_id`, `action`: `"accepted" | "adapted" | "pushed_back"`, `note`) for every actionable annotation (`revise`, `reject`, `question`) in `r<N-1>.feedback.json`.

## Step 4: Mandatory Pre-Flight Validation

Always validate before opening the browser:

```bash
vizreview validate docs/reviews/<slug>/r<N>.payload.json
```

If validation exits `1`, fix every listed error and re-run `vizreview validate` until it exits `0`.

## Step 5: Launch & Wait (Hybrid Timeout Protocol)

Run:

```bash
vizreview open docs/reviews/<slug>/r<N>.payload.json --timeout 180
```

Read the single JSON envelope printed on `stdout` and act strictly by `status`:

### Case A: `status == "submitted"`

Inspect `feedback.decision`, `feedback.selections`, `feedback.question_answers`, `feedback.annotations`, and `feedback.global_comment`:

- **`approve`**: Lock all selections, answers, and notes as binding decisions and proceed directly to the next `superpowers` phase (`brainstorming` → `architecture` → `writing-plans` → `executing-plans`).
- **`revise`**: Address every `revise`, `reject`, and `question` annotation, increment to `r<N+1>.payload.json` (preserving block IDs and populating `resolutions[]`), validate, and re-run `vizreview open`.
- **`reject`**: Pause the visual loop and discuss overall direction with your human partner in chat.

### Case B: `status == "pending"`

The foreground window timed out cleanly while the background server stays live in the browser:

1. Report the `url` once in a single concise line and ask the user to submit in the browser and paste back the clipboard resume prompt (`vizreview feedback ready: <feedback_path>`).
2. **Stop the turn cleanly — do NOT poll `vizreview status` in a loop.**
3. On the next user message (e.g. `vizreview feedback ready: docs/reviews/<slug>/r<N>.feedback.json`), read `<feedback_path>` directly and apply the Case A rules above.
