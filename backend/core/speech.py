"""Turns a voice note into text: Whisper large v3, hosted by NVIDIA (same NVIDIA_API_KEY as the AI model).

Understands Hindi, English and a mix. Hindi comes back in Devanagari.
ffmpeg converts the recording first, so any format works (webm, ogg/opus, m4a, mp3, wav).
"""

import array
import os
import shutil
import subprocess
import sys

SERVER = "grpc.nvcf.nvidia.com:443"
FUNCTION_ID = "b702f636-f60c-4a3d-a6f4-f3568c13bd7d"  # whisper-large-v3 on build.nvidia.com
RATE = 16000
MAX_SECONDS = 120
SILENCE = 500  # loudest sample (of 32,768) below this = nobody spoke


class SpeechError(Exception):
    """The voice note could not be turned into text. The message is fit to show on screen."""


def engine() -> str:
    """Name shown on the page, or 'off' if something is missing."""
    ready = os.environ.get("NVIDIA_API_KEY") and shutil.which("ffmpeg")
    return "Whisper large v3 (NVIDIA)" if ready else "off"


def _samples(path: str) -> bytes:
    """The recording as 16 kHz mono 16-bit sound."""
    try:
        done = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-i", path,
             "-t", str(MAX_SECONDS + 1), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"],
            capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise SpeechError("The voice note took too long to open.") from None
    if done.returncode or not done.stdout:
        raise SpeechError("The voice note could not be opened.")
    return done.stdout


def _check(sound: bytes) -> None:
    if len(sound) > MAX_SECONDS * RATE * 2:
        raise SpeechError(f"The voice note is longer than {MAX_SECONDS // 60} minutes.")
    # Whisper invents words when nobody speaks, so silence must never reach it.
    samples = array.array("h", sound[:len(sound) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    if max(max(samples), -min(samples)) < SILENCE:
        raise SpeechError("The voice note is silent. Check the microphone.")


def _recognize(sound: bytes) -> str:
    import riva.client

    auth = riva.client.Auth(None, True, SERVER, [
        ["function-id", FUNCTION_ID], ["authorization", f"Bearer {os.environ['NVIDIA_API_KEY'].strip()}"]])
    try:
        config = riva.client.RecognitionConfig(
            language_code="multi", max_alternatives=1, enable_automatic_punctuation=True,
            sample_rate_hertz=RATE, audio_channel_count=1, encoding=riva.client.AudioEncoding.LINEAR_PCM)
        answer = riva.client.ASRService(auth).offline_recognize(sound, config, future=True).result(timeout=60)
    finally:
        auth.channel.close()
    return " ".join(r.alternatives[0].transcript.strip() for r in answer.results if r.alternatives).strip()


def transcribe(path: str) -> str:
    if engine() == "off":
        raise SpeechError("Voice notes need NVIDIA_API_KEY in .env and ffmpeg on this computer.")
    sound = _samples(path)
    _check(sound)
    try:
        text = _recognize(sound)
    except Exception as e:  # network, rate limit, wrong key...
        print(f"speech-to-text failed: {type(e).__name__}: {e}", file=sys.stderr)
        raise SpeechError("Speech-to-text did not answer. Please try again.") from e
    if not text:
        raise SpeechError("No words were heard in the voice note.")
    return text
