"""[담당 D] 분석한 강의 자료를 근거로 질문에 답하기."""
import re
from typing import Iterator

from . import groq, prompts
from .config import get_settings
from .gemini import GeminiClient

MAX_CONTEXT_CHARS = 400_000  # 강의 여러 개를 올려도 요청이 너무 커지지 않게 (약 50시간 분량 기록)


IMG_MD = re.compile(r"\n?\s*!\[[^\]]*\]\([^)]*\)")


def build_context(lectures: list[dict]) -> str:
    """세션에서 분석한 강의들(최근 것 우선)을 하나의 근거 자료로 합친다."""
    parts, size = [], 0
    for lec in reversed(lectures):
        block = (f"## 강의: {lec['title']}\n\n"
                 f"### 정리본 (맨 위 '교수님이 짚어준 것' 포함)\n{IMG_MD.sub('', lec['summary'])}\n\n"
                 f"### 시간순 수업 기록 (🖥 화면에 있던 글·수식·코드·그림을 옮긴 것 + 🗣 교수 발언)\n{lec.get('notes') or '(영상 없음)'}\n\n"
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
    context = build_context(lectures) if lectures else (
        "(아직 올린 강의가 없다. 강의 내용을 묻는 질문이면 영상이나 PDF를 먼저 올려 달라고 짧게 안내하고, "
        "그 밖의 질문에는 평소처럼 답해라.)")
    system = prompts.CHAT_SYSTEM.format(context=context)
    started = False
    try:
        for piece in gem.stream([prompt], system=system):
            started = True
            yield piece
        return
    except Exception as e:
        if started or not groq.enabled():
            raise
        print(f"Gemini 대화 실패({e}) → Groq로 답함", flush=True)
    # Groq은 한 번에 받을 수 있는 글이 짧아서, 질문과 관련된 부분만 골라 보낸다
    system = prompts.CHAT_SYSTEM.format(context=focused_context(question, lectures) if lectures else context)
    convo_short = "\n".join(convo[-4:])[-1200:]
    msg = ("[이전 대화]\n" + convo_short + "\n\n" if convo_short else "") + f"[질문]\n{question}"
    yield from groq.GroqClient(log=lambda m: print(m, flush=True)).stream(
        [{"role": "system", "content": system}, {"role": "user", "content": msg}])


STAMP = re.compile(r"^\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]")


def _line_sec(line: str):
    m = STAMP.match(line)
    if not m:
        return None
    a, b, c = m.groups()
    return int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)


def _asked_times(q: str) -> list[int]:
    """질문에 나온 시각들(초). '10분', '10분 30초', '12:30', '1시간 5분' 등."""
    times = [int(a) * 60 + int(b) for a, b in re.findall(r"(\d{1,3}):(\d{2})", q)]
    for h, m, sec in re.findall(r"(?:(\d+)\s*시간\s*)?(\d+)\s*분(?:\s*(\d+)\s*초)?", q):
        times.append(int(h or 0) * 3600 + int(m) * 60 + int(sec or 0))
    return sorted(times)


def focused_context(question: str, lectures: list[dict], budget: int = 3800) -> str:
    """질문과 관련된 수업 기록·페이지만 골라 짧은 근거 자료를 만든다."""
    lec = lectures[-1]
    lines = [ln for ln in (lec.get("notes") or "").splitlines() if ln.strip()]
    picked: list[str] = []
    times = _asked_times(question)
    if times and lines:  # 시간을 물으면 그 구간
        a, b = (times[0], times[-1]) if len(times) > 1 else (times[0] - 60, times[0] + 150)
        picked = [ln for ln in lines if (t := _line_sec(ln)) is not None and a - 30 <= t <= b]
    pages = [int(n) for n in re.findall(r"(?:p\.?\s*|페이지\s*)(\d+)|(\d+)\s*(?:페이지|쪽)", question) for n in n if n]
    page_text = ""
    if pages and lec.get("pdf_pages"):
        for n in pages[:3]:
            m = re.search(rf"### p\.{n}\n(.*?)(?=\n### p\.|\Z)", lec["pdf_pages"], flags=re.S)
            if m:
                page_text += f"### p.{n}\n{m.group(1)[:1200]}\n"
    if not picked and lines:  # 낱말이 겹치는 줄과 그 앞뒤
        words = {w for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", question)}
        scored = sorted(range(len(lines)), key=lambda i: -sum(w in lines[i] for w in words))
        keep = set()
        for i in scored[:8]:
            if sum(w in lines[i] for w in words):
                keep.update({i - 1, i, i + 1})
        picked = [lines[i] for i in sorted(keep) if 0 <= i < len(lines)]
    summary = IMG_MD.sub("", re.sub(r"\n## 부록.*", "", lec["summary"], flags=re.S))
    parts = [f"## 강의: {lec['title']}", "### 정리본", summary[:1800]]
    if page_text:
        parts += ["### 강의자료 해당 페이지", page_text]
    if picked:
        parts += ["### 수업 기록 중 관련 부분", "\n".join(picked)]
    return "\n".join(parts)[:budget]
