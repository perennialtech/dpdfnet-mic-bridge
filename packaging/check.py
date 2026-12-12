"""Run the same source checks locally and in CI from the repository root."""

import os
import subprocess
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
paths = ("src", "tests", "packaging", "evals")
for args in (
    ("-m", "pytest", "-q"),
    ("-c", "import dpdfnet_mic_bridge; import dpdfnet_mic_bridge.app"),
    ("-m", "dpdfnet_mic_bridge", "--help"),
    ("-m", "dpdfnet_mic_bridge", "_desktop-model-test"),
    ("-m", "ruff", "check", *paths),
    ("-m", "black", "--check", *paths),
):
    subprocess.run([sys.executable, *args], check=True)
