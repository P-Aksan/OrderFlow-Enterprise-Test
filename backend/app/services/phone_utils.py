"""Indian mobile number normalization (+91 E.164) and safe digit masking utilities."""
import re


def normalize_indian_phone(raw_phone: str | None) -> str | None:
    """Normalize Indian mobile numbers to +91XXXXXXXXXX or validate international E.164.

    Returns None when raw_phone is empty or cannot be normalized to a valid mobile number.
    """
    if raw_phone is None:
        return None
    cleaned = raw_phone.strip()
    if not cleaned:
        return None

    # Remove spaces, hyphens, parentheses, and dots
    compact = re.sub(r"[\s\-\(\)\.]+", "", cleaned)

    # Local 10-digit Indian mobile (starts with 6-9)
    if re.fullmatch(r"[6-9]\d{9}", compact):
        return f"+91{compact}"

    # Leading 0 + 10-digit Indian mobile (0XXXXXXXXXX)
    if re.fullmatch(r"0[6-9]\d{9}", compact):
        return f"+91{compact[1:]}"

    # Country code 91 without + (91XXXXXXXXXX)
    if re.fullmatch(r"91[6-9]\d{9}", compact):
        return f"+{compact}"

    # Explicit +91XXXXXXXXXX
    if re.fullmatch(r"\+91[6-9]\d{9}", compact):
        return compact

    # General E.164 international format (+ followed by 8-15 digits)
    if re.fullmatch(r"\+[1-9]\d{7,14}", compact):
        return compact

    return None


def to_msg91_mobile(e164_phone: str) -> str:
    """Convert +91XXXXXXXXXX to MSG91 Flow API format (91XXXXXXXXXX without '+')."""
    return e164_phone.lstrip("+")


def to_whatsapp_mobile(e164_phone: str) -> str:
    """Convert +91XXXXXXXXXX to Meta WhatsApp Cloud API format (91XXXXXXXXXX without '+')."""
    return e164_phone.lstrip("+")


def mask_phone(phone: str | None) -> str:
    """Mask middle digits of a phone number for safe UI/log display (e.g. +91******3210)."""
    if not phone:
        return "—"
    clean = phone.strip()
    if len(clean) <= 4:
        return "****"
    prefix = clean[:3] if clean.startswith("+") else clean[:2]
    suffix = clean[-4:]
    masked_len = max(4, len(clean) - len(prefix) - len(suffix))
    return f"{prefix}{'*' * masked_len}{suffix}"
