"""[담당 D] Gemini API 호출 래퍼.

무료 등급은 분당 요청 수, 분당 토큰 수, 일일 요청 수 한도가 있다
(정확한 수치는 Google AI Studio에서 확인). 그래서
  1) 요청 사이에 최소 간격을 두고
  2) 429(한도 초과)/5xx 오류는 점점 길게 기다리며 재시도한다.
"""
import hashlib
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from google import genai
from google.genai import errors, types

from .config import Settings

RETRYABLE = {429, 500, 502, 503, 504}

# 하루 사용량을 다 쓴 모델은 한동안 건너뛴다 (서버 전체 공유). {모델: 다시 써볼 시각}
_EXHAUSTED: dict[str, float] = {}
EXHAUSTED_FOR = 3600


SEED = int(os.getenv("GEMINI_SEED", "7"))  # 같은 입력이면 최대한 같은 답이 나오게 고정


def _config(low_res_media: bool = False, think: str | None = None, system: str | None = None):
    """요청 설정. 온도는 Gemini 3 권장대로 기본값을 두고, 대신 생각 단계와 시드로 정확도·일관성을 올린다."""
    kw = {"seed": SEED}
    if low_res_media:
        kw["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_LOW
    if think:
        kw["thinking_config"] = types.ThinkingConfig(thinking_level=think)
    if system:
        kw["system_instruction"] = system
    return types.GenerateContentConfig(**kw)


class QuotaExhausted(RuntimeError):
    """Gemini 사용량(하루 한도)을 모두 써서 지금은 쓸 수 없음 → Groq로 대신한다."""


def _is_daily_quota(e: Exception) -> bool:
    msg = str(e)
    return "PerDay" in msg or "per day" in msg.lower() or "daily" in msg.lower()


def _blocked_for(e: Exception) -> float:
    """하루 한도 오류에 적힌 '다시 시도까지 남은 시간'(retryDelay)을 읽는다. 없으면 1시간."""
    m = re.search(r"retryDelay'?\"?:\s*'?\"?(\d+)s", str(e))
    return float(m.group(1)) + 60 if m else EXHAUSTED_FOR


def available_models(models: list[str]) -> list[str]:
    now = time.time()
    return [m for m in models if _EXHAUSTED.get(m, 0) < now]


def ascii_copy(path: str | Path) -> Path:
    """Gemini 업로드는 파일 이름을 요청 헤더에 넣는데, 헤더는 영문만 허용한다.
    한글 등 영문이 아닌 이름이면 같은 폴더에 영문 이름으로 연결(복사)해서 그 경로를 쓴다."""
    p = Path(path)
    if p.name.isascii():
        return p
    suffix = p.suffix if p.suffix.isascii() else ""
    safe = p.with_name(f"upload_{hashlib.md5(p.name.encode()).hexdigest()[:10]}{suffix}")
    if not safe.exists():
        try:
            os.link(p, safe)  # 같은 디스크면 복사 없이 바로 연결
        except OSError:
            shutil.copy(p, safe)
    return safe


class GeminiClient:
    def __init__(self, settings: Settings, log: Callable[[str], None] = print):
        if not settings.api_key:
            raise RuntimeError(".env 파일에 GEMINI_API_KEY를 넣어주세요. (.env.example 참고)")
        # 응답이 없을 때 무한정 기다리지 않도록 요청 타임아웃을 건다.
        self.client = genai.Client(api_key=settings.api_key,
                                   http_options=types.HttpOptions(timeout=int(settings.request_timeout * 1000)))
        # 여러 모델을 순서대로 시도한다. 무료 등급은 모델마다 혼잡도가 달라서
        # 한 모델이 바쁘거나(503) 응답이 없으면 바로 다음 모델로 넘어간다.
        self.models = [m.strip() for m in settings.model.split(",") if m.strip()]
        self.smart = [m.strip() for m in getattr(settings, "smart_model", "").split(",") if m.strip()] or self.models
        self.submit = [m.strip() for m in getattr(settings, "submit_model", "").split(",") if m.strip()] or self.smart
        self.s = settings
        self.log = log
        self._last_request = 0.0
        self._lock = threading.Lock()  # 여러 구간을 동시에 보낼 때 요청 간격을 지키기 위해
        self._upload_lock = threading.Lock()
        self._file_locks: dict[str, threading.Lock] = {}
        self._files: dict[str, object] = {}
        self._uploaded: list[str] = []

    def _throttle(self) -> None:
        with self._lock:
            wait = self.s.request_interval - (time.time() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.time()

    def upload(self, path: str | Path, mime_type: str | None = None):
        """Files API로 업로드하고 처리(PROCESSING)가 끝날 때까지 기다린다.
        같은 파일은 한 번만 올리고 기억해 둔 것을 다시 쓴다(여러 요청이 동시에 불러도 안전)."""
        key = str(Path(path).resolve())
        with self._upload_lock:
            lock = self._file_locks.setdefault(key, threading.Lock())
        with lock:
            if key not in self._files:
                self._files[key] = self._upload_once(path, mime_type)
            return self._files[key]

    def _upload_once(self, path: str | Path, mime_type: str | None = None):
        self.log(f"  파일 업로드 중: {Path(path).name} ({Path(path).stat().st_size / 1048576:.1f}MB)")
        config = types.UploadFileConfig(mime_type=mime_type) if mime_type else None
        f = self.client.files.upload(file=str(ascii_copy(path)), config=config)
        waited = 0
        while f.state and f.state.name == "PROCESSING":
            if waited >= 600:
                raise RuntimeError("Gemini 파일 처리가 10분 넘게 끝나지 않았습니다.")
            time.sleep(5)
            waited += 5
            f = self.client.files.get(name=f.name)
        if f.state and f.state.name == "FAILED":
            raise RuntimeError(f"Gemini 파일 처리 실패: {path}")
        self._uploaded.append(f.name)
        return f

    @staticmethod
    def image_part(path: str | Path) -> types.Part:
        return types.Part.from_bytes(data=Path(path).read_bytes(), mime_type="image/jpeg")

    def generate(self, contents: list, low_res_media: bool = False, models: list[str] | None = None,
                 think: str | None = None) -> str:
        """low_res_media=True면 영상 프레임을 저해상도로 처리해 토큰을 아낀다.
        models: 이 요청만 다른 모델 순서로 시도할 때(예: 정교한 판단은 더 좋은 모델 먼저).
        think: "low"/"medium"/"high" — 정확해야 하는 일(시험·과제 찾기, 정리, 대화)은 생각을 더 하게 한다.
               (기본 lite 모델은 생각을 거의 안 해서 답이 매번 조금씩 달라지고 놓치는 게 생긴다)"""
        order = models or self.models
        config = _config(low_res_media=low_res_media, think=think)

        delay = 15
        last_error: Exception | None = None
        for attempt in range(1, self.s.max_retries + 1):
            models = available_models(order)
            if not models:
                raise QuotaExhausted("Gemini 오늘 사용량을 모두 썼어요.")
            for model in models:
                self._throttle()
                self.log(f"  Gemini 응답 기다리는 중 ({model})")
                try:
                    try:
                        resp = self.client.models.generate_content(model=model, contents=contents, config=config)
                    except errors.APIError as e:
                        if e.code != 400 or not think:
                            raise
                        # 이 모델이 생각 단계 설정을 받지 않으면 설정 없이 한 번 더
                        resp = self.client.models.generate_content(
                            model=model, contents=contents, config=_config(low_res_media=low_res_media))
                    return resp.text or ""
                except errors.APIError as e:
                    if e.code == 429 and _is_daily_quota(e):
                        _EXHAUSTED[model] = time.time() + _blocked_for(e)
                        self.log(f"  {model} 오늘 사용량 소진 → 건너뜀")
                        last_error = e
                        continue
                    if e.code not in RETRYABLE and e.code != 404:
                        raise
                    self.log(f"  {model} 사용 불가({e.code}) → 다른 모델로 시도")
                    last_error = e
                except Exception as e:  # 네트워크 타임아웃 등
                    if "timeout" not in type(e).__name__.lower() and "timeout" not in str(e).lower():
                        raise
                    self.log(f"  {model} 응답 시간 초과 → 다른 모델로 시도")
                    last_error = e
            if not available_models(order):
                raise QuotaExhausted(f"Gemini 오늘 사용량을 모두 썼어요. ({last_error})")
            if attempt < self.s.max_retries:
                self.log(f"  모든 모델이 바빠요 → {delay}초 후 다시 시도 ({attempt}/{self.s.max_retries})")
                time.sleep(delay)
                delay = min(delay * 2, 120)
        raise RuntimeError(f"Gemini가 지금 너무 바빠요. 잠시 후 다시 시도해 주세요. ({last_error})")

    def stream(self, contents: list, system: str | None = None, think: str | None = "medium"):
        """답을 조금씩 받아서 흘려보낸다(대화용, 더 똑똑한 모델 먼저). 모델이 바쁘면 다음 모델로 넘어간다."""
        config = _config(system=system, think=think)
        last_error: Exception | None = None
        models = available_models(self.smart)
        if not models:
            raise QuotaExhausted("Gemini 오늘 사용량을 모두 썼어요.")
        for model in models:
            self._throttle()
            started = False
            try:
                for chunk in self.client.models.generate_content_stream(
                        model=model, contents=contents, config=config):
                    if chunk.text:
                        started = True
                        yield chunk.text
                return
            except Exception as e:
                if started:  # 이미 답을 보내기 시작했으면 그대로 끝낸다
                    raise
                if isinstance(e, errors.APIError) and e.code == 429 and _is_daily_quota(e):
                    _EXHAUSTED[model] = time.time() + _blocked_for(e)
                if isinstance(e, errors.APIError) and e.code == 400 and config.thinking_config:
                    config = _config(system=system)  # 생각 단계 설정을 못 받는 모델이면 빼고 다음 모델로
                last_error = e
                self.log(f"  {model} 대화 실패 → 다른 모델로 시도 ({e})")
        if not available_models(self.smart):
            raise QuotaExhausted(f"Gemini 오늘 사용량을 모두 썼어요. ({last_error})")
        raise RuntimeError(f"지금 답을 만들 수 없어요. 잠시 후 다시 물어봐 주세요. ({last_error})")

    def cleanup(self) -> None:
        """업로드한 파일을 Gemini 서버에서 지운다."""
        for name in self._uploaded:
            try:
                self.client.files.delete(name=name)
            except Exception:
                pass
        self._uploaded.clear()
