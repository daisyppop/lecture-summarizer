"""공개 배포용 사용량 제한.

로그인 없이 누구나 쓰는 대신, Gemini 무료 한도를 한 사람이 다 쓰지 못하게
1인(IP)당 하루 횟수, 사이트 전체 하루 횟수를 센다.
기록은 메모리에만 두므로 서버가 재시작되면 초기화된다(무료 서버 특성상 충분).
"""
import os
import threading
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))

PER_USER_DAILY = int(os.getenv("PER_USER_DAILY_LIMIT", "3"))
GLOBAL_DAILY = int(os.getenv("GLOBAL_DAILY_LIMIT", "30"))
MAX_VIDEO_MINUTES = float(os.getenv("MAX_VIDEO_MINUTES", "300"))
CHAT_DAILY = int(os.getenv("CHAT_DAILY_LIMIT", "40"))  # 1인당 하루 질문 수
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "1024"))  # 브라우저에서 못 줄인 원본을 올릴 때의 한도

_lock = threading.Lock()
_day = ""
_per_user: dict[str, int] = {}
_chat: dict[str, int] = {}
_total = 0


def _reset_if_new_day() -> None:
    global _day, _per_user, _chat, _total
    today = datetime.now(KST).strftime("%Y-%m-%d")
    if today != _day:
        _day, _per_user, _chat, _total = today, {}, {}, 0


def client_id(request) -> str:
    """배포 서버(프록시) 뒤에서도 실제 접속자 IP를 얻는다."""
    if request is None:
        return "local"
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return getattr(request.client, "host", None) or "unknown"


def try_acquire(user: str) -> str | None:
    """사용 가능하면 1회 차감하고 None, 불가능하면 안내 문구를 돌려준다."""
    global _total
    with _lock:
        _reset_if_new_day()
        if _total >= GLOBAL_DAILY:
            return "오늘 사이트 전체 사용량이 다 찼어요. 내일(자정 이후) 다시 이용해 주세요."
        if _per_user.get(user, 0) >= PER_USER_DAILY:
            return f"한 사람당 하루 {PER_USER_DAILY}번까지 정리할 수 있어요. 내일 다시 이용해 주세요."
        _per_user[user] = _per_user.get(user, 0) + 1
        _total += 1
        return None


def release(user: str) -> None:
    """서버 쪽 오류로 실패했을 때는 횟수를 돌려준다."""
    global _total
    with _lock:
        if _per_user.get(user, 0) > 0:
            _per_user[user] -= 1
            _total = max(_total - 1, 0)


def try_chat(user: str) -> str | None:
    """질문 1회 차감. 한도를 넘으면 안내 문구."""
    with _lock:
        _reset_if_new_day()
        if _chat.get(user, 0) >= CHAT_DAILY:
            return f"오늘 질문은 {CHAT_DAILY}번까지예요. 내일 다시 물어봐 주세요."
        _chat[user] = _chat.get(user, 0) + 1
        return None
