"""[담당 A] 전체 처리 흐름.

PDF 요약 → 화면 전환 감지 → 영상 분할 → 구간별 분석(영상→음성→받아쓰기 순으로 대체) → 최종 취합
"""
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import prompts
from .config import Settings, get_settings
from .gemini import GeminiClient
from .media import Chunk, extract_audio, fmt_time, get_duration, split_video
from .slides import SlideFrame, detect_slides
from .transcribe import transcribe

# auto: 영상으로 먼저 시도하고, 실패하면 음성 → 받아쓰기 순으로 내려간다.
MODE_ORDER = {
    "auto": ["video", "audio", "transcript"],
    "video": ["video"],
    "audio": ["audio"],
    "transcript": ["transcript"],
}

ProgressFn = Callable[[float, str], None]


@dataclass
class Result:
    summary_md: str
    summary_path: Path
    zip_path: Path
    slides: list[SlideFrame] = field(default_factory=list)
    log: list[str] = field(default_factory=list)


def run(video_path: Optional[str] = None, pdf_path: Optional[str] = None,
        mode: str = "auto", title: str = "강의 정리", request: str = "",
        api_key: Optional[str] = None,
        settings: Optional[Settings] = None,
        progress: Optional[ProgressFn] = None,
        on_log: Optional[Callable[[str], None]] = None) -> Result:
    """request: 사용자의 추가 요청(예: '시험 대비 위주로'), api_key: 사용자 본인 키(없으면 .env 키)"""
    if not video_path and not pdf_path:
        raise ValueError("영상이나 PDF 중 하나는 있어야 합니다.")
    if mode not in MODE_ORDER:
        raise ValueError(f"mode는 {list(MODE_ORDER)} 중 하나여야 합니다.")

    s = settings or get_settings()
    if mode == "transcript" and not s.enable_transcript:
        raise ValueError("이 서버에서는 받아쓰기(Whisper) 방식을 사용할 수 없습니다.")
    if api_key:
        s.api_key = api_key.strip()
    out = Path(s.output_dir) / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)

    logs: list[str] = []

    def log(msg: str) -> None:
        logs.append(msg)
        print(msg)
        if on_log:
            on_log(msg)

    def step(frac: float, msg: str) -> None:
        log(msg)
        if progress:
            progress(frac, msg)

    gem = GeminiClient(s, log)
    slides: list[SlideFrame] = []
    notes: list[str] = []
    pdf_summary = ""

    try:
        # 1) PDF 요약
        if pdf_path:
            step(0.05, "PDF 분석 중...")
            pdf_file = gem.upload(pdf_path)
            pdf_summary = gem.generate([pdf_file, prompts.PDF_PROMPT])
            (out / "pdf_summary.md").write_text(pdf_summary, encoding="utf-8")

        if video_path:
            # 2) 화면 전환 감지 (OpenCV) - fallback 설정이면 필요한 구간에서만 나중에 감지
            if s.slide_detection == "always":
                step(0.15, "화면 전환(슬라이드) 감지 중...")
                slides.extend(detect_slides(video_path, out / "slides"))
                log(f"  화면 캡처 {len(slides)}장")

            # 3) 분할 여부 결정
            duration = get_duration(video_path)
            size_mb = Path(video_path).stat().st_size / 1024 / 1024
            direct = (duration <= s.direct_max_minutes * 60
                      and size_mb <= s.direct_max_mb and mode in ("auto", "video"))
            chunk_sec = duration + 1 if direct else s.chunk_minutes * 60
            step(0.25, f"영상 길이 {fmt_time(duration)}, {size_mb:.0f}MB → "
                       f"{'통째로 분석' if direct else f'{s.chunk_minutes:g}분 단위로 분할'}")
            chunks = split_video(video_path, out / "chunks", chunk_sec)

            # 4) 구간별 분석
            for ch in chunks:
                frac = 0.3 + 0.55 * ch.index / len(chunks)
                step(frac, f"구간 {ch.index + 1}/{len(chunks)} "
                           f"({fmt_time(ch.start)}~{fmt_time(ch.end)}) 분석 중...")
                used, note = _analyze_chunk(gem, ch, mode, pdf_summary, slides, s, out, log)
                header = (f"## 구간 {ch.index + 1} ({fmt_time(ch.start)}~{fmt_time(ch.end)}, "
                          f"{used} 방식)\n\n")
                (out / f"note_{ch.index:02d}.md").write_text(header + note, encoding="utf-8")
                notes.append(header + note)

        # 5) 최종 취합
        step(0.9, "최종 정리본 작성 중...")
        final = gem.generate([prompts.FINAL_PROMPT.format(
            title=title,
            request=request.strip() or "(없음)",
            pdf_summary=pdf_summary or "(없음)",
            notes="\n\n".join(notes) or "(영상 없음 - 강의자료만으로 정리)",
        )])
    finally:
        gem.cleanup()

    appendix = ""
    if slides:
        appendix = "\n\n---\n## 부록: 감지된 화면\n\n" + "\n".join(
            f"- [{fmt_time(sl.time)}] ![{sl.path.name}](slides/{sl.path.name})" for sl in slides)

    summary_path = out / "summary.md"
    summary_path.write_text(final + appendix, encoding="utf-8")
    shutil.rmtree(out / "chunks", ignore_errors=True)   # 잘린 영상은 용량만 차지하므로 삭제
    shutil.rmtree(out / "audio", ignore_errors=True)
    zip_path = Path(shutil.make_archive(str(out), "zip", out))
    step(1.0, f"완료: {summary_path}")

    return Result(final, summary_path, zip_path, slides, logs)


