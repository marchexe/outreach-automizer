from __future__ import annotations


REGION_ALIASES = {
    "americas": "America",
    "america": "America",
    "asia": "Asia",
    "europe": "Europe",
}

COUNTRY_TO_REGION = {
    "Armenia": "Asia",
    "China": "Asia",
    "Japan": "Asia",
    "South Korea": "Asia",
    "Sweden": "Europe",
    "Switzerland": "Europe",
    "United Kingdom": "Europe",
    "United States": "America",
}


def get_region(country: object) -> str:
    return COUNTRY_TO_REGION.get(str(country or "").strip(), "")


def normalize_region(region: object) -> str:
    value = str(region or "").strip()
    return REGION_ALIASES.get(value.casefold(), value)
