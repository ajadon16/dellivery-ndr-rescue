from __future__ import annotations

from dataclasses import dataclass, field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BrandConfig

ALL_RECOVERY_ACTIONS = ("reattempt", "address_update", "prepaid", "rto")
ALL_LANGUAGES = ("en", "hinglish", "hi", "ta")


@dataclass(frozen=True)
class BrandPolicy:
    brand_name: str
    display_name: str
    tone: str = "friendly"
    allowed_actions: tuple[str, ...] = ALL_RECOVERY_ACTIONS
    supported_languages: tuple[str, ...] = ALL_LANGUAGES
    custom_messages: dict[str, str] = field(default_factory=dict)
    restrictions: dict[str, object] = field(default_factory=dict)
    voice_enabled: bool = False
    voice_languages: tuple[str, ...] = ("en", "hi", "ta")
    max_voice_attempts: int = 1

    def allows_action(self, action: str) -> bool:
        return action in self.allowed_actions

    def resolve_language(self, requested_lang: str) -> str:
        if requested_lang in self.supported_languages:
            return requested_lang
        if self.supported_languages:
            return self.supported_languages[0]
        return "en"


def policy_from_row(row: BrandConfig) -> BrandPolicy:
    return BrandPolicy(
        brand_name=row.brand_name,
        display_name=row.display_name,
        tone=row.tone,
        allowed_actions=tuple(row.allowed_actions_json or ALL_RECOVERY_ACTIONS),
        supported_languages=tuple(row.supported_languages_json or ALL_LANGUAGES),
        custom_messages=dict(row.custom_messages_json or {}),
        restrictions=dict(row.restrictions_json or {}),
        voice_enabled=bool(row.voice_enabled),
        voice_languages=tuple(row.voice_languages_json or ("en", "hi", "ta")),
        max_voice_attempts=int(row.max_voice_attempts or 1),
    )


def get_brand_policy(db: Session, brand_name: str) -> BrandPolicy | None:
    """
    Returns strictly isolated brand policy for the exact brand name.
    One brand NEVER inherits another brand's configuration.
    """
    row = db.scalar(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
    if row is None:
        return None
    return policy_from_row(row)


def seed_default_brands(db: Session) -> list[BrandConfig]:
    """Seeds three clearly distinct example brand configurations if absent."""
    defaults = [
        {
            "brand_name": "boAt",
            "display_name": "boAt Lifestyle",
            "tone": "friendly",
            "allowed_actions_json": ["reattempt", "address_update", "prepaid", "rto"],
            "supported_languages_json": ["en", "hinglish", "hi", "ta"],
            "custom_messages_json": {
                "en": "Hey! Quick update on your boAt order delivery.",
                "hi": "नमस्ते! आपके boAt ऑर्डर की डिलीवरी के बारे में एक त्वरित अपडेट।",
                "ta": "வணக்கம்! உங்கள் boAt ஆர்டர் டெலிவரி பற்றிய விரைவான தகவல்.",
            },
            "restrictions_json": {"no_discounts": True, "no_refunds": True},
            "voice_enabled": True,
            "voice_languages_json": ["en", "hi", "ta"],
            "max_voice_attempts": 1,
        },
        {
            "brand_name": "Bewakoof",
            "display_name": "Bewakoof",
            "tone": "concise",
            "allowed_actions_json": ["reattempt", "address_update", "rto"],  # prepaid intentionally disabled
            "supported_languages_json": ["en", "hinglish", "hi", "ta"],
            "custom_messages_json": {
                "en": "Bewakoof delivery update: action needed on your COD parcel.",
            },
            "restrictions_json": {"no_discounts": True, "cod_to_prepaid_disabled": True},
            "voice_enabled": False,
            "voice_languages_json": ["en"],
            "max_voice_attempts": 1,
        },
        {
            "brand_name": "Wakefit",
            "display_name": "Wakefit Home",
            "tone": "formal",
            "allowed_actions_json": ["reattempt", "address_update", "prepaid"],  # rto disabled (ops-only)
            "supported_languages_json": ["en", "hi", "ta"],
            "custom_messages_json": {
                "en": "Greetings from Wakefit Home regarding your scheduled shipment.",
                "hi": "Wakefit Home की ओर से आपके ऑर्डर के संबंध में सादर नमस्कार।",
                "ta": "Wakefit Home சார்பாக உங்கள் ஆர்டர் டெலிவரி குறித்த வணக்கம்.",
            },
            "restrictions_json": {"no_discounts": True, "rto_requires_ops": True},
            "voice_enabled": True,
            "voice_languages_json": ["en", "hi", "ta"],
            "max_voice_attempts": 1,
        },
    ]
    created: list[BrandConfig] = []
    updated = False
    for spec in defaults:
        existing = db.scalar(select(BrandConfig).where(BrandConfig.brand_name == spec["brand_name"]))
        if existing is None:
            row = BrandConfig(**spec)
            db.add(row)
            created.append(row)
        elif (
            spec["brand_name"] == "Bewakoof"
            and list(existing.supported_languages_json or []) == ["en", "hinglish"]
        ):
            # Safely upgrade legacy Bewakoof seed records while preserving tone/actions/restrictions
            existing.supported_languages_json = list(spec["supported_languages_json"])
            updated = True
    if created or updated:
        db.flush()
    return created
