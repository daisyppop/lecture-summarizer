"""[담당 A] 전체 처리 흐름.

입력 종류별로 가장 빠른 길을 고른다.
  - 짧고 작은 영상     → 영상을 그대로 Gemini에 보내 한 번에 정리 (화면+소리 모두 활용)
  - 브라우저가 줄인 결과 → 소리(AAC) + 바뀐 화면 캡처 이미지로 정리
  - 큰 원본 영상       → 서버에서 소리만 복사 추출(재인코딩 없음) + 키프레임만 디코딩해 화면 캡처
                         → 위와 같은 '소리 + 화면' 방식으로 정리
  - 긴 강의            → 소리를 구간으로 나눠(재인코딩 없음) 동시에 분석한 뒤 합침
  - PDF만             → 강의자료만으로 정리
"""
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import prompts
from .config import Settings, get_settings
from .gemini import GeminiClient
from .media import (audio_mime, extract_audio_fast, extract_keyframes, fmt_time,
                    get_duration, split_audio)
from .slides import SlideFrame

ProgressFn = Callable[[float, str], None]


@dataclass
class Result:
    summary_md: str
    summary_path: Path
    zip_path: Path
    slides: list[SlideFrame] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    notes: str = ""            # 시간대별 상세 메모 (대화할 때 근거로 씀)
    pdf_summary: str = ""


def run(video_path: Optional[str] = None, pdf_path: Optional[str] = None,
        audio_path: Optional[str] = None,
        frames: Optional[list[tuple[float, str]]] = None,
        mode: str = "auto", title: str = "강의 정리", request: str = "",
        api_key: Optional[str] = None,
        settings: Optional[Settings] = None,
        progress: Optional[ProgressFn] = None,
        on_log: Optional[Callable[[str], None]] = None) -> Result:
    """
    video_path: 원본 영상 / audio_path + frames: 브라우저가 줄인 소리와 [(초, 이미지경로)] 화면 캡처
    mode: auto(기본) / video(짧은 영상을 통째로 보내기를 강제) / audio(항상 소리+화면 방식)
    request: 사용자 추가 요청, api_key: 사용자 본인 키(없으면 .env 키)
    """
    if not (video_path or pdf_path or audio_path):
        raise ValueError("영상, 소리, PDF 중 하나는 있어야 합니다.")

    s = settings or get_settings()
    if api_key:
        s.api_key = api_key.strip()
    out = Path(s.output_dir) / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)

    logs: list[str] = []

    def log(msg: str) -> None:
        logs.append(msg)
        print(msg, flush=True)
        if on_log:
            on_log(msg)

    def step(frac: float, msg: str) -> None:
        log(msg)
        if progress:
            progress(frac, msg)

    gem = GeminiClient(s, log)
    slides: list[SlideFrame] = [SlideFrame(t, Path(p)) for t, p in sorted(frames or [])]
    pdf_summary = ""
    ctx = dict(title=title, request=request.strip() or "(없음)")

    try:
        if pdf_path:
            step(0.05, "PDF 분석 중...")
            pdf_summary = gem.generate([gem.upload(pdf_path), prompts.PDF_PROMPT])
            (out / "pdf_summary.md").write_text(pdf_summary, encoding="utf-8")
        ctx["pdf_summary"] = pdf_summary or "(없음)"

        final, notes = None, ""
        if audio_path:
            final, notes = _analyze_sound(gem, Path(audio_path), slides, ctx, s, out, step, log)

        elif video_path:
            video = Path(video_path)
            duration = get_duration(video)
            size_mb = video.stat().st_size / 1048576
            small = duration <= s.direct_max_minutes * 60 and size_mb <= s.direct_max_mb
            if mode != "audio" and (small or mode == "video"):
                step(0.2, f"영상({fmt_time(duration)}, {size_mb:.0f}MB)을 통째로 분석 중...")
                try:
                    f = gem.upload(video)
                    with ThreadPoolExecutor(max_workers=3) as pool:
                        fut_sum = pool.submit(gem.generate, [f, prompts.SINGLE_PROMPT.format(
                            media_desc=prompts.MEDIA_DESC["video"], **ctx)], True)
                        fut_ann = pool.submit(_find_announcements, gem, [f], 0.0, log)
                        fut_notes = pool.submit(_detail_notes, gem, [f], 0.0, duration, "video", ctx, log)
                        final = _with_announcements(fut_sum.result(), fut_ann.result())
                        notes = fut_notes.result()
                except Exception as e:
                    log(f"  영상 그대로 분석 실패({e}) → 소리+화면 방식으로 전환")
            if final is None:
                step(0.2, f"영상({fmt_time(duration)}, {size_mb:.0f}MB)에서 소리·화면 추출 중...")
                audio = extract_audio_fast(video, out / "audio")
                log(f"  소리 {audio.stat().st_size / 1048576:.1f}MB")
                step_sec = min(20.0, max(3.0, duration / 400))
                slides = extract_keyframes(video, out / "slides", step_sec)
                log(f"  화면 캡처 {len(slides)}장")
                final, notes = _analyze_sound(gem, audio, slides, ctx, s, out, step, log)

        else:  # PDF만
            step(0.6, "강의자료로 정리본 작성 중...")
            final = gem.generate([prompts.FINAL_PROMPT.format(
                notes="(영상 없음 - 강의자료만으로 정리)", announcements="(없음)", **ctx)])
    finally:
        gem.cleanup()

    res = _save(final, slides, out, logs, step)
    res.notes, res.pdf_summary = notes, pdf_summary
    return res


