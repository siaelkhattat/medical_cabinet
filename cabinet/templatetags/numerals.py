from django import template
from django.conf import settings

register = template.Library()

ARABIC_INDIC_MAP = {
    '0': '٠', '1': '١', '2': '٢', '3': '٣', '4': '٤',
    '5': '٥', '6': '٦', '7': '٧', '8': '٨', '9': '٩'
}

@register.filter
def to_arabic_numerals(value):
    try:
        s = str(value)
    except Exception:
        return value
    use_ar = getattr(settings, 'ARABIC_INDIC_NUMERALS', False)
    if not use_ar:
        return s
    return ''.join(ARABIC_INDIC_MAP.get(ch, ch) for ch in s)
