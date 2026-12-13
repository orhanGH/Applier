"""Local settings editor and propagation for the canonical Applier queue."""

import argparse
import copy
import hashlib
import json
import re
import secrets

import claim_job as queue
from scripts.screening import (
    ALIASES, CONTACT_KEYS, DEFINITIONS, GROUPS, LOCAL_ONLY, UNVERIFIED, candidate_answers,
    canonical_value, field_details, normalize, original_fields, read_object, read_review, update_fields,
)


EDITABLE_SCREENING = {"NEW", "NEW_EMAIL_DIRECT", "TAILORED", *queue.APPROVAL_STATUSES}


def write_json(path, data):
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Refusing to overwrite a linked file: {path.name}.")
    temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def revision(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_settings():
    return read_object(queue.SCREENING_SOURCE), read_object(queue.APPS_DIR.parent / "candidate_config.json")


def known_review(job):
    job_id = job.get("id", "")
    if not re.fullmatch(r"job_[0-9]+", job_id):
        raise ValueError("Invalid job ID for screening.")
    return read_review(queue.APPS_DIR / job_id)


def eligible(job):
    return job.get("status") in EDITABLE_SCREENING and not (queue.has_submission(job) or job.get("submission_attempt"))


def draft_fields(job, draft, settings, config):
    return field_details(draft, settings, config, suggest=eligible(job))


def completion(fields, draft):
    omitted = set(draft.get("omitted_fields", []))
    included = [info for label, info in fields.items() if not info["unverified"] and label not in omitted]
    return {"answered": sum(info["source"] != "unresolved" for info in included), "total": len(included),
            "needs_verification": sum(info["requirement"] == "unverified"
                                      for label, info in fields.items() if label not in omitted)}


def settings_view(data, settings, config):
    groups = []
    values = candidate_answers(settings, config)
    for group, definitions in GROUPS.items():
        groups.append({"title": group, "fields": [
            {"key": key, "label": title, "kind": kind, "value": values.get(key)}
            for key, title, kind, _, _ in definitions
        ]})
    unanswered = {}
    custom = settings.get("custom", {})
    for job in data.get("jobs", []):
        if not eligible(job):
            continue
        draft = known_review(job)
        omitted = set(draft.get("omitted_fields", []))
        for label, info in draft_fields(job, draft, settings, config).items():
            if label in omitted or (info["source"] != "unresolved" and not info["unverified"]):
                continue
            key = info["key"]
            title = DEFINITIONS[key][0] if key in DEFINITIONS else custom.get(key, {}).get("label", label)
            group = unanswered.setdefault(key or job["id"] + "/" + label,
                                          {"key": key, "label": title, "applications": []})
            group["applications"].append({**job_name(job), "field": label, "unverified": info["unverified"]})
    return {"revision": revision([settings, config]), "groups": groups,
            "custom": list(custom.values()), "unanswered": list(unanswered.values())}


def job_name(job):
    return {key: job.get(key) for key in ("id", "company", "title")}


def updated_settings(settings, config, changes, custom=None):
    if not isinstance(changes, dict) or set(changes) - DEFINITIONS.keys():
        raise ValueError("Supply known candidate setting keys.")
    settings, config = copy.deepcopy(settings), copy.deepcopy(config)
    settings["schema_version"] = 2
    settings.setdefault("defaults", {})
    for key, value in changes.items():
        target = config.setdefault("candidate", {}) if key in CONTACT_KEYS else settings["defaults"]
        target[key] = canonical_value(key, value)
    if custom is not None:
        if not isinstance(custom, list) or len(custom) > 100:
            raise ValueError("Supply up to 100 custom answers.")
        answers = {}
        for item in custom:
            if not isinstance(item, dict):
                raise ValueError("Each custom answer needs a label and answer.")
            label, value = item.get("label"), item.get("answer")
            if not isinstance(label, str) or not isinstance(value, str) or len(label) > 200 or len(value) > 4000:
                raise ValueError("Supply a label and answer for each custom entry.")
            key = normalize(label)
            if not key or not value.strip() or key in answers or key in ALIASES or key in DEFINITIONS:
                raise ValueError("Use a unique custom label. Edit standard questions in their own section.")
            if LOCAL_ONLY.search(key) or UNVERIFIED.search(key):
                raise ValueError("Consent, declarations, and unverified questions cannot be candidate defaults.")
            answers[key] = {"label": label.strip(), "answer": value.strip()}
        settings["custom"] = answers
    return settings, config


def propagation(data, settings, config, *, sender_changed=False, apply_defaults=True):
    plan = []
    for job in data.get("jobs", []):
        if not eligible(job):
            continue
        draft = known_review(job)
        details = field_details(draft, settings, config, replace_defaults=True, suggest=apply_defaults)
        old_fields = original_fields(draft)
        changed = [{"label": label, "before": old_fields[label], "after": info["value"]}
                   for label, info in details.items() if old_fields[label] != info["value"]]
        email = queue.APPS_DIR / job["id"] / "email_draft.txt"
        revoke = job["status"] in queue.APPROVAL_STATUSES and (bool(changed) or (sender_changed and email.is_file()))
        if changed or revoke:
            plan.append((job, draft, details, {**job_name(job), "fields": changed, "invalidate": revoke}))
    return plan


def revoke_review(data, job):
    if job["status"] in queue.APPROVAL_STATUSES:
        queue._clear_approval(job)
        queue._approval_transition(data, job, "TAILORED", "screening_review_invalidated")


def apply_propagation(data, plan):
    for job, draft, details, change in plan:
        if change["invalidate"]:
            revoke_review(data, job)
        if change["fields"]:
            update_fields(draft, {key: info["value"] for key, info in details.items()},
                          {key: info["source"] for key, info in details.items()})
            write_json(queue.APPS_DIR / job["id"] / "screening_review.json", draft)
            queue._log_event("candidate_defaults_propagated", job["id"])


def settings_change(data, payload):
    settings, config = load_settings()
    if payload.get("revision") != revision([settings, config]):
        raise ValueError("Candidate settings changed. Reload and review them again.")
    operation = payload.get("action")
    if operation not in {"preview", "save"}:
        raise ValueError("Unknown settings action.")
    updated, updated_config = updated_settings(settings, config, payload.get("changes", {}), payload.get("custom"))
    sender_changed = config.get("candidate", {}).get("email") != updated_config.get("candidate", {}).get("email")
    propagate = payload.get("propagate") is True
    plan = propagation(data, updated, updated_config, sender_changed=sender_changed, apply_defaults=propagate)
    changes = [change for _, _, _, change in plan]
    confirmation = revision([updated, updated_config, changes])
    if operation == "preview":
        return {"applications": changes, "preview_revision": confirmation}
    if (propagate or sender_changed) and payload.get("preview_revision") != confirmation:
        raise ValueError("Preview the affected applications before saving and applying these changes.")
    # Revoke any affected approval before writing new answers or the shared sender.
    apply_propagation(data, plan)
    if updated != settings:
        write_json(queue.SCREENING_SOURCE, updated)
    if updated_config != config:
        write_json(queue.APPS_DIR.parent / "candidate_config.json", updated_config)
    return {"message": "Candidate settings saved locally.", "applications": changes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Persist applicable defaults and revoke affected approvals")
    args = parser.parse_args()
    lock = queue.get_lock()
    try:
        data = queue.load_queue()
        plan = propagation(data, *load_settings())
        if args.apply:
            apply_propagation(data, plan)
        print(json.dumps([change for _, _, _, change in plan], ensure_ascii=False, indent=2))
    finally:
        queue.release_lock(lock)


if __name__ == "__main__":
    main()
