"""Country reference data: one place that maps every spelling the source sends
(USA, AU, PHIL ...) to a normalised ISO alpha-2 code and a target table name."""
from __future__ import annotations

# source_code -> (iso2, display name)
_COUNTRIES = {
    "USA": ("US", "United States"), "US": ("US", "United States"),
    "IND": ("IN", "India"), "IN": ("IN", "India"),
    "PHIL": ("PH", "Philippines"), "PHL": ("PH", "Philippines"), "PH": ("PH", "Philippines"),
    "CAN": ("CA", "Canada"), "CA": ("CA", "Canada"),
    "AU": ("AU", "Australia"), "AUS": ("AU", "Australia"),
}


def normalise_country(source_code: str | None) -> str | None:
    if not source_code:
        return None
    hit = _COUNTRIES.get(source_code.strip().upper())
    return hit[0] if hit else None


def country_name(iso2: str) -> str:
    for code, name in _COUNTRIES.values():
        if code == iso2:
            return name
    raise KeyError(iso2)


def target_table(iso2: str) -> str:
    """US -> TABLE_UNITED_STATES, IN -> TABLE_INDIA (matches the brief's Table_India)."""
    return "TABLE_" + country_name(iso2).upper().replace(" ", "_")


def all_country_codes() -> list[str]:
    return sorted({c for c, _ in _COUNTRIES.values()})
