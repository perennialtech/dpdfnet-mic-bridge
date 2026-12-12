"""Automatic WASAPI callback block sizes."""

from collections.abc import Iterator

INITIAL_BLOCK_MS = 20
MAX_AUTO_BLOCK_MS = 100
AUTO_GROWTH_MS = 10


def iter_auto_block_sizes(*, sample_rate: int) -> Iterator[tuple[int, float]]:
    for ms in range(INITIAL_BLOCK_MS, MAX_AUTO_BLOCK_MS + 1, AUTO_GROWTH_MS):
        frames = max(1, round(sample_rate * ms / 1000))
        yield frames, frames * 1000 / sample_rate
