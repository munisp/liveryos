"""User-facing i18n catalogs (Phase 101) — DDPortugal BRD NFR-12.

English and Portuguese (pt-PT) at minimum, for the passenger and
chauffeur surfaces. Rules:
- Every surface must have identical key sets in every language — a
  missing translation fails the test-suite, it never silently falls
  back to the wrong language in production.
- Fallback to English is explicit and REPORTED (the caller knows it
  happened), matching the platform's no-silent-degradation rule.
- Empty translation strings are forbidden.
"""
from __future__ import annotations


class I18nError(ValueError):
    pass


SUPPORTED = ("en", "pt-PT")

CATALOGS: dict[str, dict[str, dict[str, str]]] = {
    "passenger": {
        "en": {
            "booking_confirmed": "Your booking is confirmed",
            "driver_assigned": "Your chauffeur has been assigned",
            "driver_on_way": "Your chauffeur is on the way",
            "driver_arrived": "Your chauffeur has arrived",
            "trip_started": "Your trip has started",
            "trip_completed": "Your trip is complete",
            "booking_cancelled": "Your booking has been cancelled",
            "track_live": "Track your chauffeur live",
            "link_expired": "This tracking link has expired",
            "rate_trip": "Rate your trip",
            "receipt": "Receipt",
            "quoted_fare": "Quoted fare",
            "final_fare": "Final fare",
        },
        "pt-PT": {
            "booking_confirmed": "A sua reserva está confirmada",
            "driver_assigned": "O seu motorista foi atribuído",
            "driver_on_way": "O seu motorista está a caminho",
            "driver_arrived": "O seu motorista chegou",
            "trip_started": "A sua viagem começou",
            "trip_completed": "A sua viagem terminou",
            "booking_cancelled": "A sua reserva foi cancelada",
            "track_live": "Acompanhe o seu motorista em direto",
            "link_expired": "Esta ligação de acompanhamento expirou",
            "rate_trip": "Avalie a sua viagem",
            "receipt": "Recibo",
            "quoted_fare": "Preço estimado",
            "final_fare": "Preço final",
        },
    },
    "chauffeur": {
        "en": {
            "new_assignment": "New job assigned",
            "accept": "Accept",
            "start_trip": "Start trip",
            "on_the_way": "On the way",
            "arrived": "Arrived",
            "passenger_onboard": "Passenger onboard",
            "complete_trip": "Complete trip",
            "record_extras": "Record extras",
            "waiting_time": "Waiting time",
            "go_on_duty": "Go on duty",
            "go_off_duty": "Go off duty",
        },
        "pt-PT": {
            "new_assignment": "Novo serviço atribuído",
            "accept": "Aceitar",
            "start_trip": "Iniciar viagem",
            "on_the_way": "A caminho",
            "arrived": "Cheguei",
            "passenger_onboard": "Passageiro a bordo",
            "complete_trip": "Terminar viagem",
            "record_extras": "Registar extras",
            "waiting_time": "Tempo de espera",
            "go_on_duty": "Iniciar turno",
            "go_off_duty": "Terminar turno",
        },
    },
}


def catalog(surface: str, lang: str) -> tuple[dict[str, str], bool]:
    """Returns (catalog, used_fallback). Unknown surface raises; unknown
    language falls back to English and SAYS so."""
    if surface not in CATALOGS:
        raise I18nError(f"unknown surface {surface!r}")
    langs = CATALOGS[surface]
    if lang in langs:
        return langs[lang], False
    return langs["en"], True


def validate_catalogs() -> dict:
    """Structural validation used by the test-suite and at boot:
    identical key sets across languages, no empty strings."""
    problems = []
    for surface, langs in CATALOGS.items():
        key_sets = {lang: frozenset(cat) for lang, cat in langs.items()}
        base = key_sets.get("en", frozenset())
        for lang in SUPPORTED:
            if lang not in langs:
                problems.append(f"{surface}: missing language {lang}")
                continue
            if key_sets[lang] != base:
                missing = base - key_sets[lang]
                extra = key_sets[lang] - base
                problems.append(
                    f"{surface}/{lang}: key mismatch missing={sorted(missing)}"
                    f" extra={sorted(extra)}")
            for k, v in langs[lang].items():
                if not v.strip():
                    problems.append(f"{surface}/{lang}/{k}: empty translation")
    return {"ok": not problems, "problems": problems}