def _frame_parts(gem: GeminiClient, slides: list[SlideFrame], limit: int) -> list:
    """화면 캡처를 '[mm:ss] 화면' 설명과 이미지 쌍으로 만든다. 너무 많으면 골고루 줄인다."""
    if len(slides) > limit:
        slides = [slides[round(i * (len(slides) - 1) / (limit - 1))] for i in range(limit)]
    parts = []
    for sl in slides:
        parts += [f"[{fmt_time(sl.time)}] 화면", gem.image_part(sl.path)]
    return parts


def _analyze_sound(gem: GeminiClient, audio: Path, slides: list[SlideFrame], ctx: dict,
                   s: Settings, out: Path, step, log) -> str:
    """소리 + 화면 캡처로 정리. 길면 구간으로 나눠 동시에 분석한 뒤 합친다."""
    duration = get_duration(audio)
    kind = "compressed" if slides else "audio"
    chunk_sec = s.chunk_minutes * 60

    if duration <= chunk_sec * 1.25:  # 한 번에 정리 (요청 1번이라 가장 빠름)
        step(0.4, f"강의 {fmt_time(duration)} 분량을 한 번에 정리 중... (화면 {len(slides)}장)")
        prompt = prompts.SINGLE_PROMPT.format(media_desc=prompts.MEDIA_DESC[kind], **ctx)
        frame_parts = _frame_parts(gem, slides, s.max_frames_per_request)
        with ThreadPoolExecutor(max_workers=3) as pool:  # 요약 · 공지·시험·과제 찾기 · 상세 메모를 동시에
            fut_sum = pool.submit(_ask_with_sound, gem, audio, 0.0, frame_parts, prompt, s, out, log)
            fut_ann = pool.submit(_find_announcements, gem, [_upload_sound(gem, audio), *frame_parts], 0.0, log)
            fut_notes = pool.submit(_detail_notes, gem, [_upload_sound(gem, audio), *frame_parts],
                                    0.0, duration, kind, ctx, log)
            return _with_announcements(fut_sum.result(), fut_ann.result()), fut_notes.result()

    chunks = split_audio(audio, out / "audio_chunks", chunk_sec)
    step(0.3, f"강의 {fmt_time(duration)} → {len(chunks)}개 구간으로 나눠 동시에 분석 중...")

    def analyze(ch) -> str:
        in_range = [sl for sl in slides if ch.start <= sl.time < ch.end]
        prompt = prompts.CHUNK_PROMPT.format(
            start=fmt_time(ch.start), end=fmt_time(ch.end),
            media_desc=prompts.MEDIA_DESC["compressed" if in_range else "audio"],
            pdf_summary=ctx["pdf_summary"])
        head = f"## 구간 {ch.index + 1} ({fmt_time(ch.start)}~{fmt_time(ch.end)})\n\n"
        frame_parts = _frame_parts(gem, in_range, s.max_frames_per_request)
        try:
            note = _ask_with_sound(gem, ch.path, ch.start, frame_parts, prompt, s, out, log)
        except Exception as e:  # 한 구간이 실패해도 나머지로 정리본을 만든다
            log(f"  구간 {ch.index + 1}/{len(chunks)} 분석 실패: {e}")
            return None, head + "(이 구간은 분석하지 못했어요)", []
        ann = _find_announcements(gem, [_upload_sound(gem, ch.path), *frame_parts], ch.start, log)
        log(f"  구간 {ch.index + 1}/{len(chunks)} 완료 ({fmt_time(ch.start)}~{fmt_time(ch.end)})")
        return True, head + note, ann

    with ThreadPoolExecutor(max_workers=max(1, s.parallel_requests)) as pool:
        results = list(pool.map(analyze, chunks))
    if not any(ok for ok, _, _ in results):
        raise RuntimeError("모든 구간 분석에 실패했어요. 잠시 후 다시 시도해 주세요.")
    notes = [n for _, n, _ in results]
    announcements = [line for _, _, ann in results for line in ann]
    for i, n in enumerate(notes):
        (out / f"note_{i:02d}.md").write_text(n, encoding="utf-8")

    step(0.9, "구간별 메모를 합쳐 최종 정리본 작성 중...")
    final = gem.generate([prompts.FINAL_PROMPT.format(
        notes="\n\n".join(notes), announcements="\n".join(announcements) or "(없음)", **ctx)])
    return _with_announcements(final, announcements), "\n\n".join(notes)


