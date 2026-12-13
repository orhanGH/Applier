"""Resolve the labels recorded on application forms against local candidate settings."""

import json
import re
import unicodedata
from datetime import date, datetime


# Key, display label, type, and exact equivalent form labels (German, then English).
GROUPS = {
    "Personal information": (
        ("first_name", "First name", "text", "Vorname|Vornamen", "First name|Given name"),
        ("last_name", "Last name", "text", "Nachname|Familienname", "Last name|Surname|Family name"),
        ("full_name", "Full name", "text", "Vollständiger Name", "Full name"),
        ("email", "Email", "text", "E-Mail|E-Mail-Adresse|Email", "Email address|E-mail address"),
        ("phone", "Phone", "text", "Telefon|Telefonnummer|Mobilnummer", "Phone|Phone number|Mobile number"),
        ("city", "City of residence", "text", "Wohnort|Stadt", "City of residence|Current city"),
        ("birth_date", "Date of birth", "date", "Geburtsdatum", "Date of birth"),
        ("address", "Postal address", "text", "Anschrift|Vollständige Anschrift", "Postal address|Full address"),
        ("street", "Street and house number", "text", "Straße und Hausnummer", "Street and house number|Street address"),
        ("postal_code", "Postal code", "text", "Postleitzahl|PLZ", "Postal code|ZIP code"),
    ),
    "Education and languages": (
        ("degree", "Highest completed degree", "text", "Höchster abgeschlossener Studienabschluss", "Highest completed degree"),
        ("field_of_study", "Field of study", "text", "Studienfach|Studienrichtung", "Field of study|Major"),
        ("university", "University", "text", "Universität|Hochschule", "University|Educational institution"),
        ("graduation_date", "Degree completion date", "date", "Studienabschlussdatum|Abschlussdatum", "Degree completion date|Graduation date"),
        ("qualifications", "Qualifications", "text", "Qualifikationen", "Qualifications"),
        ("german", "German proficiency", "text", "Deutschkenntnisse|Deutsch Sprachniveau|Wie gut sind Ihre Deutschkenntnisse",
         "German proficiency|German language level|How proficient are you in German"),
        ("english", "English proficiency", "text", "Englischkenntnisse|Englisch Sprachniveau",
         "English proficiency|English language level|How proficient are you in English"),
    ),
    "Salary and availability": (
        ("earliest_start", "Earliest start date", "date",
         "Verfügbar ab|Verfügbar ab (TT.MM.JJJJ)|Verfügbar ab (falls abgefragt)|Frühestmöglicher Eintrittstermin|Frühester Starttermin|Ab wann können Sie anfangen",
         "Available from|Earliest start date|Earliest starting date|Earliest possible start date|When can you start|What is your earliest start date|Start date (YYYY-MM-DD)"),
        ("annual_salary_eur", "Gross annual salary in EUR", "salary",
         "Gehaltsvorstellung|Gehaltsvorstellung (brutto/Jahr)|Gehaltsvorstellung (EUR brutto/Jahr)|Bruttojahresgehalt erwartet",
         "Salary expectation|Expected salary|Desired salary|Expected gross annual salary|Gross annual salary (EUR)|Annual salary expectation (EUR)"),
        ("notice_period", "Notice period", "text", "Kündigungsfrist|Aktuelle Kündigungsfrist",
         "Notice period|Current notice period|What is your notice period"),
    ),
    "Employment preferences": (
        ("full_time", "Available for full-time work", "boolean", "Vollzeit möglich|Sind Sie für Vollzeit verfügbar|Vollzeit verfügbar",
         "Available for full-time work|Are you available for full-time work"),
        ("part_time", "Available for part-time work", "boolean", "Teilzeit möglich|Sind Sie für Teilzeit verfügbar|Teilzeit verfügbar",
         "Available for part-time work|Are you available for part-time work"),
        ("weekly_hours", "Preferred weekly hours", "text", "Gewünschte Wochenstunden|Gewünschte Arbeitsstunden pro Woche",
         "Preferred weekly hours|Desired hours per week"),
    ),
    "Location and travel preferences": (
        ("preferred_locations", "Preferred locations", "text", "Bevorzugte Standorte|Bevorzugte Arbeitsorte",
         "Preferred locations|Preferred work locations"),
        ("remote", "Available for remote work", "boolean", "Remote-Arbeit möglich|Bereitschaft zur Remote-Arbeit",
         "Available for remote work|Open to remote work|Are you available for remote work"),
        ("hybrid", "Available for hybrid work", "boolean", "Hybrides Arbeiten möglich|Bereitschaft zu hybrider Arbeit",
         "Available for hybrid work|Open to hybrid work|Are you available for hybrid work"),
        ("travel", "Willing to travel", "boolean", "Reisebereitschaft|Projektbedingte Reisebereitschaft|Bereitschaft zu Dienstreisen|Sind Sie reisebereit|Sind Sie bereit zu reisen",
         "Willing to travel|Travel willingness|Willingness to travel|Are you willing to travel|Are you willing to travel for work"),
        ("relocation", "Willing to relocate", "boolean", "Umzugsbereitschaft|Sind Sie umzugsbereit",
         "Willing to relocate|Are you willing to relocate"),
    ),
    "Work authorization and sponsorship": (
        ("authorized_germany", "Authorized to work in Germany", "boolean",
         "Sind Sie berechtigt in Deutschland zu arbeiten|Arbeitserlaubnis für Deutschland vorhanden",
         "Are you authorized to work in Germany|Are you legally authorized to work in Germany"),
        ("sponsorship_germany", "Requires visa sponsorship for Germany now or in the future", "boolean",
         "Benötigen Sie jetzt oder künftig Visa-Sponsoring für Deutschland",
         "Will you now or in the future require visa sponsorship for Germany|Do you now or in the future require sponsorship to work in Germany"),
    ),
    "Frequently asked questions": (
        ("professional_link", "Professional profile URL", "text", "LinkedIn-Profil|LinkedIn-Profil-URL", "LinkedIn profile|LinkedIn profile URL"),
        ("portfolio", "Portfolio URL", "text", "Portfolio-URL|Portfolio-Link", "Portfolio URL|Portfolio link"),
    ),
}

