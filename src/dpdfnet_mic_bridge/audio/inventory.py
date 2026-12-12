"""One Windows device snapshot, shared by discovery, diagnostics and streaming."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib

from .. import CLI_NAME
from .stderr import silence_native_stderr
from .tags import device_tags, vb_cable_family

HOST_APIS = {
    "wasapi": "Windows WASAPI",
    "mme": "MME",
    "directsound": "Windows DirectSound",
    "wdm-ks": "Windows WDM-KS",
    "all": "all PortAudio host APIs",
}


def api_key(name: str) -> str:
    normalized = name.casefold().replace("_", "-").replace(" ", "-")
    return next((key for key in HOST_APIS if normalized.endswith(key)), normalized)


def stable_device_key(api: str, info: dict) -> str:
    # Numeric IDs can change between discovery and the worker launch.
    signature = "|".join(
        (
            api.casefold().strip(),
            info["name"].casefold().strip(),
            str(info["max_input_channels"]),
            str(info["max_output_channels"]),
            str(info["default_samplerate"]),
        )
    )
    return "portaudio:" + hashlib.sha256(signature.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Device:
    id: int
    name: str
    api: str
    inputs: int
    outputs: int
    rate: float
    key: str
    tags: frozenset[str]
    playback: str | None
    recording: str | None
    container: str

    @classmethod
    def from_info(cls, api: str, info: dict) -> Device:
        playback = vb_cable_family(info, "input")
        recording = vb_cable_family(info, "output")
        return cls(
            info["id"],
            info["name"],
            api_key(api),
            info["max_input_channels"],
            info["max_output_channels"],
            info["default_samplerate"],
            stable_device_key(api, info),
            device_tags(info["name"], playback is not None or recording is not None),
            playback,
            recording,
            info.get("container_id", "").casefold(),
        )

    @property
    def auto_input(self) -> bool:
        return (
            self.api == "wasapi"
            and self.inputs > 0
            and bool(self.tags & {"mic", "interface", "bluetooth", "headphones"})
            and not self.tags & {"virtual", "monitor", "dummy", "hdmi"}
        )

    @property
    def input_rank(self) -> tuple[int, int]:
        score = 40 * ("mic" in self.tags) + 20 * ("interface" in self.tags)
        if self.tags & {"headphones", "speakers", "bluetooth"}:
            score -= 25
        if self.inputs <= 2:
            score += 5
        if "primary sound capture driver" in self.name.casefold():
            score -= 30
        return -score, self.id


class AudioInventory:
    def __init__(self, devices: list[Device], hostapi_names: list[str], session=None):
        # Keep the PortAudio session alive from enumeration through stream open.
        self.session = session
        self.devices = devices
        self.apis = {api_key(name) for name in hostapi_names}
        self.wasapi = [d for d in devices if d.api == "wasapi"]
        self.renders = [d for d in self.wasapi if d.playback is not None]
        self.pairs: dict[int, str] = {}
        for render in self.renders:
            peers = [d for d in self.renders if d.playback == render.playback]
            captures = [d for d in self.wasapi if d.recording == render.playback]
            # A conflicting native identity must never fall back to a name match.
            if render.container and any(d.container for d in captures):
                peers = [d for d in peers if d.container == render.container]
                captures = [d for d in captures if d.container == render.container]
            if len(peers) == len(captures) == 1:
                self.pairs[render.id] = captures[0].name

    def pinned(self, device_id: int, role: str) -> Device:
        for device in self.devices:
            if device.id == device_id:
                if device.api != "wasapi":
                    raise ValueError(
                        f"Choose a WASAPI {role} device. ID {device_id} uses {device.api}."
                    )
                return device
        raise ValueError(
            f"{role.title()} device ID {device_id} is not available. Run `{CLI_NAME} devices` for current IDs."
        )


def query_audio_inventory() -> AudioInventory:
    from .. import _native_audio

    try:
        with silence_native_stderr():
            snapshot = _native_audio.query_audio_inventory()
    except Exception as exc:
        raise RuntimeError(
            "Could not query audio devices. Check Windows sound settings and VB-CABLE.\n"
            f"Details: {exc}"
        ) from exc
    apis = snapshot["hostapi_names"]
    return AudioInventory(
        [Device.from_info(apis[item["hostapi"]], item) for item in snapshot["devices"]],
        apis,
        snapshot["session"],
    )