def _upload_sound(gem: GeminiClient, audio: Path):
    """같은 소리 파일을 여러 요청에서 쓰도록 한 번만 올린다(GeminiClient가 기억해 둔다)."""
    return gem.upload(audio, mime_type=audio_mime(audio))


TIME_RE = re.compile(r"^\s*[-*]\s*\[(\d{1,2}:\d{2}(?::\d{2})?)\]")


def _seconds(stamp: str) -> int:
    parts = [int(x) for x in stamp.split(":")]
    return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]


def _find_announcements(gem: GeminiClient, media: list, offset: float, log) -> list[str]:
    """교수가 실제로 말한 시험·과제·공지·강조 발언만 찾는다. 실패해도 정리본은 만든다."""
    try:
        text = gem.generate([*media, prompts.ANNOUNCE_PROMPT.format(offset=fmt_time(offset))])
    except Exception as e:
        log(f"  공지·시험·과제 찾기 실패: {e}")
        return []
    lines = [ln.strip() for ln in text.splitlines() if TIME_RE.match(ln)]
    log(f"  수업 중 공지·시험·과제 발언 {len(lines)}개 찾음")
    return lines


def _detail_notes(gem: GeminiClient, media: list, start: float, end: float, kind: str,
                  ctx: dict, log) -> str:
    """대화할 때 근거로 쓸 시간대별 상세 메모. 실패해도 정리본은 만든다."""
    try:
        return gem.generate([*media, prompts.CHUNK_PROMPT.format(
            start=fmt_time(start), end=fmt_time(end), media_desc=prompts.MEDIA_DESC[kind],
            pdf_summary=ctx["pdf_summary"])])
    except Exception as e:
        log(f"  상세 메모 만들기 실패: {e}")
        return ""


def _with_announcements(final: str, lines: list[str]) -> str:
    """정리본 제목 바로 아래에 '수업 중 공지 · 시험 · 과제' 섹션을 넣는다(시간순, 중복 제거)."""
    seen, items = set(), []
    for ln in sorted(lines, key=lambda x: _seconds(TIME_RE.match(x).group(1))):
        key = re.sub(r"\s+", "", ln)
        if key not in seen:
            seen.add(key)
            items.append(ln)
    body = "\n".join(items) if items else "- 강의 음성에서 시험·과제·공지 관련 발언을 찾지 못했어요."
    section = f"## 📌 수업 중 공지 · 시험 · 과제\n> 교수님이 실제로 말한 내용만 모았어요. [시각]은 강의 영상 기준이에요.\n\n{body}\n"
    m = re.search(r"^# .*$", final, flags=re.M)
    if not m:
        return section + "\n" + final
    return final[:m.end()] + "\n\n" + section + final[m.end():]


def _ask_with_sound(gem: GeminiClient, audio: Path, offset: float, frame_parts: list,
                    prompt: str, s: Settings, out: Path, log) -> str:
    """소리 파일을 Gemini에 보내 정리한다. 실패하면(설정이 켜져 있을 때) Huggingface Whisper로
    받아쓴 텍스트를 대신 보낸다."""
    try:
        return gem.generate([_upload_sound(gem, audio), *frame_parts, prompt])
    except Exception as e:
        if not s.enable_transcript:
            raise
        log(f"  소리 분석 실패({e}) → Whisper 받아쓰기로 대신 분석")
        from .media import extract_audio
        from .transcribe import transcribe
        wav = extract_audio(audio, out / "audio" / f"{audio.stem}_{int(offset)}.wav", wav=True)
        text = transcribe(wav, s.whisper_model, offset=offset)
        return gem.generate([*frame_parts, prompt + "\n\n[소리를 받아쓴 텍스트]\n" + text])


def _save(final: str, slides: list[SlideFrame], out: Path, logs: list[str], step) -> Result:
    slide_dir = out / "slides"
    slide_dir.mkdir(exist_ok=True)
    for sl in slides:  # 브라우저에서 올라온 캡처도 결과 폴더로 모은다
        if sl.path.parent != slide_dir and sl.path.exists():
            dst = slide_dir / sl.path.name
            shutil.copy(sl.path, dst)
            sl.path = dst

    appendix = ""
    if slides:
        appendix = "\n\n---\n## 부록: 감지된 화면\n\n" + "\n".join(
            f"- [{fmt_time(sl.time)}] ![{sl.path.name}](slides/{sl.path.name})" for sl in slides)
    summary_path = out / "summary.md"
    summary_path.write_text(final + appendix, encoding="utf-8")
    for d in ("audio", "audio_chunks"):  # 소리 파일은 용량만 차지하므로 삭제
        shutil.rmtree(out / d, ignore_errors=True)
    zip_path = Path(shutil.make_archive(str(out), "zip", out))
    step(1.0, f"완료: {summary_path}")
    return Result(final, summary_path, zip_path, slides, logs)
