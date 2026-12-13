"""Resolve the browser adapter's exact disclosure from current local records."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from scripts.screening import (
    LOCAL_ONLY, candidate_answers, canonical_value, format_answer, match_field, needs_confirmation,
    normalize, original_fields, read_object,
)

ROOT = Path(__file__).resolve().parent.parent


def load_profile(name):
    local = ROOT / "browser" / f"{name}.local.json"
    path = local if local.is_file() else ROOT / "browser" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


PERSONIO = load_profile("personio")
PORTALS = load_profile("portals")
PROFILES = {"personio": {**PERSONIO, "label": "Personio", "enabled": True,
                        "document_slots": {"cv": "cv", "cover_letter": "other", "supporting": "other"}},
            **PORTALS}
for key, profile in PORTALS.items():
    profile["document_slots"] = profile.get("slot_map", {name: name for name in profile["uploads"]})


def adapter_for(destination, fixture=None):
    if fixture and destination == fixture:
        return "personio", PROFILES["personio"]
    return next(((name, profile) for name, profile in PROFILES.items()
                 if destination == profile["destination"] and profile["enabled"]), (None, None))


def field_value(key, label, field, draft, values):
    stored = original_fields(draft)
    if label in draft.get("omitted_fields", []):
        return None
    for candidate in (label, *[name for name in stored if name != label]):
        if candidate not in stored or LOCAL_ONLY.search(normalize(candidate)):
            continue
        start_override = field.get("allow_start_override") and re.fullmatch(r"start am \d{2} \d{2} \d{4}", normalize(candidate))
        if candidate != label and not start_override and match_field(candidate, {})[0] != key:
            continue
        if candidate in draft.get("omitted_fields", []):
            return None
        saved = stored[candidate]
        if needs_confirmation(saved):
            return None
        if isinstance(saved, str) and saved.strip() and draft.get("field_sources", {}).get(candidate) != "candidate_default":
            # A local override is reusable only for the equivalent verified portal field.
            value = saved.strip()
            break
    else:
        value = values.get(key)
    if value is None:
        return None
    kind = field.get("format")
    try:
        value = canonical_value(key, value)
        if kind == "cefr":
            level = "Muttersprache" if normalize(value) in {"muttersprache", "native", "native speaker"} else value.upper()
            return field["choices"].get(level)
        if kind in {"linkedin", "github"}:
            target = urlsplit(value)
            host = "linkedin.com" if kind == "linkedin" else "github.com"
            if (target.scheme != "https" or target.hostname not in {host, "www." + host}
                    or target.username is not None or target.password is not None):
                return None
        if field.get("prefix") and not re.fullmatch(r"\+\d{7,15}", re.sub(r"[\s().-]", "", value)):
            return None
        return format_answer(key, value, "de", kind)
    except ValueError:
        return None


def make_plan(destination, draft, settings, config, *, fixture=None):
    adapter, profile = adapter_for(destination, fixture)
    if not profile:
        raise ValueError("This application destination has no enabled autofill adapter.")
    values = candidate_answers(settings, config)
    answers, remaining = {}, list(profile.get("manual", []))
    for label, field in profile["fields"].items():
        key = field.get("key") or match_field(label, {})[0]
        value = field_value(key, label, field, draft, values) if key else None
        if isinstance(value, str) and value.strip():
            answers[label] = value
        elif field["required"]:
            remaining.append(label)
    return {"adapter": adapter, "answers": answers, "remaining": list(dict.fromkeys(remaining)),
            "slots": profile["document_slots"],
            "slot_limits": {name: upload["capacity"] for name, upload in profile["uploads"].items()
                            if "capacity" in upload}}


def current_plan(destination, draft, apps_dir, screening_source, *, fixture=None):
    return make_plan(destination, draft, read_object(screening_source),
                     read_object(apps_dir.parent / "candidate_config.json"), fixture=fixture)


def document_category(index, document):
    if "category" in document:
        return document["category"]
    if document.get("type"):
        return "supporting"
    return "cv" if index == 0 else "cover_letter"


def document_assignment(documents, plan):
    """Reserve matching slots in both the review and the browser payload."""
    assigned, used = {}, {}
    categories = [document_category(index, document) for index, document in enumerate(documents)]
    # When one extra-file slot serves two roles, prioritize explicitly requested evidence.
    for role in ("cv", "supporting", "cover_letter"):
        slot = plan["slots"].get(role)
        if not slot:
            continue
        for index, category in enumerate(categories):
            if category != role:
                continue
            limit = plan["slot_limits"].get(slot)
            if limit is None or used.get(slot, 0) < limit:
                assigned[index] = slot
                used[slot] = used.get(slot, 0) + 1
    return assigned
