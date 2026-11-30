"""[담당 D] Groq API 래퍼 (Gemini 사용량을 아끼고, 바닥났을 때 대신 쓰기).

- 음성 받아쓰기: Whisper (무료 등급: 시간당 2시간 분량, 하루 8시간 분량, 파일 25MB까지)
- 글 정리·대화: gpt-oss 등 (무료 등급: 분당 약 8천 토큰이라 긴 글은 잘라서 보낸다)
API는 OpenAI와 같은 형식이라 별도 패키지 없이 httpx로 부른다.
"""
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Iterator

import httpx

BASE = "https://api.groq.com/openai/v1"

# 무료 등급 한 번에 보낼 수 있는 글 양(토큰 한도 8천에서 답할 자리를 남긴 값, 한국어 기준 대략)
MAX_INPUT_CHARS = 6000


def api_key() -> str:
    # 배포 서버에서 변수 이름을 GROQ_API_KEY 대신 groq / GROQ 로 넣어도 읽는다
    for name in ("GROQ_API_KEY", "groq", "GROQ"):
        if os.getenv(name, "").strip():
            return os.getenv(name).strip()
    return ""


def enabled() -> bool:
    return bool(api_key())


class GroqError(RuntimeError):
    pass


class GroqClient:
    def __init__(self, log: Callable[[str], None] = print):
        if not enabled():
            raise GroqError("GROQ_API_KEY가 설정되지 않았어요.")
        self.log = log
        self.models = [m.strip() for m in os.getenv(
            "GROQ_MODEL", "openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b").split(",") if m.strip()]
        self.whisper = os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3")
        self.http = httpx.Client(base_url=BASE, timeout=httpx.Timeout(300, connect=20),
                                 headers={"Authorization": f"Bearer {api_key()}"})
        self._lock = threading.Lock()

    # ---------- 음성 받아쓰기 ----------
    def transcribe(self, audio: str | Path, language: str = "ko") -> list[tuple[float, float, str]]:
        """[(시작초, 끝초, 문장)] 을 돌려준다. 파일은 25MB 이하여야 한다(speech_file 로 줄여서 보낸다)."""
        path = Path(audio)
        self.log(f"  Groq 받아쓰기 중: {path.name} ({path.stat().st_size / 1048576:.1f}MB)")
        for attempt in range(4):
            with path.open("rb") as f:
                r = self.http.post("/audio/transcriptions", files={"file": (path.name, f)}, data={
                    "model": self.whisper, "language": language, "temperature": "0",
                    "response_format": "verbose_json", "timestamp_granularities[]": "segment",
                    "prompt": "대학 강의 녹음입니다. 교수님이 시험, 과제, 공지를 말합니다."})
            if r.status_code == 429 and attempt < 3:
                wait = _retry_after(r, 20)
                if wait > 120:  # 시간당 한도를 다 쓴 경우: 오래 기다리지 않고 다른 방법으로
                    raise GroqError(f"Groq 받아쓰기 한도 초과 ({wait:.0f}초 후 가능)")
                self.log(f"  Groq 받아쓰기 한도 → {wait:.0f}초 후 다시 시도")
                time.sleep(wait)
                continue
            if r.status_code >= 400:
                raise GroqError(f"Groq 받아쓰기 실패 {r.status_code}: {r.text[:300]}")
            break
        segs = []
        for s in r.json().get("segments") or []:
            text = (s.get("text") or "").strip()
            if text and s.get("no_speech_prob", 0) < 0.8:
                segs.append((float(s["start"]), float(s["end"]), text))
        return segs

    # ---------- 글 정리·대화 ----------
    def _body(self, model: str, messages: list[dict], stream: bool) -> dict:
        body = {"model": model, "messages": messages, "temperature": 0.3, "stream": stream,
                "max_completion_tokens": 2048}
        if "gpt-oss" in model:
            body["reasoning_effort"] = "low"   # 생각 토큰도 한도에 포함되므로 짧게
        return body

    def complete(self, messages: list[dict]) -> str:
        last = None
        for model in self.models:
            for attempt in range(4):
                with self._lock:  # 분당 토큰 한도가 작아서 한 번에 하나씩 보낸다
                    r = self.http.post("/chat/completions", json=self._body(model, messages, False))
                if r.status_code == 429 and attempt < 3:
                    wait = _retry_after(r, 15)
                    if wait > 90:
                        break
                    self.log(f"  Groq 한도 → {wait:.0f}초 후 다시 시도 ({model})")
                    time.sleep(wait)
                    continue
                break
            if r.status_code < 400:
                return (r.json()["choices"][0]["message"].get("content") or "").strip()
            last = f"{r.status_code}: {r.text[:200]}"
            self.log(f"  Groq {model} 실패 → 다른 모델로 ({last})")
        raise GroqError(f"Groq 응답 실패 ({last})")

    def stream(self, messages: list[dict]) -> Iterator[str]:
        last = None
        for model in self.models:
            with self.http.stream("POST", "/chat/completions", json=self._body(model, messages, True)) as r:
                if r.status_code >= 400:
                    r.read()
                    last = f"{r.status_code}: {r.text[:200]}"
                    self.log(f"  Groq {model} 대화 실패 → 다른 모델로 ({last})")
                    continue
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    delta = json.loads(data)["choices"][0].get("delta") or {}
                    if delta.get("content"):
                        yield delta["content"]
                return
        raise GroqError(f"Groq 대화 실패 ({last})")


def _retry_after(r: httpx.Response, default: float) -> float:
    """429 응답에서 기다릴 시간을 읽는다 (retry-after 헤더 또는 'try again in 1m2.5s')."""
    try:
        return float(r.headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", r.text)
    if m:
        h, mi, s = (float(x) if x else 0 for x in m.groups())
        return h * 3600 + mi * 60 + s + 1
    return default


def to_lines(segs: list[tuple[float, float, str]], offset: float, fmt_time,
             span: float = 25.0) -> list[tuple[float, str]]:
    """Whisper 문장 조각을 20~30초 단위 한 줄로 묶는다. [(전체 기준 초, '[mm:ss] 🗣 ...')]"""
    lines, cur, start = [], [], None
    for a, b, text in segs:
        if start is None:
            start = a
        cur.append(text)
        if b - start >= span:
            lines.append((start + offset, f"[{fmt_time(start + offset)}] 🗣 {' '.join(cur)}"))
            cur, start = [], None
    if cur:
        lines.append((start + offset, f"[{fmt_time(start + offset)}] 🗣 {' '.join(cur)}"))
    return lines


def split_text(text: str, limit: int = MAX_INPUT_CHARS) -> list[str]:
    """긴 기록을 줄 단위로 limit 글자 이하 묶음으로 자른다."""
    parts, cur = [], ""
    for line in text.splitlines():
        if len(cur) + len(line) + 1 > limit and cur:
            parts.append(cur)
            cur = ""
        cur += line[:limit] + "\n"
    if cur.strip():
        parts.append(cur)
    return parts
