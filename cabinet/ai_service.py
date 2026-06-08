"""
cabinet/ai_service.py
Agent IA Médical basé sur Mistral — analyse les notes libres de l'assistante
et retourne des données cliniques structurées.
"""

import json
import logging
import os

logger = logging.getLogger(__name__)

# ── Import Mistral au niveau module (fail fast, message clair) ──────────────
# mistralai v2.x est un namespace package : la classe Mistral est dans mistralai.client
try:
    from mistralai.client import Mistral as _MistralClient
    _MISTRAL_AVAILABLE = True
    logger.info("✅ Package mistralai.client importé avec succès.")
except ImportError:
    _MistralClient = None          # type: ignore
    _MISTRAL_AVAILABLE = False
    logger.warning(
        "Package 'mistralai.client' introuvable. "
        "Vérifiez que mistralai>=2.0 est installé dans l'environnement Python du serveur."
    )


MISTRAL_API_KEY='5mRs44SJvtxPShgA1tkJwPPvluZb5Zil'
    


MISTRAL_MODEL = "mistral-large-latest"

_PROMPT_TEMPLATE = """\
En tant qu'assistant médical expert, analyse la note suivante prise par une assistante.
Extrais les informations et suggère des hypothèses cliniques.

Note de l'assistante : "{note}"

Tu DOIS répondre UNIQUEMENT avec un objet JSON respectant strictement ce format :
{{
    "symptoms": [
        {{ "name": "nom du symptôme", "severity": "1-10", "duration": "durée" }}
    ],
    "possible_diagnostics": [
        {{ "condition": "nom de la pathologie", "probability": "0-100%" }}
    ],
    "suggested_treatments": [
        {{ "medication": "nom du médicament ou examen", "dosage_hint": "conseil de dosage ou type d'examen" }}
    ],
    "complexity_score": 5
}}

Règles :
- complexity_score : entier entre 1 et 10. 1-3 routine, 4-7 modéré, 8-10 urgence.
- Langue : Français.
"""


def analyze_medical_note(note_text: str) -> dict | None:
    """
    Envoie une note libre à l'API Mistral et retourne un dictionnaire structuré
    avec symptoms, possible_diagnostics, suggested_treatments et complexity_score.

    Retourne None si la note est trop courte, si Mistral n'est pas disponible,
    ou si l'appel échoue.
    """
    if not note_text or len(note_text.strip()) < 5:
        logger.debug("Note trop courte pour l'analyse IA (%d chars) — ignorée.", len(note_text or ''))
        return None

    if not _MISTRAL_AVAILABLE:
        logger.error("Mistral indisponible — package non installé dans cet environnement.")
        return None

    prompt = _PROMPT_TEMPLATE.format(note=note_text.strip())

    try:
        client = _MistralClient(api_key=MISTRAL_API_KEY)
        response = client.chat.complete(
            model=MISTRAL_MODEL,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
        )
        raw_content = response.choices[0].message.content
        result = json.loads(raw_content)

        # Validation minimale de la structure attendue
        if not isinstance(result, dict):
            logger.error("Réponse Mistral invalide (non-dict): %s", raw_content[:200])
            return None

        logger.info(
            "✅ Analyse Mistral réussie — complexity_score=%s, symptoms=%d, diagnostics=%d",
            result.get("complexity_score"),
            len(result.get("symptoms", [])),
            len(result.get("possible_diagnostics", [])),
        )
        return result

    except json.JSONDecodeError as e:
        logger.error("Réponse Mistral non-parseable en JSON: %s", e)
        return None
    except Exception as e:
        logger.error("Erreur lors de l'appel à l'API Mistral : %s", e, exc_info=True)
        return None
