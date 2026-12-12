"""Live microphone bridge runtime."""

import numpy as np


def sanitize(block: np.ndarray):
    np.nan_to_num(block, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    np.clip(block, -1.0, 1.0, out=block)
