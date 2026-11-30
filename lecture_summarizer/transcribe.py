"""[담당 C] Huggingface Whisper로 음성을 텍스트로 받아쓴다.

Gemini 한도에 걸리거나 음성 파일도 보내기 어려울 때의 최후 수단.
받아쓴 텍스트만 보내면 토큰이 가장 적게 든다.
"""
from functools import lru_cache
from pathlib import Path

from .media import fmt_time


@lru_cache(maxsize=2)
def _get_pipeline(model_name: str):
    import torch
    from transformers import pipeline

    device = 0 if torch.cuda.is_available() else -1
    return pipeline("automatic-speech-recognition", model=model_name,
                    device=device, chunk_length_s=30)


def transcribe(wav_path: str | Path, model_name: str, language: str = "korean",
               offset: float = 0.0) -> str:
    """16kHz wav를 받아 '[mm:ss] 문장' 형식의 텍스트를 돌려준다.
    offset을 더해 전체 강의 기준 시각으로 표시한다."""
    import soundfile as sf

    audio, sr = sf.read(str(wav_path), dtype="float32")
    asr = _get_pipeline(model_name)
    out = asr({"raw": audio, "sampling_rate": sr}, return_timestamps=True,
              generate_kwargs={"language": language, "task": "transcribe"})

    lines = []
    for c in out.get("chunks", []):
        start = (c.get("timestamp") or (0, 0))[0] or 0
        lines.append(f"[{fmt_time(start + offset)}] {c['text'].strip()}")
    return "\n".join(lines) if lines else out.get("text", "")
