"""[담당 B] 오늘 제출할 실습·과제 파일(txt) 만들기 — 이 프로젝트의 최종 결과물.

강의를 분석한 결과(교수님이 짚어준 실습·과제, 수업 기록의 교수 발언과 화면 코드, 강의자료)를 근거로
교수님이 '제출하라'고 한 것만, 말한 조건(무엇을 바꾸고 무엇은 빼고, 이름 규칙 등)을 그대로 지켜서
바로 제출할 수 있는 파일을 만든다. 학생이 확인할 점은 파일과 따로 알려준다.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import prompts

STAMP_RE = re.compile(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]")
TASK_RE = re.compile(r"^\s*-\s*(?:\*\*)?\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*(?:\*\*)?\s*(과제|실습)\b")
CUE_RE = re.compile(r"제출|실습|과제|바꿔|바꾸|해\s*보세요|해보세요|작성|만들어\s*보|짜\s*보|이니셜|이름을|객체\s*이름|"
                    r"오늘\s*내|오늘\s*제출|올리세요|업로드|사이버\s*캠퍼스|마감|까지")
INITIAL_RE = re.compile(r"이니셜\s*[:은는은=]?\s*([A-Za-z][A-Za-z0-9_]{1,15})")
NAME_RE = re.compile(r"이름\s*[:은는=]?\s*([가-힣]{2,5})")
SID_RE = re.compile(r"학번\s*[:은는=]?\s*(\d{6,12})")
ASK_RE = re.compile(r"(과제|실습|제출)[^\n]{0,20}(파일|txt|만들|작성|짜\s*줘|해\s*줘|다시)|(제출\s*(할|용)?\s*(파일|코드))")


def parse_profile(text: str, base: Optional[dict] = None) -> dict:
    """글에서 이니셜·이름·학번을 찾아 기존 정보에 덧붙인다."""
    prof = dict(base or {})
    for key, rx in (("initials", INITIAL_RE), ("name", NAME_RE), ("sid", SID_RE)):
        m = rx.search(text or "")
        if m:
            prof[key] = m.group(1)
    return {k: str(v)[:20] for k, v in prof.items() if k in ("initials", "name", "sid") and v}


def wants_submission(text: str) -> bool:
    return bool(ASK_RE.search(text or ""))


def _sec(stamp: str) -> int:
    p = [int(x) for x in stamp.split(":")]
    return p[0] * 3600 + p[1] * 60 + p[2] if len(p) == 3 else p[0] * 60 + p[1]


def _evidence(record: str, centers: list[int], pad: int = 150, limit: int = 90_000) -> str:
    """실습·과제를 말한 시각 앞뒤의 수업 기록(교수 발언 + 화면 코드)을 모은다."""
    lines = [ln for ln in record.splitlines() if ln.strip()]
    times = [(_sec(m.group(1)) if (m := STAMP_RE.match(ln.strip())) else None) for ln in lines]
    centers = sorted(set(centers + [t for ln, t in zip(lines, times) if t is not None and "🗣" in ln and CUE_RE.search(ln)]))
    if not centers:
        return record[:limit]
    spans = []
    for c in centers:
        a, b = c - pad, c + pad
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    parts = ["\n".join(ln for ln, t in zip(lines, times) if t is not None and a <= t <= b) for a, b in spans]
    return "\n…\n".join(p for p in parts if p)[:limit]


def task_lines(keypoints_or_summary: str) -> list[str]:
    return [ln.strip() for ln in keypoints_or_summary.splitlines() if TASK_RE.match(ln)]


def build(gem, record: str, tasks_text: str, pages: str, profile: dict, request: str,
          out_dir: Path, title: str, log=print) -> Optional[tuple[Path, str]]:
    """제출 파일을 만들어 (파일 경로, 확인할 점)을 돌려준다. 만들 게 없으면 None."""
    centers = [_sec(m.group(1)) for ln in tasks_text.splitlines() if (m := STAMP_RE.search(ln))]
    evidence = _evidence(record, centers) if record else "(영상 없음)"
    initials = profile.get("initials") or ""
    who = (f"이니셜: {initials}" if initials else "이니셜: (모름 — 이름 규칙이 있으면 'XXX'로 두고 확인할 점에 적어라)")
    if profile.get("name"):
        who += f" / 이름: {profile['name']}"
    if profile.get("sid"):
        who += f" / 학번: {profile['sid']}"
    log("  제출할 실습·과제 파일 작성 중...")
    text = gem.generate([prompts.SUBMIT_PROMPT.format(
        tasks=tasks_text or "(1차로 찾은 목록 없음 — 근거에서 직접 찾아라)", evidence=evidence,
        pages=(pages or "(없음)")[:60_000], who=who, request=request or "(없음)")],
        think="high", models=getattr(gem, "submit", None) or getattr(gem, "smart", None))
    if "<<<FILE>>>" not in text:
        return None
    body = text.split("<<<FILE>>>", 1)[1]
    file_part, _, check = body.partition("<<<CHECK>>>")
    file_part = re.sub(r"^\s*```[a-z]*\s*\n|\n```\s*$", "", file_part.strip()).strip()
    if not file_part or file_part.startswith("(없음)"):
        return None
    safe = re.sub(r"[^\w가-힣]+", "_", title).strip("_")[:40] or "강의"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{(initials or '제출')}_{safe}_과제.txt"
    path.write_text(file_part + "\n", encoding="utf-8")
    log(f"  제출 파일 완성: {path.name}")
    return path, check.strip()


def new_dir(root: Path) -> Path:
    return root / ("submit_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
