import re

from django.core.exceptions import ValidationError


PHONE_ERROR_MESSAGE = (
    "Veuillez saisir un numéro de téléphone valide pour recevoir les notifications."
)

STRICT_MA_E164_REGEX = re.compile(r"^\+212[5-7]\d{8}$")


def normalize_and_validate_phone(phone_raw: str) -> str:
    """
    Normalize and validate a Moroccan phone number to E.164 format.
    Returns a strict +212XXXXXXXXX string, or raises ValidationError.
    """
    if not phone_raw:
        raise ValidationError(PHONE_ERROR_MESSAGE)

    cleaned = re.sub(r"[^\d+]", "", str(phone_raw).strip())
    if not cleaned:
        raise ValidationError(PHONE_ERROR_MESSAGE)

    normalized = cleaned
    if cleaned.startswith("00"):
        normalized = f"+{cleaned[2:]}"
    elif cleaned.startswith("0") and len(cleaned) == 10:
        normalized = f"+212{cleaned[1:]}"
    elif cleaned.startswith("212") and len(cleaned) == 12:
        normalized = f"+{cleaned}"
    elif cleaned.startswith("+"):
        normalized = cleaned
    elif len(cleaned) == 9:
        normalized = f"+212{cleaned}"

    # Try phonenumbers first when available.
    try:
        import phonenumbers

        parsed = phonenumbers.parse(normalized, "MA")
        if not (phonenumbers.is_valid_number(parsed) and phonenumbers.is_possible_number(parsed)):
            raise ValidationError(PHONE_ERROR_MESSAGE)

        normalized = phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.E164
        )
    except ImportError:
        # Fallback to strict regex if library is unavailable.
        pass
    except phonenumbers.NumberParseException as exc:  # type: ignore[name-defined]
        raise ValidationError(PHONE_ERROR_MESSAGE) from exc

    if not STRICT_MA_E164_REGEX.match(normalized):
        raise ValidationError(PHONE_ERROR_MESSAGE)

    return normalized
