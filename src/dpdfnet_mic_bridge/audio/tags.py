"""Device-name tagging heuristics."""

from __future__ import annotations

import re

_CABLE_ENDPOINT = re.compile(r"\bcable(?:-([a-d]))?\s+(input|output)\b", re.I)
_CABLE_DRIVER = re.compile(r"\bcable(?:-|\s+)([a-d])\b", re.I)
_KSNODETYPE_SPEAKER = "dff21ce1-f70f-11d0-b917-00a0c9223196"


def vb_cable_family(device: dict, direction: str) -> str | None:
    # VB-Audio labels these from the cable's perspective.
    channels = "max_output_channels" if direction == "input" else "max_input_channels"
    if not device[channels]:
        return None
    match = _CABLE_ENDPOINT.search(device["name"])
    name_family = (
        (match.group(1) or "").casefold()
        if match is not None and match.group(2).casefold() == direction
        else None
    )

    # The bundled VB-CABLE exposes two playback pins in the same container.
    # Its standard pin can appear as "Speakers" in the Windows UI. Only use
    # the speaker subtype with the exact hardware ID from the vendor INF.
    if device.get("matching_device_id", "").casefold() == "vbaudiovacwdm":
        if name_family not in (None, ""):
            return None
        if direction == "output":
            return ""
        subtype = device.get("jack_subtype", "").strip("{}").casefold()
        if not subtype:
            return name_family
        return "" if subtype == _KSNODETYPE_SPEAKER else None

    # Older inventories and other cable families can expose driver metadata
    # in the description instead.
    description = device.get("device_description", "").casefold()
    manufacturer = device.get("manufacturer", "").casefold()
    driver_is_cable = (
        "vb-audio" in manufacturer or "vb-audio" in description
    ) and "cable" in description
    if not driver_is_cable:
        return name_family
    family = _CABLE_DRIVER.search(description)
    driver_family = family.group(1).casefold() if family else ""
    # Device display names can be changed independently on Windows. Never
    # override positively identified driver families with a conflicting name.
    if name_family is not None and name_family != driver_family:
        return None
    return driver_family


def device_tags(name: str, cable: bool) -> frozenset[str]:
    text = name.casefold()
    tags = set()
    if cable or any(
        word in text
        for word in (
            "vb-audio",
            "vb-cable",
            "null sink",
            "virtual sink",
            "virtual source",
            "loopback",
            "dpdfnet",
        )
    ):
        tags.add("virtual")
    if "microphone" in text or " mic" in text or text.startswith("mic "):
        tags.add("mic")
    for tag, words in (
        ("monitor", ("monitor of", ".monitor")),
        ("dummy", ("speech-dispatcher", "dummy")),
        ("hdmi", ("hdmi", "displayport")),
        ("interface", ("audio codec", "analog stereo", "usb")),
        ("bluetooth", ("airpods", "bluetooth")),
        ("headphones", ("headphones", "headset")),
        ("speakers", ("speaker",)),
    ):
        if any(word in text for word in words):
            tags.add(tag)
    return frozenset(tags)
