"""Exercise real model inference in a frozen executable, with a hang deadline."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    command = [str(args.executable.resolve()), "_desktop-model-test"]
    # Hold the write end open throughout inference, as QProcess does. Closing
    # stdin on launch would hide Windows startup hangs in the control reader.
    reader = writer = None
    if sys.platform == "win32":
        command.append("--control-pipe")
        reader, writer = os.pipe()
    try:
        result = subprocess.run(
            command,
            stdin=reader,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"Frozen model initialization or inference hung for 90 seconds: "
            f"{args.executable}\nOutput before timeout: {exc.stdout!r}\n"
            f"Errors before timeout: {exc.stderr!r}"
        ) from exc
    finally:
        if reader is not None:
            os.close(reader)
            os.close(writer)
    print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="")
    if result.returncode != 0:
        raise RuntimeError(f"Frozen model smoke test failed: exit {result.returncode}")
    if "Bundled model inference passed." not in result.stdout:
        raise RuntimeError("Frozen model smoke test did not execute inference")


if __name__ == "__main__":
    main()
