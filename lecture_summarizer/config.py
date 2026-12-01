"""환경설정: .env 파일의 값을 읽어 Settings 객체로 제공한다."""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Settings:
    api_key: str
    model: str                  # 쉼표로 여러 개 적으면 앞에서부터 차례로 시도 (화면 설명 등 양이 많은 일)
    smart_model: str            # 대화·시험과제 찾기·정리본 (요청이 많아서 무료 한도가 넉넉한 모델)
    submit_model: str           # 제출 파일(가장 중요, 강의당 1번) — 하루 한도가 작아도 더 똑똑한 모델 먼저
    request_timeout: float      # Gemini 요청 1건 최대 대기(초)
    chunk_minutes: float        # 긴 강의의 소리를 자를 단위(분). 이보다 짧으면 한 번에 정리
    direct_max_minutes: float   # 이 길이 이하 영상은 줄이지 않고 통째로 보냄
    direct_max_mb: float        # 이 용량 이하일 때만 통째로 보냄
    request_interval: float     # Gemini 요청 사이 최소 대기(초) - 무료 등급 분당 한도 대응
    max_retries: int            # 429/5xx 오류 시 재시도 횟수
    whisper_model: str          # Huggingface Whisper 모델 이름
    max_frames_per_request: int # 요청 1번에 함께 보낼 화면 캡처 최대 수
    parallel_requests: int      # 긴 강의 구간을 동시에 분석할 개수
    output_dir: str
    enable_transcript: bool     # Gemini가 소리를 못 받을 때 Whisper 받아쓰기로 대신할지 (메모리 큰 서버만)


def get_settings() -> Settings:
    return Settings(
        api_key=os.getenv("GEMINI_API_KEY", ""),
        # gemini-3.8-flash는 무료로 쓸 수 있지만 늘 붐벼서(503, 4분 멈춤 후 504) 기본 목록에서 뺐다
        model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        smart_model=os.getenv("GEMINI_SMART_MODEL", "gemini-3.5-flash-lite"),
        # gemini-3.6-flash는 무료 등급 하루 20번이라 제출 파일에만 쓴다(다 쓰면 자동으로 lite)
        submit_model=os.getenv("GEMINI_SUBMIT_MODEL", "gemini-3.6-flash,gemini-3.5-flash-lite"),
        request_timeout=float(os.getenv("GEMINI_TIMEOUT_SEC", "240")),
        chunk_minutes=float(os.getenv("CHUNK_MINUTES", "15")),
        direct_max_minutes=float(os.getenv("DIRECT_MAX_MINUTES", "10")),
        direct_max_mb=float(os.getenv("DIRECT_MAX_MB", "150")),
        request_interval=float(os.getenv("REQUEST_INTERVAL_SEC", "1")),
        max_retries=int(os.getenv("MAX_RETRIES", "5")),
        whisper_model=os.getenv("WHISPER_MODEL", "openai/whisper-small"),
        max_frames_per_request=int(os.getenv("MAX_FRAMES_PER_REQUEST", "80")),
        parallel_requests=int(os.getenv("PARALLEL_REQUESTS", "6")),
        output_dir=os.getenv("OUTPUT_DIR", "outputs"),
        enable_transcript=os.getenv("ENABLE_TRANSCRIPT", "1") == "1",
    )
