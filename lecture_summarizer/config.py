"""환경설정: .env 파일의 값을 읽어 Settings 객체로 제공한다."""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Settings:
    api_key: str
    model: str                  # 쉼표로 여러 개 적으면 앞에서부터 차례로 시도
    request_timeout: float      # Gemini 요청 1건 최대 대기(초)
    chunk_minutes: float        # 긴 영상을 자를 단위(분)
    direct_max_minutes: float   # 이 길이 이하면 영상을 자르지 않고 통째로 보냄
    direct_max_mb: float        # 이 용량 이하일 때만 통째로 보냄
    request_interval: float     # Gemini 요청 사이 최소 대기(초) - 무료 등급 분당 한도 대응
    max_retries: int            # 429/5xx 오류 시 재시도 횟수
    whisper_model: str          # Huggingface Whisper 모델 이름
    max_slides_per_chunk: int   # 음성/받아쓰기 모드에서 함께 보낼 슬라이드 이미지 수
    output_dir: str
    enable_transcript: bool     # Whisper 받아쓰기 사용 여부 (무료 서버처럼 메모리가 작으면 끔)
    slide_detection: str        # always: 처음에 전체 감지 / fallback: 음성·받아쓰기로 넘어갈 때만 해당 구간 감지


def get_settings() -> Settings:
    return Settings(
        api_key=os.getenv("GEMINI_API_KEY", ""),
        model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash,gemini-3.5-flash-lite"),
        request_timeout=float(os.getenv("GEMINI_TIMEOUT_SEC", "240")),
        chunk_minutes=float(os.getenv("CHUNK_MINUTES", "15")),
        direct_max_minutes=float(os.getenv("DIRECT_MAX_MINUTES", "20")),
        direct_max_mb=float(os.getenv("DIRECT_MAX_MB", "300")),
        request_interval=float(os.getenv("REQUEST_INTERVAL_SEC", "10")),
        max_retries=int(os.getenv("MAX_RETRIES", "5")),
        whisper_model=os.getenv("WHISPER_MODEL", "openai/whisper-small"),
        max_slides_per_chunk=int(os.getenv("MAX_SLIDES_PER_CHUNK", "8")),
        output_dir=os.getenv("OUTPUT_DIR", "outputs"),
        enable_transcript=os.getenv("ENABLE_TRANSCRIPT", "1") == "1",
        slide_detection=os.getenv("SLIDE_DETECTION", "always"),
    )
