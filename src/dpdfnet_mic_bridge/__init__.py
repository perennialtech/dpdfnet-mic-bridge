"""dpdfnet-mic-bridge loads audio libraries only when needed."""

import os
from pathlib import Path
import sys

APP_NAME = "dpdfnet-mic-bridge"
CLI_NAME = (
    f"{APP_NAME}-cli.exe"
    if sys.platform == "win32" and getattr(sys, "frozen", False)
    else APP_NAME
)

_dll_directories = []
if sys.platform == "win32" and not getattr(sys, "frozen", False):
    portaudio = os.environ.get("PORTAUDIO_DLL")
    if portaudio and hasattr(os, "add_dll_directory"):
        _dll_directories.append(
            os.add_dll_directory(str(Path(portaudio).resolve().parent))
        )


def main(argv=None):
    from .app import main as entrypoint

    return entrypoint(argv)


__all__ = ["main"]
