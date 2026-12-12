"""Write paired clean and noisy speech to build/audio-e2e for check_audio_reference.py.

LibriSpeech SLR12 (https://www.openslr.org/12/), CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/), excerpts via librosa:
libri1, 5703-47212-0000, The Ashiel Mystery read by Garth Comira
libri3, 198-209-0000, Sense and Sensibility read by Heather Barnett
libri2, 3436-172162-0000, The Age of Chivalry read by Anders Lankford
"""

from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
import soxr

root = Path("build/audio-e2e")
root.mkdir(exist_ok=True, parents=True)


def reading(key, seconds):
    audio, rate = sf.read(librosa.ex(key))
    clip = soxr.resample(audio, rate, 48000)[: seconds * 48000]
    return clip / np.sqrt(np.mean(clip**2))


def write_pair(name, clean, speech, noise):
    mix = speech + noise
    gain = 0.85 / np.max(np.abs(mix))
    sf.write(root / name, gain * mix, 48000, subtype="PCM_16")
    sf.write(root / clean, gain * speech, 48000, subtype="PCM_16")


speech = np.zeros(16 * 48000)
speech[48000 : 7 * 48000] = reading("libri1", 6)
speech[9 * 48000 : 15 * 48000] = reading("libri3", 6)
t = np.arange(speech.size) / 48000
noise = np.random.default_rng(20261212).standard_normal(len(t)) + 0.7 * np.sin(
    2 * np.pi * 120 * t
)
noise *= 10 ** (-5 / 20) / np.sqrt(np.mean(noise**2))
write_pair("noisy.wav", "clean.wav", speech, noise)

speech = np.pad(reading("libri2", 12), (48000, 48000))
t = np.arange(speech.size) / 48000
noise = np.random.default_rng(886).standard_normal(len(t)) * (
    0.6 + 0.35 * np.sin(2 * np.pi * 0.42 * t)
)
noise += 0.4 * np.sin(2 * np.pi * (240 * t + 40 * np.sin(t)))
noise /= np.sqrt(np.mean(noise**2))
write_pair("heldout.wav", "heldout-clean.wav", speech, noise)
