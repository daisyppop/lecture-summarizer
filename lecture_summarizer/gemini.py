"""[담당 D] Gemini API 호출 래퍼.

무료 등급은 분당 요청 수, 분당 토큰 수, 일일 요청 수 한도가 있다
(정확한 수치는 Google AI Studio에서 확인). 그래서
  1) 요청 사이에 최소 간격을 두고
  2) 429(한도 초과)/5xx 오류는 점점 길게 기다리며 재시도한다.
"""
import time
from pathlib import Path
from typing import Callable

from google import genai
from google.genai import errors, types

from .config import Settings

RETRYABLE = {429, 500, 502, 503, 504}


class GeminiClient:
    def __init__(self, settings: Settings, log: Callable[[str], None] = print):
        if not settings.api_key:
            raise RuntimeError(".env 파일에 GEMINI_API_KEY를 넣어주세요. (.env.example 참고)")
        # 응답이 없을 때 무한정 기다리지 않도록 요청 타임아웃(3분)을 건다.
        self.client = genai.Client(api_key=settings.api_key,
                                   http_options=types.HttpOptions(timeout=180_000))
        self.s = settings
        self.log = log
        self._last_request = 0.0
        self._uploaded: list[str] = []

    def _throttle(self) -> None:
        wait = self.s.request_interval - (time.time() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.time()

    def upload(self, path: str | Path):
        """Files API로 업로드하고 처리(PROCESSING)가 끝날 때까지 기다린다."""
        self.log(f"  파일 업로드 중: {Path(path).name}")
        f = self.client.files.upload(file=str(path))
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

    def generate(self, contents: list, low_res_media: bool = False) -> str:
        """low_res_media=True면 영상 프레임을 저해상도로 처리해 토큰을 아낀다."""
        config = None
        if low_res_media:
            config = types.GenerateContentConfig(
                media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW)

        delay = 15
        for attempt in range(1, self.s.max_retries + 1):
            self._throttle()
            self.log(f"  Gemini 응답 기다리는 중 ({self.s.model})")
            try:
                resp = self.client.models.generate_content(
                    model=self.s.model, contents=contents, config=config)
                return resp.text or ""
            except errors.APIError as e:
                if e.code in RETRYABLE and attempt < self.s.max_retries:
                    self.log(f"  Gemini 오류 {e.code} → {delay}초 후 재시도 ({attempt}/{self.s.max_retries})")
                    time.sleep(delay)
                    delay = min(delay * 2, 120)
                    continue
                raise
            except Exception as e:  # 네트워크 타임아웃 등
                if attempt < self.s.max_retries and "timeout" in type(e).__name__.lower():
                    self.log(f"  응답 시간 초과 → {delay}초 후 재시도 ({attempt}/{self.s.max_retries})")
                    time.sleep(delay)
                    delay = min(delay * 2, 120)
                    continue
                raise
        raise RuntimeError("재시도 횟수를 초과했습니다.")

    def cleanup(self) -> None:
        """업로드한 파일을 Gemini 서버에서 지운다."""
        for name in self._uploaded:
            try:
                self.client.files.delete(name=name)
            except Exception:
                pass
        self._uploaded.clear()