DEFINITIONS = {key: (title, kind) for group in GROUPS.values() for key, title, kind, _, _ in group}
CONTACT_KEYS = {"first_name", "last_name", "full_name", "email", "phone", "city"}
SOURCES = {"candidate_default", "employer_specific", "manually_edited"}
REQUIREMENTS = {"required", "optional", "unverified"}
UNVERIFIED = re.compile(r"\b(?:falls abgefragt|falls gefragt|wenn abgefragt|if asked|if applicable|portal ladt dynamisch)\b")
LOCAL_ONLY = re.compile(
    r"datenschutz|privacy|talentpool|talent pool|background check|background screening|criminal record|"
    r"einwillig|zustimm|consent|acknowledg|declaration|erklarung|eidesstatt|terms and conditions|"
    r"nutzungsbedingungen|rechtliche bestatig|drug test|fuhrungszeugnis|i agree|i certify|dsgvo|gdpr|datenverarbeitung"
)


def normalize(label):
    plain = "".join(c for c in unicodedata.normalize("NFKD", label.casefold()) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", plain))


ALIASES = {
    normalize(alias): (key, language)
    for group in GROUPS.values()
    for key, _, _, german, english in group
    for language, labels in (("de", german), ("en", english))
    for alias in labels.split("|")
}


def read_object(path):
    """Read only explicitly configured facts, without sample-candidate fallbacks."""
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Linked settings or review path: {path.name}.")
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object.")
    return value


def read_review(job_dir):
    if job_dir.is_symlink() or job_dir.is_junction():
        raise ValueError("Linked job review path.")
    return read_object(job_dir / "screening_review.json")


def original_fields(draft):
    return {**draft.get("contact_draft", {}), **draft.get("screening_answers", {})}


def needs_confirmation(answer):
    return isinstance(answer, str) and normalize(answer.rpartition(";")[2]) in {
        "auswahl bestatigen", "confirm selection", "to be confirmed",
    }


def excluded_labels(draft):
    observed = set(draft.get("observed_fields", []))
    return {label for label in original_fields(draft) if UNVERIFIED.search(normalize(label)) and label not in observed}


def form_requirements(draft):
    fields = original_fields(draft)
    declared = draft.get("field_requirements", {})
    if not isinstance(declared, dict) or any(
        label not in fields or not isinstance(value, str) or value not in REQUIREMENTS
        for label, value in declared.items()
    ):
        raise ValueError("Invalid recorded form requirements.")
    excluded = excluded_labels(draft)
    return {label: "unverified" if label in excluded else declared.get(label, "unverified") for label in fields}


def verified_answers(draft, values, omitted):
    requirements = form_requirements(draft)
    final = {}
    missing = []
    for label, requirement in requirements.items():
        value = values[label]
        usable = label not in omitted and isinstance(value, str) and value.strip() and not needs_confirmation(value)
        if requirement == "required" and not usable:
            missing.append(label)
        if requirement != "unverified" and usable:
            final[label] = value
    return final, missing


def match_field(label, custom, *, observed=False):
    label_key = normalize(label)
    if LOCAL_ONLY.search(label_key) or (not observed and UNVERIFIED.search(label_key)):
        return None, None
    return ALIASES.get(label_key) or ((label_key, None) if label_key in custom else (None, None))


def candidate_answers(settings, config):
    answers = dict(settings.get("defaults", {}))
    answers.update({key: value for key, value in config.get("candidate", {}).items() if key in CONTACT_KEYS})
    education = config.get("evidence", {}).get("verified_education", {})
    if isinstance(education, list):
        education = education[0] if len(education) == 1 else {}
    if not isinstance(education, dict):
        education = {}
    for key, evidence_key in (
        ("degree", "degree"), ("field_of_study", "field"), ("university", "institution"), ("graduation_date", "completion_date"),
    ):
        answers.setdefault(key, education.get(evidence_key))
    locations = config.get("filters", {}).get("default_scout_locations", [])
    answers.setdefault("preferred_locations", "; ".join(locations) if locations else None)
    return answers


def canonical_value(key, value):
    if value is None or value == "":
        return None
    kind = DEFINITIONS[key][1]
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and normalize(value) in {"ja", "nein", "yes", "no", "true", "false"}:
            return normalize(value) in {"ja", "yes", "true"}
        raise ValueError(f"{DEFINITIONS[key][0]} requires Yes or No.")
    if kind == "salary":
        if isinstance(value, str):
            match = re.fullmatch(r"\s*([0-9]{1,3}(?:[., ][0-9]{3})+|[0-9]+)(?:\s*(?:EUR|€)(?:\s+brutto pro Jahr)?)?\s*", value, re.I)
            if match:
                value = int(re.sub(r"[., ]", "", match[1]))
        if type(value) is int and 0 < value <= 10_000_000:
            return value
        raise ValueError("Use a positive whole number for annual gross salary in EUR.")
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError(f"{DEFINITIONS[key][0]} requires nonempty text (up to 4,000 characters).")
    if kind == "date":
        try:
            if re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", value):
                return datetime.strptime(value, "%d.%m.%Y").date().isoformat()
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise ValueError(f"{DEFINITIONS[key][0]} requires a valid date.") from exc
    return value.strip()


def format_answer(key, value, language, field_format):
    kind = DEFINITIONS[key][1]
    if kind == "boolean":
        if field_format == "true_false":
            return "true" if value else "false"
        return ({True: "Ja", False: "Nein"} if language == "de" else {True: "Yes", False: "No"})[value]
    if kind == "date":
        if field_format == "iso_date" or (language == "en" and field_format != "german_date"):
            return value
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    if kind == "salary":
        if field_format == "number":
            return str(value)
        if language == "de":
            return f"{value:,}".replace(",", ".") + " EUR brutto pro Jahr"
        return f"EUR {value:,} gross per year"
    return value


def field_details(draft, settings, config, *, replace_defaults=False, suggest=True):
    values = candidate_answers(settings, config)
    custom = settings.get("custom", {})
    skipped = excluded_labels(draft)
    requirements = form_requirements(draft)
    omitted = set(draft.get("omitted_fields", []))
    saved_sources = draft.get("field_sources", {})
    details = {}
    for label, saved in original_fields(draft).items():
        key, language = match_field(label, custom, observed=label not in skipped)
        source = saved_sources.get(label)
        pending = needs_confirmation(saved)
        if not saved or pending:
            source = "unresolved"
        elif source not in SOURCES:
            source = "employer_specific"
        value = saved
        if suggest and not pending and label not in omitted and (
            source == "unresolved" or (source == "candidate_default" and replace_defaults)
        ):
            if key in DEFINITIONS and values.get(key) is not None:
                item = canonical_value(key, values[key])
                value = format_answer(key, item, language, draft.get("field_formats", {}).get(label)) if item is not None else None
            else:
                value = custom.get(key, {}).get("answer")
            source = "candidate_default" if value is not None else "unresolved"
        details[label] = {"value": value, "source": source, "key": key, "unverified": label in skipped,
                          "requirement": requirements[label]}
    return details


def update_fields(draft, answers, sources):
    contact = draft.get("contact_draft", {})
    draft["contact_draft"] = {label: answers[label] for label in contact}
    draft["screening_answers"] = {label: value for label, value in answers.items() if label not in contact}
    draft["field_sources"] = {label: source for label, source in sources.items() if source in SOURCES}