def _analyze_chunk(gem: GeminiClient, ch: Chunk, mode: str, pdf_summary: str,
                   slides: list[SlideFrame], s: Settings, out: Path,
                   log: Callable[[str], None]) -> tuple[str, str]:
    """mode 순서대로 시도하고, 성공한 방식과 결과를 돌려준다."""
    last_error: Exception | None = None
    order = [m for m in MODE_ORDER[mode] if m != "transcript" or s.enable_transcript]
    for m in order:
        try:
            return m, _analyze(gem, ch, m, pdf_summary, slides, s, out)
        except Exception as e:  # 한도 초과, 업로드 실패 등 → 다음 방식으로
            last_error = e
            log(f"  {m} 방식 실패: {e}")
    raise RuntimeError(f"구간 {ch.index + 1} 분석 실패: {last_error}")


def _analyze(gem: GeminiClient, ch: Chunk, method: str, pdf_summary: str,
             slides: list[SlideFrame], s: Settings, out: Path) -> str:
    in_chunk = [sl for sl in slides if ch.start <= sl.time < ch.end]
    if method != "video" and not in_chunk and s.slide_detection == "fallback":
        # 음성만 보낼 때는 화면 정보를 살리기 위해 이 구간만 화면 전환을 감지한다.
        in_chunk = detect_slides(ch.path, out / "slides", offset=ch.start)
        slides.extend(in_chunk)
    prompt = prompts.CHUNK_PROMPT.format(
        start=fmt_time(ch.start), end=fmt_time(ch.end),
        media_note=prompts.MEDIA_NOTES[method],
        pdf_summary=pdf_summary or "(없음)",
        slide_times=", ".join(fmt_time(sl.time) for sl in in_chunk) or "(없음)",
    )

    # 음성/받아쓰기 모드에서는 화면 캡처를 골고루 뽑아 함께 보낸다.
    images = []
    if method != "video" and in_chunk:
        n = s.max_slides_per_chunk
        picked = in_chunk if len(in_chunk) <= n else [
            in_chunk[round(i * (len(in_chunk) - 1) / (n - 1))] for i in range(n)]
        images = [gem.image_part(sl.path) for sl in picked]

    if method == "video":
        f = gem.upload(ch.path)
        return gem.generate([f, prompt], low_res_media=True)

    if method == "audio":
        mp3 = extract_audio(ch.path, out / "audio" / f"chunk_{ch.index:02d}.mp3")
        f = gem.upload(mp3)
        return gem.generate([f, *images, prompt])

    # transcript: Whisper로 받아쓴 텍스트만 보낸다.
    wav = extract_audio(ch.path, out / "audio" / f"chunk_{ch.index:02d}.wav", wav=True)
    text = transcribe(wav, s.whisper_model, offset=ch.start)
    (out / f"transcript_{ch.index:02d}.txt").write_text(text, encoding="utf-8")
    return gem.generate([*images, prompt + "\n\n[받아쓰기]\n" + text])
