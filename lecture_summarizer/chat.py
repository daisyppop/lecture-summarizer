"""[담당 D] 분석한 강의 자료를 근거로 질문에 답하기."""
from typing import Iterator

from . import prompts
from .config import get_settings
from .gemini import GeminiClient

MAX_CONTEXT_CHARS = 400_000  # 강의 여러 개를 올려도 요청이 너무 커지지 않게 (약 50시간 분량 기록)


def build_context(lectures: list[dict]) -> str:
    """세션에서 분석한 강의들(최근 것 우선)을 하나의 근거 자료로 합친다."""
    parts, size = [], 0
    for lec in reversed(lectures):
        block = (f"## 강의: {lec['title']}\n\n"
                 f"### 정리본 (맨 위 '교수님이 짚어준 것' 포함)\n{lec['summary']}\n\n"
                 f"### 시간순 수업 기록 (화면 + 교수 발언)\n{lec.get('notes') or '(영상 없음)'}\n\n"
                 f"### 강의자료 페이지별 원문\n{lec.get('pdf_pages') or '(없음)'}\n\n"
                 f"### 강의자료 요약\n{lec.get('pdf_summary') or '(없음)'}\n")
        if size + len(block) > MAX_CONTEXT_CHARS and parts:
            break
        parts.append(block[:MAX_CONTEXT_CHARS])
        size += len(block)
    return "\n\n---\n\n".join(reversed(parts))


def answer(question: str, history: list[dict], lectures: list[dict]) -> Iterator[str]:
    """질문에 대한 답을 조금씩 돌려준다. history: [{'role': 'user'|'assistant', 'content': str}]"""
    s = get_settings()
    s.request_interval = 0  # 대화는 바로 답한다
    gem = GeminiClient(s, log=lambda m: print(m, flush=True))
    convo = []
    for m in history[-12:]:  # 최근 대화만 이어서 기억
        if isinstance(m.get("content"), str) and m["content"].strip():
            who = "학생" if m["role"] == "user" else "조교"
            convo.append(f"{who}: {m['content'][:4000]}")
    prompt = ("[이전 대화]\n" + "\n".join(convo) + "\n\n" if convo else "") + f"[질문]\n{question}"
    system = prompts.CHAT_SYSTEM.format(context=build_context(lectures))
    yield from gem.stream([prompt], system=system)
