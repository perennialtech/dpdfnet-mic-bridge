"""Verify the application and platform-specific audio files in the bridge wheel."""

from pathlib import Path
import sys
from zipfile import ZipFile


def main():
    wheels = list(Path(sys.argv[1] if len(sys.argv) > 1 else "dist").glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError("Expected exactly one release wheel")
    with ZipFile(wheels[0]) as wheel:
        names = wheel.namelist()
        if "dpdfnet_mic_bridge/__main__.py" not in names:
            raise RuntimeError("Bridge wheel is missing the application")
        native = [n for n in names if n.startswith("dpdfnet_mic_bridge/_native_audio.")]
        if sys.platform == "win32":
            if not any(n.endswith(".pyd") for n in native):
                raise RuntimeError("Windows wheel is missing the audio extension")
        elif native or "dpdfnet_mic_bridge/audio/pulse.py" not in names:
            raise RuntimeError("Linux wheel must use only the PulseAudio transport")
    print(f"Wheel contents verified: {wheels[0].name}")


if __name__ == "__main__":
    main()
