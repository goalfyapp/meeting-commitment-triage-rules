# meeting-commitment-triage-rules

Deterministic validation rules and synthetic test cases for separating **Confirmed**, **To Confirm**, and **Blocked** action items in AI meeting notes.

> All transcripts and examples in this repository are **synthetic, illustrative fixtures** created for deterministic validation testing.

## Why this exists

Most teams stop trusting AI meeting recaps not because speech-to-text fails, but because a casual remark (*"I'll take a look next week"*) gets turned into a hard assigned task—or a blocked dependency gets logged as an overdue deliverable with no source quote.

This repo separates what belongs in **deterministic code** from what belongs in an **LLM** and a **human review step**:

| State | Rule | Example (synthetic) | Next step |
|---|---|---|---|
| `confirmed` | Explicit owner + concrete action + deadline + verbatim transcript quote + speaker personally accepted + no hedging/blocking phrasing | `Alex (04:12): "I'll send the updated pricing sheet to Ops before Thursday 5 PM."` | Ready for human check before exporting follow-up drafts |
| `to_confirm` | Any hedging phrasing (*"take a look"*, *"maybe"*, *"circle back"*), missing owner/deadline, third-party volunteering without acceptance, or unverified quote | `Sam (04:28): "Let me look into whether the webhook retries broke last night."` | **Never auto-assign**; surface for a quick human confirmation |
| `blocked` | Explicitly gated on another person, approval, or upstream deliverable (requires non-empty `blocker`) | `Jordan (04:41): "I can update the landing copy once Legal signs off on the privacy wording."` | Track dependency separately instead of nudging as a normal delay |

## Quick start (zero dependencies, Python 3.9+)

Validate an LLM-extracted JSON list against its source transcript in one command:

```bash
python3 validator/check_triage.py \
  --transcript examples/01_sprint_sync_synthetic.txt \
  --input examples/01_sprint_sync_extracted.json
```

Run the full unit test suite (covers all 3 synthetic cases and edge cases):

```bash
python3 -m unittest discover -s tests -v
```

Use `--strict` in CI or workflow pipelines to exit with code `2` whenever an item is downgraded or flagged for review:

```bash
python3 validator/check_triage.py \
  --transcript examples/02_client_call_hedging.txt \
  --input examples/02_client_call_hedging_extracted.json \
  --strict
```

## Repository layout

- `schema/commitment_item.schema.json` — JSON Schema (draft 2020-12) for tri-state commitment items.
- `validator/check_triage.py` — Zero-dependency Python validator that checks verbatim quotes, speaker-to-owner match, deadline presence, hedging phrasing, and blocking dependencies, downgrading invalid `confirmed` items to `to_confirm` with `downgrade_reasons`.
- `examples/` — Three synthetic transcripts and intentionally noisy LLM extraction fixtures:
  1. `01_sprint_sync_synthetic.txt` — Mixed confirmed, hedging, and blocked items.
  2. `02_client_call_hedging.txt` — Third-party volunteering + fabricated quote + vague commitment.
  3. `03_blocked_by_legal.txt` — Upstream legal/approval dependencies and missing-blocker downgrade check.
- `tests/test_check_triage.py` — Unit tests covering all fixtures and deterministic rules.

## Honest limits

1. **Diarization / speaker-label errors:** If a room microphone mixes overlapping voices and the transcript attributes a quote to the wrong speaker, no downstream text validator can fix it—the transcript owner must verify speaker labels first.
2. **External client commitments:** Even when an item passes every deterministic check as `confirmed`, any follow-up email or commitment going to an external customer should remain behind manual human review before sending (`requires_human_approval` is always forced to `true`).

## Related early-access preview

These rules come from our work at **GoalfyApp** on repeatable team workflows with source citations and explicit human checks. You can view the illustrative early-access preview for bot-free meeting commitment verification here (early-access waitlist only; self-serve transcript upload is not open on this preview page yet):

https://www.goalfyai.com/early-access/meeting-notes-to-action-items?utm_source=github&utm_medium=readme&utm_campaign=day1_preheat&utm_content=meeting_notes_01
