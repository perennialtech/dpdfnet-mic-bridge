"""DPDFNet model registry and sample-rate policy."""

from __future__ import annotations

SAMPLE_RATE = 48000
DEFAULT_MODEL = "dpdfnet8_48khz_hr"
MODELS = ("dpdfnet2_48khz_hr", DEFAULT_MODEL)


def load_enhancer(model: str = DEFAULT_MODEL, *, verbose: bool = False):
    if model not in MODELS:
        raise ValueError(
            f"Unsupported model '{model}'. Supported models: {', '.join(MODELS)}"
        )
    from dpdfnet_native.stream import StreamEnhancer

    enhancer = StreamEnhancer(model=model)
    if verbose:
        print(
            f"Native DPDFNet model {model} runs at {enhancer.sample_rate} Hz "
            f"with {enhancer.hop_size} samples per hop."
        )
    return enhancer
