"""PortAudio host-API normalization, filtering, and preference policy."""

from __future__ import annotations

# Display-name order intentionally defines CLI presentation order.
HOSTAPI_FILTER_DISPLAY_NAMES: dict[str, str] = {
    "wasapi": "Windows WASAPI",
    "mme": "MME",
    "directsound": "Windows DirectSound",
    "wdm-ks": "Windows WDM-KS",
    "all": "all PortAudio host APIs",
}

LIST_DEVICE_HOSTAPI_CHOICES: tuple[str, ...] = tuple(HOSTAPI_FILTER_DISPLAY_NAMES)

HOSTAPI_FILTER_ALIASES: dict[str, tuple[str, ...]] = {
    "wasapi": ("windows wasapi", "wasapi"),
    "mme": ("mme",),
    "directsound": ("windows directsound", "directsound"),
    "wdm-ks": ("windows wdm-ks", "wdm ks"),
}

HOSTAPI_PREFERENCE_SCORES: dict[str, int] = {
    "wasapi": 100,
    "wdm-ks": 80,
    "directsound": 40,
    "mme": 20,
}


def normalize_hostapi_name(name: str) -> str:
    return " ".join(name.casefold().replace("_", " ").replace("-", " ").split())


_NORMALIZED_HOSTAPI_ALIASES: dict[str, tuple[str, ...]] = {
    filter_name: tuple(normalize_hostapi_name(alias) for alias in aliases)
    for filter_name, aliases in HOSTAPI_FILTER_ALIASES.items()
}


def hostapi_filter_key_for_name(hostapi_name: str) -> str | None:
    normalized = normalize_hostapi_name(hostapi_name)
    for filter_name, aliases in _NORMALIZED_HOSTAPI_ALIASES.items():
        if any(normalized == alias or alias in normalized for alias in aliases):
            return filter_name
    return None


def available_known_hostapi_filters(hostapi_names: list[str]) -> set[str]:
    return {
        key
        for hostapi_name in hostapi_names
        if (key := hostapi_filter_key_for_name(hostapi_name)) is not None
    }


def hostapi_matches_filter(hostapi_name: str, filter_name: str) -> bool:
    if filter_name == "all":
        return True
    return hostapi_filter_key_for_name(hostapi_name) == filter_name


def resolve_list_hostapi_filter(
    requested_hostapi: str | None,
    all_apis: bool,
    hostapi_names: list[str],
) -> str:
    if all_apis:
        if requested_hostapi not in (None, "all"):
            raise ValueError("Use either --all-apis or --hostapi, not both.")
        return "all"

    if requested_hostapi is not None:
        return str(requested_hostapi)

    return (
        "wasapi"
        if "wasapi" in available_known_hostapi_filters(hostapi_names)
        else "all"
    )


def hostapi_preference_score(hostapi_name: str) -> int:
    key = hostapi_filter_key_for_name(hostapi_name)
    if key is None:
        return 0
    return HOSTAPI_PREFERENCE_SCORES.get(key, 0)
