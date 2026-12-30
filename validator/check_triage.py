#!/usr/bin/env python3
"""Deterministic tri-state commitment validator for AI meeting notes.

Zero third-party dependencies (Python 3.9+ standard library only).
Validates LLM-extracted commitment items against a source transcript and
downgrades unverifiable, hedged, third-party-volunteered, incomplete, or
improperly flagged items to `to_confirm` (or corrects unflagged blockers).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

VALID_STATES = {"confirmed", "to_confirm", "blocked"}

PLACEHOLDER_VALUES = {
    "",
    "tbd",
    "tba",
    "none",
    "null",
    "n/a",
    "na",
    "unknown",
    "unassigned",
    "someone",
    "somebody",
    "team",
    "all",
}

VAGUE_DEADLINES = {
    "soon",
    "later",
    "eventually",
    "asap",
    "sometime",
    "whenever",
    "next time",
    "tbd",
    "tba",
}

HEDGING_PHRASES: Tuple[str, ...] = (
    "take a look",
    "look into",
    "maybe",
    "circle back",
    "probably",
    "try to",
    "think about",
    "check with",
    "might",
    "hopefully",
    "see if",
    "when i get a chance",
    "at some point",
    "not sure",
)

HEDGING_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    (phrase, re.compile(rf"\b{re.escape(phrase)}\b", re.IGNORECASE))
    for phrase in HEDGING_PHRASES
]

BLOCKING_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    (
        "once_approval_or_dependency",
        re.compile(
            r"\bonce\b[^.?!]{1,80}\b(?:signs?\s+off|approves?|approved|"
            r"finishes?|finished|completes?|completed|is\s+ready|unblocks?|"
            r"clears?|gives?\s+(?:the\s+)?green\s+light)\b",
            re.IGNORECASE,
        ),
    ),
    ("blocked_on_or_by", re.compile(r"\bblocked\s+(?:on|by)\b", re.IGNORECASE)),
    ("waiting_on_or_for", re.compile(r"\bwaiting\s+(?:on|for)\b", re.IGNORECASE)),
    ("depends_on", re.compile(r"\bdepend(?:s|ing|ent)\s+on\b", re.IGNORECASE)),
    ("gated_on_or_by", re.compile(r"\bgated\s+(?:on|by)\b", re.IGNORECASE)),
    (
        "pending_approval_or_review",
        re.compile(
            r"\bpending\s+(?:legal|security|finance|approval|sign[\s-]?off|review)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "until_approval_or_dependency",
        re.compile(
            r"\buntil\b[^.?!]{1,80}\b(?:signs?\s+off|approves?|approved|"
            r"finishes?|finished|is\s+ready|unblocks?)\b",
            re.IGNORECASE,
        ),
    ),
]

# Matches common transcript line formats:
#   Alex (04:12): "I'll send the updated pricing sheet..."
#   [04:12] Alex: I'll send the updated pricing sheet...
#   Alex: I'll send the updated pricing sheet...
TRANSCRIPT_LINE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^\s*(?P<speaker>[A-Za-z][A-Za-z0-9 ._-]{0,40}?)\s*"
        r"\((?P<timestamp>\d{1,2}:\d{2}(?::\d{2})?)\)\s*:\s*(?P<text>.+?)\s*$"
    ),
    re.compile(
        r"^\s*\[(?P<timestamp>\d{1,2}:\d{2}(?::\d{2})?)\]\s*"
        r"(?P<speaker>[A-Za-z][A-Za-z0-9 ._-]{0,40}?)\s*:\s*(?P<text>.+?)\s*$"
    ),
    re.compile(
        r"^\s*(?P<speaker>[A-Za-z][A-Za-z0-9 ._-]{0,40}?)\s*:\s*(?P<text>.+?)\s*$"
    ),
)

SMART_QUOTE_TRANSLATION = str.maketrans(
    {
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2018": "'",
        "\u2019": "'",
        "\u2032": "'",
        "\u2033": '"',
    }
)


@dataclass(frozen=True)
class TranscriptUtterance:
    speaker: str
    timestamp: Optional[str]
    raw_text: str
    normalized_text: str


def normalize_text(text: Optional[str]) -> str:
    """Normalize curly quotes, surrounding quotes, and repeated whitespace."""
    if not text or not isinstance(text, str):
        return ""
    cleaned = text.translate(SMART_QUOTE_TRANSLATION).strip()
    while len(cleaned) >= 2 and (
        (cleaned[0] == '"' and cleaned[-1] == '"')
        or (cleaned[0] == "'" and cleaned[-1] == "'")
    ):
        cleaned = cleaned[1:-1].strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def is_blank_or_placeholder(value: Any, *, allow_vague_deadline: bool = True) -> bool:
    if value is None or not isinstance(value, str):
        return True
    norm = re.sub(r"\s+", " ", value.strip()).lower()
    if norm in PLACEHOLDER_VALUES:
        return True
    if not allow_vague_deadline and norm in VAGUE_DEADLINES:
        return True
    return False


def parse_transcript(transcript_text: str) -> List[TranscriptUtterance]:
    """Parse speaker-attributed lines from a transcript."""
    utterances: List[TranscriptUtterance] = []
    for raw_line in transcript_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for pattern in TRANSCRIPT_LINE_PATTERNS:
            match = pattern.match(line)
            if match:
                speaker = re.sub(r"\s+", " ", match.group("speaker").strip())
                timestamp = match.groupdict().get("timestamp")
                text = match.group("text")
                utterances.append(
                    TranscriptUtterance(
                        speaker=speaker,
                        timestamp=timestamp,
                        raw_text=text,
                        normalized_text=normalize_text(text),
                    )
                )
                break
    return utterances


def match_quote_in_transcript(
    quote: Optional[str],
    claimed_speaker: Optional[str],
    utterances: Sequence[TranscriptUtterance],
    normalized_full_transcript: str,
) -> Tuple[bool, Optional[str], bool]:
    """Check whether `quote` appears verbatim in the transcript.

    Returns:
        (quote_found, matched_speaker, speaker_mismatch)
    """
    norm_quote = normalize_text(quote)
    if not norm_quote:
        return False, None, False

    claimed_norm = claimed_speaker.strip().lower() if isinstance(claimed_speaker, str) and claimed_speaker.strip() else None

    matching_utterances = [
        u for u in utterances if norm_quote in u.normalized_text
    ]
    if matching_utterances:
        if claimed_norm:
            for u in matching_utterances:
                if u.speaker.strip().lower() == claimed_norm:
                    return True, u.speaker, False
            return True, matching_utterances[0].speaker, True
        return True, matching_utterances[0].speaker, False

    if not utterances and norm_quote in normalized_full_transcript:
        return True, claimed_speaker, False

    return False, None, False


def detect_hedging_phrases(*texts: Optional[str]) -> List[str]:
    hits: List[str] = []
    combined = " ".join(normalize_text(t) for t in texts if t)
    if not combined:
        return hits
    for phrase, pattern in HEDGING_PATTERNS:
        if pattern.search(combined) and phrase not in hits:
            hits.append(phrase)
    return hits


def detect_blocking_condition(*texts: Optional[str]) -> List[str]:
    hits: List[str] = []
    combined = " ".join(normalize_text(t) for t in texts if t)
    if not combined:
        return hits
    for label, pattern in BLOCKING_PATTERNS:
        if pattern.search(combined) and label not in hits:
            hits.append(label)
    return hits


def is_third_party_volunteering(
    quote: Optional[str],
    owner: Optional[str],
    effective_speaker: Optional[str],
) -> bool:
    """Detect when a speaker volunteers or assigns work to someone else."""
    if not owner or not effective_speaker:
        return False
    if owner.strip().lower() == effective_speaker.strip().lower():
        return False

    norm_quote = normalize_text(quote)
    if not norm_quote:
        return True

    escaped_owner = re.escape(owner.strip())
    patterns = [
        rf"\b(?:ask|have|tell|get|assign|delegate|nominate|volunteer)\b[^.?!]{{0,40}}\b{escaped_owner}\b",
        rf"\b{escaped_owner}\s+(?:will|can|should|could|is\s+going\s+to|needs?\s+to)\b",
        rf"\bpass\s+(?:this|it)\s+to\s+{escaped_owner}\b",
    ]
    for pat in patterns:
        if re.search(pat, norm_quote, re.IGNORECASE):
            return True
    return True


def _add_reason(reasons: List[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def validate_item(
    raw_item: Dict[str, Any],
    utterances: Sequence[TranscriptUtterance],
    normalized_full_transcript: str,
    index: int,
) -> Dict[str, Any]:
    """Validate a single commitment item deterministically."""
    item_id = str(raw_item.get("id") or f"item-{index + 1:02d}")
    original_state_raw = raw_item.get("state")
    original_state = (
        original_state_raw.strip().lower()
        if isinstance(original_state_raw, str)
        else ""
    )

    owner = raw_item.get("owner")
    action = raw_item.get("action")
    deadline = raw_item.get("deadline")
    quote = raw_item.get("quote")
    speaker = raw_item.get("speaker")
    timestamp = raw_item.get("timestamp")
    speaker_accepted = raw_item.get("speaker_accepted")
    blocker = raw_item.get("blocker")

    reasons: List[str] = []
    matched_hedges: List[str] = []
    matched_blockers: List[str] = []

    if original_state not in VALID_STATES:
        _add_reason(reasons, "invalid_state")
        current_state = "to_confirm"
    else:
        current_state = original_state

    # Rule 1: Verbatim quote verification
    quote_found, matched_speaker, speaker_quote_mismatch = match_quote_in_transcript(
        quote=quote,
        claimed_speaker=speaker,
        utterances=utterances,
        normalized_full_transcript=normalized_full_transcript,
    )
    if not quote_found:
        _add_reason(reasons, "unverified_quote")
    elif speaker_quote_mismatch:
        _add_reason(reasons, "speaker_quote_mismatch")

    effective_speaker = matched_speaker or (
        speaker.strip() if isinstance(speaker, str) and speaker.strip() else None
    )

    # Rule 2: Speaker == Owner & Third-party volunteering check
    owner_present = not is_blank_or_placeholder(owner)
    if not owner_present:
        _add_reason(reasons, "missing_owner")
    else:
        if effective_speaker is None:
            _add_reason(reasons, "speaker_owner_mismatch")
        elif owner.strip().lower() != effective_speaker.strip().lower():
            _add_reason(reasons, "speaker_owner_mismatch")
            if is_third_party_volunteering(quote, owner, effective_speaker):
                _add_reason(reasons, "third_party_volunteering")

    if current_state == "confirmed" and speaker_accepted is not True:
        _add_reason(reasons, "speaker_not_accepted")
    elif speaker_accepted is False and current_state != "to_confirm":
        _add_reason(reasons, "speaker_not_accepted")

    # Rule 3: Hedging phrase interception
    matched_hedges = detect_hedging_phrases(quote, action)
    if matched_hedges and current_state != "to_confirm":
        _add_reason(reasons, "hedging_language")

    # Rule 4: Missing required action / deadline
    if is_blank_or_placeholder(action):
        _add_reason(reasons, "missing_action")

    if current_state == "confirmed" and is_blank_or_placeholder(
        deadline, allow_vague_deadline=False
    ):
        _add_reason(reasons, "missing_deadline")

    # Rule 5: Blocking dependency validation
    blocker_present = not is_blank_or_placeholder(blocker)
    matched_blockers = detect_blocking_condition(quote, action)

    if current_state == "blocked":
        if not blocker_present:
            _add_reason(reasons, "missing_blocker")
    elif current_state == "confirmed" and matched_blockers:
        _add_reason(reasons, "blocking_condition_detected")
        if not blocker_present:
            _add_reason(reasons, "missing_blocker")

    # Determine final state
    to_confirm_triggers = {
        "invalid_state",
        "unverified_quote",
        "speaker_quote_mismatch",
        "speaker_owner_mismatch",
        "third_party_volunteering",
        "speaker_not_accepted",
        "hedging_language",
        "missing_owner",
        "missing_action",
        "missing_deadline",
        "missing_blocker",
    }

    if any(r in to_confirm_triggers for r in reasons):
        final_state = "to_confirm"
    elif "blocking_condition_detected" in reasons and blocker_present:
        final_state = "blocked"
    else:
        final_state = current_state

    # Rule 6: Always enforce manual human approval gate
    result: Dict[str, Any] = {
        "id": item_id,
        "state": final_state,
        "original_state": original_state if original_state in VALID_STATES else None,
        "owner": owner,
        "action": action,
        "deadline": deadline,
        "quote": quote,
        "speaker": effective_speaker if effective_speaker is not None else speaker,
        "timestamp": timestamp,
        "speaker_accepted": speaker_accepted,
        "blocker": blocker,
        "requires_human_approval": True,
        "downgrade_reasons": reasons,
    }
    if matched_hedges:
        result["matched_hedging_phrases"] = matched_hedges
    if matched_blockers:
        result["matched_blocking_signals"] = matched_blockers
    return result


def validate_triage(
    transcript_text: str,
    extracted_payload: Any,
) -> Dict[str, Any]:
    """Validate an extracted payload (list of items or {'items': [...]}) against a transcript."""
    if isinstance(extracted_payload, list):
        raw_items = extracted_payload
    elif isinstance(extracted_payload, dict) and isinstance(
        extracted_payload.get("items"), list
    ):
        raw_items = extracted_payload["items"]
    else:
        raise ValueError(
            "Input JSON must be a list of commitment items or an object with an 'items' list."
        )

    utterances = parse_transcript(transcript_text)
    normalized_full_transcript = normalize_text(transcript_text)

    validated_items: List[Dict[str, Any]] = []
    for idx, raw_item in enumerate(raw_items):
        if not isinstance(raw_item, dict):
            raise ValueError(f"Item at index {idx} must be a JSON object.")
        validated_items.append(
            validate_item(raw_item, utterances, normalized_full_transcript, idx)
        )

    counts = {"confirmed": 0, "to_confirm": 0, "blocked": 0}
    downgraded_count = 0
    for item in validated_items:
        counts[item["state"]] += 1
        if item["downgrade_reasons"]:
            downgraded_count += 1

    needs_review = downgraded_count > 0 or counts["to_confirm"] > 0

    return {
        "summary": {
            "total": len(validated_items),
            "confirmed": counts["confirmed"],
            "to_confirm": counts["to_confirm"],
            "blocked": counts["blocked"],
            "downgraded": downgraded_count,
            "needs_review": needs_review,
            "requires_human_approval": True,
        },
        "items": validated_items,
    }


def format_human_report(report: Dict[str, Any], strict: bool = False) -> str:
    summary = report["summary"]
    lines: List[str] = [
        "=== Meeting Commitment Triage Report ===",
        (
            f"Total: {summary['total']} | "
            f"confirmed: {summary['confirmed']} | "
            f"to_confirm: {summary['to_confirm']} | "
            f"blocked: {summary['blocked']} | "
            f"downgraded: {summary['downgraded']}"
        ),
        "Human approval gate: ALWAYS REQUIRED (requires_human_approval=true)",
        "",
    ]

    for item in report["items"]:
        orig = item.get("original_state") or "invalid"
        state = item["state"]
        transition = f"{orig} -> {state}" if orig != state else state
        lines.append(
            f"[{item['id']}] state={transition} | owner={item.get('owner') or '-'} "
            f"| deadline={item.get('deadline') or '-'}"
        )
        lines.append(f"  action : {item.get('action') or '-'}")
        lines.append(
            f"  quote  : {item.get('speaker') or 'Unknown'}: \"{item.get('quote') or ''}\""
        )
        if item.get("blocker"):
            lines.append(f"  blocker: {item['blocker']}")
        if item["downgrade_reasons"]:
            reasons_str = ", ".join(item["downgrade_reasons"])
            lines.append(f"  reasons: {reasons_str}")
            if item.get("matched_hedging_phrases"):
                lines.append(
                    f"  hedges : {', '.join(item['matched_hedging_phrases'])}"
                )
        lines.append(
            f"  review : requires_human_approval={str(item['requires_human_approval']).lower()}"
        )
        lines.append("")

    if strict and summary["needs_review"]:
        lines.append(
            "STRICT MODE: Exiting with code 2 because one or more items were downgraded or require human confirmation."
        )
    elif strict:
        lines.append("STRICT MODE: Passed with 0 downgraded or to_confirm items.")

    return "\n".join(lines).rstrip() + "\n"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Deterministic validator for separating confirmed, to_confirm, "
            "and blocked action items in AI meeting notes."
        )
    )
    parser.add_argument(
        "--transcript",
        required=True,
        help="Path to the source meeting transcript text file.",
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Path to the LLM-extracted commitment items JSON file.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 2 whenever any item is downgraded or flagged as to_confirm.",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit deterministic machine-readable JSON output.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    transcript_path = Path(args.transcript)
    input_path = Path(args.input)

    try:
        transcript_text = transcript_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Error reading transcript '{transcript_path}': {exc}", file=sys.stderr)
        return 1

    try:
        extracted_payload = json.loads(input_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error reading input JSON '{input_path}': {exc}", file=sys.stderr)
        return 1

    try:
        report = validate_triage(transcript_text, extracted_payload)
    except ValueError as exc:
        print(f"Validation input error: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_human_report(report, strict=args.strict), end="")

    if args.strict and report["summary"]["needs_review"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
