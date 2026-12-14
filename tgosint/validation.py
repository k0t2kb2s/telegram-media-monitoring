import json

from .common import CONFIG


POST_ORIGINS = {"own", "forward", "mixed"}
TARGET_TYPES = {"person", "govbody", "party", "company", "media", "country", "region", "other"}
SOURCE_VOICES = {"channel", "quoted_person", "forwarded_channel", "unclear"}
CHANNEL_RELATIONS = {"endorses", "rejects", "neutral_reporting", "unclear"}
POLARITIES = {"critical", "negative", "unclear"}
PROMOTION_LABELS = {
    "explicit_ad", "likely_promotional", "possible_promotional", "no_signals", "unclear"
}
REVIEW_THRESHOLD = 0.70


def load_reference_ids():
    path = CONFIG / "entities_kz.json"
    if not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["canonical_id"] for item in data.get("entities", [])}


def load_technique_ids():
    path = CONFIG / "techniques.json"
    if not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["id"] for item in data.get("techniques", [])}


def load_promotion_signal_ids():
    path = CONFIG / "promotion_signals.json"
    if not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return set(data.get("signals", []))


def in_unit_interval(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def event_is_own(event):
    return event.get("source_voice") == "channel" or event.get("channel_relation") == "endorses"


def derive_post_origin(model_origin, fwd_from_channel):
    if fwd_from_channel:
        return "forward"
    return model_origin if model_origin in {"own", "mixed"} else "own"


def review_reasons(label):
    reasons = []
    if not label["valid"]:
        reasons.append("invalid")
    if label["classification_confidence"] < REVIEW_THRESHOLD:
        reasons.append("low_classification_confidence")
    if label["promotion_label"] in {"likely_promotional", "possible_promotional", "unclear"}:
        reasons.append("promotion_review")
    if (
        label["promotion_label"] != "no_signals"
        and label["promotion_confidence"] < REVIEW_THRESHOLD
    ):
        reasons.append("low_promotion_confidence")

    for event in label["criticism_events"]:
        if event["confidence"] < REVIEW_THRESHOLD:
            reasons.append("low_event_confidence")
        if event["source_voice"] == "unclear" or event["channel_relation"] == "unclear":
            reasons.append("unclear_voice")
        if not event.get("target_id"):
            reasons.append("new_target")
        if "sarcasm" in event.get("techniques", []):
            reasons.append("sarcasm")
    return sorted(set(reasons))


def validate_analysis(
    data,
    text,
    fwd_from_channel=None,
    known_ids=None,
    known_techniques=None,
    known_promotion_signals=None,
):
    known_ids = load_reference_ids() if known_ids is None else set(known_ids)
    known_techniques = load_technique_ids() if known_techniques is None else set(known_techniques)
    known_promotion_signals = (
        load_promotion_signal_ids()
        if known_promotion_signals is None
        else set(known_promotion_signals)
    )
    errors = []

    if not isinstance(data, dict):
        data = {}
        errors.append("response_not_object")

    criticism_present = data.get("criticism_present")
    if not isinstance(criticism_present, bool):
        errors.append("criticism_present_not_boolean")
        criticism_present = False

    model_origin = data.get("post_origin")
    if model_origin not in POST_ORIGINS:
        errors.append("invalid_post_origin")
        model_origin = "own"
    if model_origin == "forward" and not fwd_from_channel:
        errors.append("forward_without_metadata")
    post_origin = derive_post_origin(model_origin, fwd_from_channel)

    classification_confidence = data.get("classification_confidence")
    if not in_unit_interval(classification_confidence):
        errors.append("invalid_classification_confidence")
        classification_confidence = 0.0

    promotion = data.get("promotion_assessment")
    if not isinstance(promotion, dict):
        errors.append("promotion_assessment_not_object")
        promotion = {}

    promotion_label = promotion.get("label")
    if promotion_label not in PROMOTION_LABELS:
        errors.append("invalid_promotion_label")
        promotion_label = "unclear"

    promotion_subject_raw = str(promotion.get("subject_raw") or "").strip()
    promotion_reason = str(promotion.get("reason") or "").strip()
    promotion_evidence_quote = str(promotion.get("evidence_quote") or "").strip()
    promotion_confidence = promotion.get("confidence")
    if not in_unit_interval(promotion_confidence):
        errors.append("invalid_promotion_confidence")
        promotion_confidence = 0.0

    promotion_signals = promotion.get("signals", [])
    if not isinstance(promotion_signals, list):
        errors.append("promotion_signals_not_array")
        promotion_signals = []
    clean_promotion_signals = []
    for signal in promotion_signals:
        if signal not in known_promotion_signals:
            errors.append("unknown_promotion_signal")
            continue
        if signal not in clean_promotion_signals:
            clean_promotion_signals.append(signal)

    if promotion_label != "no_signals":
        if not promotion_subject_raw:
            errors.append("missing_promotion_subject")
        elif promotion_subject_raw.casefold() not in text.casefold():
            errors.append("promotion_subject_not_in_text")
        if not promotion_reason:
            errors.append("missing_promotion_reason")
        elif len(promotion_reason) > 240:
            errors.append("promotion_reason_too_long")
        if not promotion_evidence_quote:
            errors.append("missing_promotion_evidence_quote")
        elif promotion_evidence_quote not in text:
            errors.append("promotion_quote_not_in_text")
        elif len(promotion_evidence_quote) > 240:
            errors.append("promotion_quote_too_long")
    if promotion_label == "explicit_ad" and not {
        "ad_marker", "partner_material"
    }.intersection(clean_promotion_signals):
        errors.append("explicit_ad_without_marker")
    if promotion_label == "likely_promotional" and len(clean_promotion_signals) < 2:
        errors.append("likely_promotional_without_two_signals")
    if promotion_label == "no_signals":
        promotion_subject_raw = ""
        promotion_reason = ""
        promotion_evidence_quote = ""
        clean_promotion_signals = []

    raw_events = data.get("criticism_events", [])
    if not isinstance(raw_events, list):
        errors.append("criticism_events_not_array")
        raw_events = []
    if criticism_present and not raw_events:
        errors.append("critical_post_without_events")
    if not criticism_present and raw_events:
        errors.append("events_on_noncritical_post")

    events = []
    for index, raw_event in enumerate(raw_events):
        prefix = f"event_{index}"
        if not isinstance(raw_event, dict):
            errors.append(f"{prefix}_not_object")
            continue

        target_raw = str(raw_event.get("target_raw") or "").strip()
        if not target_raw:
            errors.append(f"{prefix}_missing_target")
        elif target_raw.casefold() not in text.casefold():
            errors.append(f"{prefix}_target_not_in_text")

        target_id = str(raw_event.get("target_id") or "").strip() or None
        if target_id and target_id not in known_ids:
            target_id = None

        target_type = raw_event.get("target_type")
        if target_type not in TARGET_TYPES:
            target_type = "other"

        source_voice = raw_event.get("source_voice")
        if source_voice not in SOURCE_VOICES:
            errors.append(f"{prefix}_invalid_source_voice")
            source_voice = "unclear"

        critic_raw = str(raw_event.get("critic_raw") or "").strip()
        if not critic_raw:
            errors.append(f"{prefix}_missing_critic")
        elif source_voice == "quoted_person" and critic_raw.casefold() not in text.casefold():
            errors.append(f"{prefix}_critic_not_in_text")

        reason = str(raw_event.get("reason") or "").strip()
        if not reason:
            errors.append(f"{prefix}_missing_reason")
        elif len(reason) > 240:
            errors.append(f"{prefix}_reason_too_long")

        channel_relation = raw_event.get("channel_relation")
        if channel_relation not in CHANNEL_RELATIONS:
            errors.append(f"{prefix}_invalid_channel_relation")
            channel_relation = "unclear"

        polarity = raw_event.get("polarity")
        if polarity not in POLARITIES:
            errors.append(f"{prefix}_invalid_polarity")
            polarity = "unclear"

        strength = raw_event.get("strength")
        if not in_unit_interval(strength):
            errors.append(f"{prefix}_invalid_strength")
            strength = 0.0

        evidence_quote = str(raw_event.get("evidence_quote") or "").strip()
        if not evidence_quote:
            errors.append(f"{prefix}_missing_evidence_quote")
        elif evidence_quote not in text:
            errors.append(f"{prefix}_quote_not_in_text")
        elif len(evidence_quote) > 240:
            errors.append(f"{prefix}_quote_too_long")

        confidence = raw_event.get("confidence")
        if not in_unit_interval(confidence):
            errors.append(f"{prefix}_invalid_confidence")
            confidence = 0.0

        techniques = raw_event.get("techniques", [])
        if not isinstance(techniques, list):
            errors.append(f"{prefix}_techniques_not_array")
            techniques = []
        clean_techniques = []
        for technique in techniques:
            if technique not in known_techniques:
                errors.append(f"{prefix}_unknown_technique")
                continue
            if technique not in clean_techniques:
                clean_techniques.append(technique)

        if post_origin == "forward":
            if source_voice == "channel":
                source_voice = "forwarded_channel"
            channel_relation = "neutral_reporting"

        events.append({
            "critic_raw": critic_raw,
            "target_raw": target_raw,
            "target_id": target_id,
            "target_type": target_type,
            "reason": reason,
            "source_voice": source_voice,
            "channel_relation": channel_relation,
            "polarity": polarity,
            "strength": float(strength),
            "evidence_quote": evidence_quote,
            "confidence": float(confidence),
            "techniques": clean_techniques,
        })

    label = {
        "criticism_present": criticism_present,
        "post_origin": post_origin,
        "classification_confidence": float(classification_confidence),
        "promotion_label": promotion_label,
        "promotion_subject_raw": promotion_subject_raw,
        "promotion_reason": promotion_reason,
        "promotion_evidence_quote": promotion_evidence_quote,
        "promotion_confidence": float(promotion_confidence),
        "promotion_signals": clean_promotion_signals,
        "criticism_events": events,
        "valid": not errors,
        "validation_errors": errors,
    }
    reasons = review_reasons(label)
    label["review_status"] = "pending" if reasons else "not_required"
    label["review_reasons"] = reasons
    return label
