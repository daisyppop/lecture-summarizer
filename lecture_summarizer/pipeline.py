"""[담당 A] 전체 처리 흐름.

입력 종류별로 가장 빠른 길을 고른다.
  - 짧고 작은 영상     → 영상을 그대로 Gemini에 보내 한 번에 정리 (화면+소리 모두 활용)
  - 브라우저가 줄인 결과 → 소리(AAC) + 바뀐 화면 캡처 이미지로 정리
  - 큰 원본 영상       → 서버에서 소리만 복사 추출(재인코딩 없음) + 키프레임만 디코딩해 화면 캡처
                         → 위와 같은 '소리 + 화면' 방식으로 정리
  - 긴 강의            → 소리를 구간으로 나눠(재인코딩 없음) 동시에 분석한 뒤 합침
  - PDF만             → 강의자료만으로 정리

구간마다 두 가지를 동시에 요청한다.
  1) 수업 기록: 화면 내용 + 교수 발언을 시간순으로 거의 그대로 받아 적기 (대화할 때 근거)
  2) 교수님이 짚어준 것: 시험·과제·집중·공지 발언만 정확히 찾기 (정리본 맨 위)
그 다음 수업 기록을 바탕으로 짧은 정리본을 만든다.
"""
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import documents, groq, prompts, submission
from .config import Settings, get_settings
from .gemini import GeminiClient, QuotaExhausted
from .media import (audio_mime, extract_audio_fast, extract_keyframes, fmt_time, speech_file,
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
    notes: str = ""            # 시간순 수업 기록: 화면 + 교수 발언 (대화할 때 근거)
    pdf_summary: str = ""
    pdf_pages: str = ""        # 강의자료 페이지별 원문 (대화할 때 근거)
    frames: list = field(default_factory=list)  # [(초, 화면 이미지 경로)] 대화 답변에 그때 화면을 붙일 때
    submission: Optional[Path] = None            # 오늘 제출할 실습·과제 파일(txt)
    submission_check: str = ""                   # 학생이 확인할 점
    keypoints: list = field(default_factory=list)  # 교수님 언급 원본 줄(대화에서 제출 파일을 다시 만들 때)


def run(video_path: Optional[str] = None, pdf_path: Optional[str] = None,
        audio_path: Optional[str] = None,
        frames: Optional[list[tuple[float, str]]] = None,
        mode: str = "auto", title: str = "강의 정리", request: str = "",
        profile: Optional[dict] = None,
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
    doc = None
    if pdf_path:  # PDF뿐 아니라 pptx·docx·한글·엑셀·사진도 페이지별 내용으로 바꿔서 같은 방식으로 쓴다
        try:
            doc = documents.load(pdf_path, out / "doc")
        except Exception as e:
            if not (video_path or audio_path):
                raise ValueError(f"강의자료를 읽지 못했어요({e}). PDF로 저장해서 올려 주세요.")
            log(f"  강의자료를 읽지 못해 영상만 분석해요: {e}")
    pdf_pages = doc.pages if doc else []
    page_index = _page_index(pdf_pages)
    record, keypoints = "", []

    try:
        with ThreadPoolExecutor(max_workers=2) as bg_pool:
            # PDF 요약은 영상 분석과 동시에 진행한다 (영상 분석은 페이지 목록만 있으면 된다)
            fut_pdf = bg_pool.submit(_pdf_summary, gem, doc, log) if doc else None
            frames_future = None
            if pdf_path:
                log(f"강의자료({doc.kind}) {len(pdf_pages)}쪽 읽음" + (f" · 그림 {len(doc.images)}장" if doc.images else ""))

            segments: list[Segment] = []
            if audio_path:
                segments = _sound_segments(gem, Path(audio_path), slides, s, out, step)
            elif video_path:
                video = Path(video_path)
                duration = get_duration(video)
                size_mb = video.stat().st_size / 1048576
                small = duration <= s.direct_max_minutes * 60 and size_mb <= s.direct_max_mb
                if mode != "audio" and (small or mode == "video") and not groq.enabled():
                    step(0.15, f"영상({fmt_time(duration)}, {size_mb:.0f}MB)을 그대로 분석 중...")
                    try:
                        segments = [Segment(0, 0.0, duration, "video", file=gem.upload(video))]
                    except Exception as e:
                        log(f"  영상 그대로 올리기 실패({e}) → 소리+화면 방식으로 전환")
                if not segments:
                    step(0.15, f"영상({fmt_time(duration)}, {size_mb:.0f}MB)에서 소리 추출 중...")
                    audio = extract_audio_fast(video, out / "audio")
                    log(f"  소리 {audio.stat().st_size / 1048576:.1f}MB")
                    # 화면 추출(약한 서버에서 몇 분 걸림)을 기다리지 않고 소리 분석을 바로 시작한다
                    if slides:  # 브라우저가 이미 화면을 찍어 보냈으면 서버에서 다시 뽑지 않는다
                        log(f"  브라우저가 찍은 화면 {len(slides)}장 사용")
                    else:
                        frames_future = bg_pool.submit(_keyframes_logged, video, out / "slides",
                                                       min(20.0, max(3.0, duration / 400)), log)
                    segments = _sound_segments(gem, audio, slides, s, out, step)

            groq_notes = ""
            if segments:
                fast = None
                if groq.enabled() and all(sg.sound for sg in segments):
                    try:  # 가장 빠른 길: Groq 받아쓰기 → Gemini는 화면 묶음·교수님 언급을 한꺼번에
                        fast = _fast_groq(gem, segments, slides, frames_future, page_index, s, out, step, log)
                    except Exception as e:
                        log(f"  빠른 분석 실패({e}) → 구간별 분석으로")
                if fast:
                    record, keypoints, need_groq = fast
                else:
                    record, keypoints, need_groq = _analyze_segments(gem, segments, page_index, s, out, step, log,
                                                                     frames_future)
                if frames_future is not None:
                    slides = frames_future.result()
                if need_groq:  # Gemini 사용량이 바닥나서 교수님 언급을 못 찾은 경우
                    step(0.85, "Gemini 사용량이 부족해 Groq로 교수님 언급을 찾는 중...")
                    groq_notes, keypoints = _groq_map(record, log)
                elif record:
                    step(0.82, "시험·과제·실습을 한 번 더 꼼꼼히 확인하는 중...")
                    keypoints = _refine_keypoints(gem, record, keypoints, page_index, s, log)
            pdf_summary = fut_pdf.result() if fut_pdf else ""

        # 교수님이 제출하라고 한 실습·과제가 있으면 제출 파일을 정리본과 동시에 만든다
        tasks = [k for k in keypoints if submission.TASK_RE.match(k)]
        sub_pool = ThreadPoolExecutor(max_workers=1)
        fut_sub = None
        if tasks or (request and submission.wants_submission(request)):
            step(0.88, f"오늘 제출할 실습·과제 파일 만드는 중... ({len(tasks)}개)")
            fut_sub = sub_pool.submit(_make_submission, gem, record, tasks, pdf_pages, profile or {},
                                      request, out, title, log)
        step(0.9, "수업 기록을 바탕으로 정리본 작성 중...")
        args = dict(title=title, request=request.strip() or "(없음)", pdf_summary=pdf_summary or "(없음)",
                    keypoints="\n".join(keypoints) or "(없음)")
        try:
            final = gem.generate(think="medium", models=getattr(gem, "smart", None), contents=[prompts.FINAL_PROMPT.format(
                record=record[:MAX_RECORD_CHARS] or "(영상 없음 - 강의자료만으로 정리)", **args)])
        except Exception as e:  # 정리본이 실패해도 교수님이 짚어준 것과 기록은 살린다
            final = None
            if groq.enabled() and (record or pdf_pages):
                log(f"  Gemini 정리 실패({e}) → Groq로 정리")
                try:
                    if record and not groq_notes:
                        groq_notes, _ = _groq_map(record, log)
                    source = groq_notes or "\n".join(f"p.{i}: {t}" for i, t in enumerate(pdf_pages, 1) if t.strip())
                    args["pdf_summary"] = args["pdf_summary"][:800]
                    args["keypoints"] = args["keypoints"][:1200]
                    final = groq.GroqClient(log).complete([{"role": "user", "content": prompts.FINAL_PROMPT.format(
                        record=source[:3000], **args)}])
                except Exception as e2:
                    log(f"  Groq 정리 실패: {e2}")
            if final is None:
                if not record:
                    raise
                log(f"  정리본 작성 실패({e}) → 수업 기록만 제공")
                final = f"# {title}\n\n정리본을 만들지 못했어요. 아래에 묻고 싶은 것을 물어보면 수업 기록에서 찾아 답해 드려요.\n"
    finally:
        gem.cleanup()

    sub = None
    if fut_sub is not None:
        try:
            sub = fut_sub.result(timeout=240)
        except Exception as e:
            log(f"  제출 파일 만들기 실패: {e}")
    sub_pool.shutdown(wait=False)
    if segments:
        final = _with_keypoints(final, keypoints, slides)
    if record:
        (out / "수업기록.md").write_text(f"# {title} - 수업 기록\n\n{record}", encoding="utf-8")
    if pdf_summary:
        (out / "pdf_summary.md").write_text(pdf_summary, encoding="utf-8")
    res = _save(final, slides, out, logs, step)
    res.notes, res.pdf_summary = record, pdf_summary
    res.frames = [(sl.time, str(sl.path.resolve())) for sl in res.slides]
    if sub:
        res.submission, res.submission_check = sub
    res.keypoints = keypoints
    res.pdf_pages = "\n\n".join(f"### p.{i}\n{t}" for i, t in enumerate(pdf_pages, 1) if t.strip())
    return res


MAX_RECORD_CHARS = 400_000


@dataclass
class Segment:
    index: int
    start: float          # 전체 영상 기준 시작(초)
    end: float
    kind: str             # video / compressed / audio
    file: object = None   # Gemini에 올린 영상 파일 (영상 그대로일 때)
    sound: Optional[Path] = None
    frames: list = field(default_factory=list)


def read_pdf_pages(pdf_path: str) -> list[str]:
    """PDF에서 페이지별 글자를 그대로 뽑는다(스캔본이면 빈 글자)."""
    try:
        from pypdf import PdfReader
        return [(pg.extract_text() or "").strip() for pg in PdfReader(pdf_path).pages]
    except Exception as e:
        print(f"PDF 글자 추출 실패: {e}", flush=True)
        return []


def _page_index(pages: list[str]) -> str:
    """영상 분석 때 화면이 몇 페이지인지 맞출 수 있도록 페이지별 첫 부분만 짧게."""
    if not any(p.strip() for p in pages):
        return "(없음)"
    lines = [f"p.{i}: {re.sub(r'\s+', ' ', t)[:120]}" for i, t in enumerate(pages, 1) if t.strip()]
    return "\n".join(lines)[:20_000]


def _make_submission(gem, record, tasks, pdf_pages, profile, request, out, title, log):
    pages = "\n\n".join(f"## p.{i}\n{t}" for i, t in enumerate(pdf_pages, 1) if t.strip())
    return submission.build(gem, record, "\n".join(tasks), pages, profile, request, out, title, log)


def _keyframes_logged(video: Path, out_dir: Path, step_sec: float, log):
    slides = extract_keyframes(video, out_dir, step_sec)
    log(f"  화면 캡처 {len(slides)}장")
    return slides


def _pdf_summary(gem: GeminiClient, doc: "documents.Doc", log) -> str:
    """강의자료 요약. PDF(사진 포함)는 파일을 통째로, 그 밖의 문서는 페이지별 글과 슬라이드 그림을 보낸다."""
    try:
        if doc.pdf:
            return gem.generate([gem.upload(doc.pdf), prompts.PDF_PROMPT], think="low")
        text = "\n\n".join(f"## p.{i}\n{t}" for i, t in enumerate(doc.pages, 1) if t.strip())[:200_000]
        parts = []
        for n, img in doc.images:
            parts += [f"(p.{n}의 그림)", gem.image_part(img)]
        return gem.generate([*parts, prompts.DOC_PROMPT.format(pages=text or "(글 없음)")], think="low")
    except Exception as e:
        log(f"  강의자료 요약 실패: {e}")
        return ""


def _sound_segments(gem: GeminiClient, audio: Path, slides: list[SlideFrame], s: Settings,
                    out: Path, step) -> list[Segment]:
    """소리를 구간으로 나눈다(재인코딩 없음). 짧으면 한 구간."""
    duration = get_duration(audio)
    chunk_sec = s.chunk_minutes * 60
    if groq.enabled() and duration:  # 다시 인코딩하지 않고 Groq(25MB 한도)에 보낼 수 있는 길이로
        bytes_per_sec = audio.stat().st_size / duration
        chunk_sec = min(chunk_sec, 22 * 1048576 / bytes_per_sec)
    if duration <= chunk_sec * 1.25 and (not groq.enabled() or audio.stat().st_size < 24 * 1048576):
        parts = [(audio, 0.0, duration)]
    else:
        parts = [(c.path, c.start, c.end) for c in split_audio(audio, out / "audio_chunks", chunk_sec)]
    shown = f" (화면 {len(slides)}장)" if slides else ""
    step(0.2, f"강의 {fmt_time(duration)}를 {len(parts)}개 구간으로 나눠 동시에 듣는 중...{shown}")
    segs = []
    for i, (path, a, b) in enumerate(parts):
        in_range = [sl for sl in slides if a <= sl.time < b]
        segs.append(Segment(i, a, b, "compressed" if in_range else "audio", sound=path, frames=in_range))
    return segs


def _analyze_segments(gem: GeminiClient, segs: list[Segment], pages: str, s: Settings,
                      out: Path, step, log, frames_future=None) -> tuple[str, list[str], bool]:
    """구간마다 수업 기록과 교수님이 짚어준 것을 동시에 요청한다.
    frames_future: 서버에서 화면을 추출 중이면 그 작업(끝나는 대로 구간에 붙인다)."""
    done = [0]

    def frames_for(seg: Segment) -> list:
        if frames_future is not None:
            try:
                every = frames_future.result()
            except Exception as e:
                log(f"  화면 추출 실패: {e}")
                every = []
            seg.frames = [sl for sl in every if seg.start <= sl.time < seg.end]
            seg.kind = "compressed" if seg.frames else "audio"
        return _frame_parts(gem, seg.frames, s.max_frames_per_request, seg.start)

    def work(seg: Segment):
        label = f"구간 {seg.index + 1}/{len(segs)} ({fmt_time(seg.start)}~{fmt_time(seg.end)})"
        if groq.enabled() and seg.sound:
            try:
                rec, keys = _groq_segment(gem, seg, lambda: frames_for(seg), pages, out, log)
                done[0] += 1
                n = "?" if keys is None else len(keys)
                step(0.2 + 0.65 * done[0] / len(segs), f"  {label} 완료 · 교수님 언급 {n}개")
                return rec, keys
            except Exception as e:
                log(f"  {label} Groq 받아쓰기 실패({e}) → Gemini가 직접 듣기")
        frame_parts = frames_for(seg)
        try:
            media = [seg.file or _upload_sound(gem, seg.sound), *frame_parts]
        except Exception as e:
            log(f"  {label} 올리기 실패: {e}")
            return f"\n[{fmt_time(seg.start)}] (이 구간은 분석하지 못했어요)", []
        desc = prompts.MEDIA_DESC[seg.kind]
        low = seg.kind == "video"
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_rec = pool.submit(_record, gem, media, seg, prompts.RECORD_PROMPT.format(
                media_desc=desc, pages=pages), low, s, out, log)
            fut_key = pool.submit(_keypoints, gem, media, prompts.KEYPOINT_PROMPT.format(
                media_desc=desc, pages=pages), low, log)
            rec, keys = fut_rec.result(), fut_key.result()
        done[0] += 1
        step(0.2 + 0.65 * done[0] / len(segs), f"  {label} 완료 · 교수님 언급 {len(keys)}개")
        return _shift(rec, seg.start), [_shift(k, seg.start) for k in keys]

    with ThreadPoolExecutor(max_workers=max(1, s.parallel_requests)) as pool:
        results = list(pool.map(work, segs))
    if not any(r.strip() and "분석하지 못했어요" not in r for r, _ in results):
        raise RuntimeError("강의를 분석하지 못했어요. Gemini 사용량이 바닥났다면 잠시 후 다시 시도해 주세요.")
    need_groq = any(k is None for _, k in results)
    return ("\n".join(r for r, _ in results).strip(),
            [k for _, ks in results for k in (ks or [])], need_groq)


SCREEN_BATCH = 20  # 화면 설명은 글이 길어서 20장씩 나눠 동시에 요청한다


def _fast_groq(gem: GeminiClient, segs: list[Segment], slides: list, frames_future, pages: str,
               s: Settings, out: Path, step, log):
    """1) 모든 구간을 Groq로 동시에 받아쓰고 2) 화면 설명(20장씩)과 교수님 언급 찾기(받아쓴 글 전체 1번)를
    Gemini에 동시에 요청한다. 구간마다 Gemini를 2번씩 부르던 방식보다 요청 수가 적고 기다림이 짧다."""
    def transcribe(seg: Segment):
        speech = speech_file(seg.sound, out / "speech" / f"s{seg.index:02d}.ogg")
        return groq.to_lines(groq.GroqClient(log).transcribe(speech), seg.start, fmt_time)

    with ThreadPoolExecutor(max_workers=max(1, min(len(segs), s.parallel_requests))) as pool:
        voice = [ln for lines in pool.map(transcribe, segs) for ln in lines]
    step(0.6, f"  받아쓰기 완료 ({len(voice)}줄) · 화면과 교수님 언급 분석 중...")
    if frames_future is not None:
        try:
            slides = frames_future.result()
        except Exception as e:
            log(f"  화면 추출 실패: {e}")
            slides = []
    transcript = "\n".join(t for _, t in voice)
    if not transcript:
        return "(말소리가 없는 강의)", [], False

    def screens(batch):
        parts = _frame_parts(gem, batch, len(batch))
        try:
            text = gem.generate([*parts, prompts.SCREEN_PROMPT.format(pages=pages)])
        except Exception as e:
            log(f"  화면 설명 일부 건너뜀: {e}")
            return []
        return [(_seconds(m.group(1)) - 0.5, ln.strip()) for ln in text.splitlines()
                if (m := STAMP_RE.match(ln.strip())) and "🖥" in ln]

    def find_keys_in(text: str):
        try:
            out = gem.generate([prompts.KEYPOINT_TEXT_PROMPT.format(record=text, pages=pages)], think="high",
                               models=getattr(gem, "smart", None))
            return [ln.strip() for ln in out.splitlines() if KEY_RE.match(ln)]
        except Exception as e:
            log(f"  Gemini로 교수님 언급 찾기 실패({e}) → Groq로")
            return None

    def find_keys():
        # 긴 기록을 한 번에 보내면 놓치는 발언이 많아서, 구간(약 15분)마다 나눠 동시에 찾는다
        # 구간 경계에서 말이 잘리지 않게 앞뒤 1분씩 겹쳐 보내고, 결과는 그 구간 시각만 남긴다
        jobs = [(sg, "\n".join(t for sec, t in voice if sg.start - 60 <= sec < sg.end + 60)) for sg in segs]
        jobs = [(sg, p) for sg, p in jobs if p.strip()]
        with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as kpool:
            found = list(kpool.map(lambda j: find_keys_in(j[1]), jobs))
        if all(f is None for f in found):
            return None
        out = []
        for (sg, _), f in zip(jobs, found):
            for k in f or []:
                t = _seconds(KEY_RE.match(k).group(1))
                if sg.start - 1 <= t < sg.end + 1 or len(jobs) == 1:
                    out.append(k)
        return out

    batches = [slides[i:i + SCREEN_BATCH] for i in range(0, len(slides), SCREEN_BATCH)]
    with ThreadPoolExecutor(max_workers=len(batches) + 1) as pool:
        fut_keys = pool.submit(find_keys)
        screen_lines = [ln for got in pool.map(screens, batches) for ln in got]
        keys = fut_keys.result()
    record = "\n".join(t for _, t in sorted(voice + screen_lines, key=lambda x: x[0]))
    log(f"  화면 설명 {len(screen_lines)}장 · 교수님 언급 {'?' if keys is None else len(keys)}개")
    if keys:
        keys = [_fill_screen(k, screen_lines) for k in keys]
    return record, keys or [], keys is None


def _fill_screen(line: str, screen_lines: list) -> str:
    """교수님 언급의 '그때 화면' 칸이 비어 있으면 그 시각 직전의 화면 설명으로 채운다."""
    m = KEY_RE.match(line)
    cells = [c.strip() for c in m.group(3).split("|")]
    cells += [""] * (6 - len(cells))
    if cells[2] and cells[2] not in "-–":
        return line
    sec = _seconds(m.group(1))
    prior = [t for t in screen_lines if t[0] <= sec + 2 and sec - t[0] <= 240]
    if not prior:
        return line
    desc = prior[-1][1].split("화면:", 1)[-1].strip()
    cells[2] = desc[:140] + ("…" if len(desc) > 140 else "")
    return f"- [{m.group(1)}] {m.group(2)} | " + " | ".join(cells)


# 시험·과제·실습·제출과 관련된 말이 나온 곳(정교하게 다시 확인할 구간을 고를 때 씀)
CUE_RE = re.compile(r"시험|중간고사|기말|퀴즈|쪽지|과제|숙제|제출|마감|실습|레포트|리포트|보고서|내세요|내야|올리세요|올려|"
                    r"업로드|사이버\s*캠퍼스|이\s*캠퍼스|다음\s*주|다음\s*시간|점수|배점|출석|외우|외워|중요|꼭\s|나와요|나옵니다|"
                    r"나온다|낼\s*거|낼게|냅니다|낸다|해\s*오|풀어\s*오|바꿔\s*보|해\s*보세요|따라\s*해|오늘\s*제출")


def _refine_keypoints(gem: GeminiClient, record: str, keys: list[str], pages: str, s: Settings, log) -> list[str]:
    """1차로 찾은 교수님 언급을, 관련 말이 나온 구간의 기록과 맞춰 한 번 더 확인·보완한다(더 좋은 모델 먼저).
    시간이 조금 더 걸려도 시험·과제·실습은 빠짐없이, 정확하게."""
    lines = [ln for ln in record.splitlines() if ln.strip()]
    times = [(_seconds(m.group(1)) if (m := STAMP_RE.match(ln)) else None) for ln in lines]
    marks = [t for ln, t in zip(lines, times) if t is not None and "🗣" in ln and CUE_RE.search(ln)]
    marks += [_seconds(KEY_RE.match(k).group(1)) for k in keys]
    if not marks:
        return keys
    spans = []
    for t in sorted(marks):  # 앞뒤 75초씩, 겹치면 합친다
        a, b = t - 75, t + 75
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    parts = []
    for a, b in spans:
        chunk = [ln for ln, t in zip(lines, times) if t is not None and a <= t <= b]
        if chunk:
            parts.append("\n".join(chunk))
    windows = "\n…\n".join(parts)[:120_000]
    strong = [m.strip() for m in os.getenv("KEYPOINT_MODEL", "").split(",") if m.strip()] or getattr(gem, "smart", None)
    log(f"  시험·과제·실습 정교하게 확인 중... (근거 구간 {len(parts)}곳)")
    pool = ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(gem.generate, [prompts.KEYPOINT_REFINE_PROMPT.format(
        pages=pages, candidates="\n".join(keys) or "(없음)", windows=windows)], False, strong, "high")
    try:
        text = fut.result(timeout=150)
    except Exception as e:
        log(f"  정교한 확인 건너뜀({type(e).__name__}) → 1차 결과 사용")
        pool.shutdown(wait=False)
        return keys
    pool.shutdown(wait=False)
    refined = [ln.strip() for ln in text.splitlines() if KEY_RE.match(ln)]
    if not refined and "(없음)" not in text:
        return keys
    log(f"  확인 완료: {len(keys)}개 → {len(refined)}개")
    return refined


def _groq_segment(gem: GeminiClient, seg: Segment, get_frame_parts, pages: str, out: Path, log):
    """Groq Whisper로 받아 적고, Gemini는 화면 설명과 교수님 언급 찾기(글만)만 한다.
    교수님 언급을 Gemini로 못 찾으면 None을 돌려 나중에 Groq로 찾게 한다."""
    speech = speech_file(seg.sound, out / "speech" / f"s{seg.index:02d}.ogg")
    lines = groq.to_lines(groq.GroqClient(log).transcribe(speech), seg.start, fmt_time)
    frame_parts = get_frame_parts()  # 받아쓰는 동안 화면 추출이 끝나 있으면 바로, 아니면 여기서 기다린다
    if frame_parts:
        try:
            text = gem.generate([*frame_parts, prompts.SCREEN_PROMPT.format(pages=pages)])
            for ln in _shift(text, seg.start).splitlines():
                m = STAMP_RE.match(ln.strip())
                if m and "🖥" in ln:
                    lines.append((_seconds(m.group(1)) - 0.5, ln.strip()))
        except Exception as e:
            log(f"  화면 설명 건너뜀: {e}")
    record = "\n".join(t for _, t in sorted(lines, key=lambda x: x[0]))
    if not record:
        return f"[{fmt_time(seg.start)}] (말소리가 없는 구간)", []
    try:
        text = gem.generate([prompts.KEYPOINT_TEXT_PROMPT.format(record=record, pages=pages)], think="high",
                            models=getattr(gem, "smart", None))
        keys = [ln.strip() for ln in text.splitlines() if KEY_RE.match(ln)]
    except Exception as e:
        log(f"  Gemini로 교수님 언급 찾기 실패({e}) → 나중에 Groq로")
        keys = None
    return record, keys


def _groq_map(record: str, log) -> tuple[str, list[str]]:
    """기록을 Groq 한도에 맞게 조각내서 조각마다 메모와 교수님 언급을 뽑는다."""
    client = groq.GroqClient(log)
    notes, keys = [], []
    parts = groq.split_text(record)
    for i, part in enumerate(parts):
        log(f"  Groq 정리 {i + 1}/{len(parts)}")
        try:
            text = client.complete([{"role": "user", "content": prompts.GROQ_PART_PROMPT.format(
                part=f"{i + 1}/{len(parts)}", record=part)}])
        except Exception as e:
            log(f"  Groq 정리 {i + 1} 실패: {e}")
            continue
        head, _, tail = text.partition("### 교수님 언급")
        notes.append(head.replace("### 메모", "").strip())
        keys += [ln.strip() for ln in tail.splitlines() if KEY_RE.match(ln)]
    return "\n".join(notes), keys


def _record(gem: GeminiClient, media: list, seg: Segment, prompt: str, low: bool,
            s: Settings, out: Path, log) -> str:
    """시간순 수업 기록. 소리를 못 받으면(설정이 켜져 있을 때) Whisper 받아쓰기로 대신한다."""
    try:
        return gem.generate([*media, prompt], low)
    except Exception as e:
        if not (s.enable_transcript and seg.sound):
            log(f"  구간 {seg.index + 1} 기록 실패: {e}")
            return f"[00:00] (이 구간은 분석하지 못했어요)"
        log(f"  소리 분석 실패({e}) → Whisper 받아쓰기로 대신 기록")
        from .media import extract_audio
        from .transcribe import transcribe
        wav = extract_audio(seg.sound, out / "audio" / f"{seg.sound.stem}_{int(seg.start)}.wav", wav=True)
        return transcribe(wav, s.whisper_model, offset=0)


KEY_RE = re.compile(r"^\s*[-*]?\s*\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*\**\s*(시험|과제|실습|집중|강조|공지)\s*\**\s*\|(.*)$")
STAMP_RE = re.compile(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]")


def _keypoints(gem: GeminiClient, media: list, prompt: str, low: bool, log) -> list[str]:
    try:
        text = gem.generate([*media, prompt], low, think="high")
    except Exception as e:
        log(f"  교수님 언급 찾기 실패: {e}")
        return []
    return [ln.strip() for ln in text.splitlines() if KEY_RE.match(ln)]


def _seconds(stamp: str) -> int:
    parts = [int(x) for x in stamp.split(":")]
    return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]


def _shift(text: str, offset: float) -> str:
    """구간 안의 시각 [mm:ss]를 전체 강의 기준으로 바꾼다."""
    if not offset:
        return text
    return STAMP_RE.sub(lambda m: f"[{fmt_time(_seconds(m.group(1)) + offset)}]", text)


def _frame_parts(gem: GeminiClient, slides: list[SlideFrame], limit: int, offset: float = 0.0) -> list:
    """화면 캡처를 '[mm:ss] 화면'(구간 기준 시각) 설명과 이미지 쌍으로 만든다. 너무 많으면 골고루 줄인다."""
    if len(slides) > limit:
        slides = [slides[round(i * (len(slides) - 1) / (limit - 1))] for i in range(limit)]
    parts = []
    for sl in slides:
        parts += [f"[{fmt_time(max(0.0, sl.time - offset))}] 화면", gem.image_part(sl.path)]
    return parts


def _upload_sound(gem: GeminiClient, audio: Path):
    """같은 소리 파일을 여러 요청에서 쓰도록 한 번만 올린다(GeminiClient가 기억해 둔다)."""
    return gem.upload(audio, mime_type=audio_mime(audio))


CATEGORIES = [("시험", "📝 시험 · 문제 출제"), ("과제", "✏️ 과제 · 해 올 것"),
              ("실습", "🧪 실습 · 수업 중 해 볼 것"), ("집중", "👀 집중해서 볼 곳"), ("공지", "📢 공지")]


def _clip(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= n:
        return text
    cut = text[:n].rstrip()
    return cut + ("…」" if text.startswith("「") and not cut.endswith("」") else "…")


def frame_at(frames: list, sec: float, before: float = 240, after: float = 2):
    """sec 시각에 화면에 떠 있던 캡처(그 직전에 바뀐 화면)를 고른다."""
    best = None
    for t, path in frames:
        if t <= sec + after and sec - t <= before and (best is None or t > best[0]):
            best = (t, path)
    return best


def _with_keypoints(final: str, lines: list[str], slides: Optional[list] = None) -> str:
    """정리본 제목 바로 아래에 '교수님이 짚어준 것'을 종류별로 넣는다(시간순, 중복 제거).
    화면 캡처가 있으면 그 시각의 화면을 작게 붙인다(경로는 결과 폴더 기준 slides/...)."""
    frames = [(sl.time, sl.path.name) for sl in (slides or [])]
    groups: dict[str, list[str]] = {c: [] for c, _ in CATEGORIES}
    seen: set[str] = set()
    for ln in sorted(lines, key=lambda x: _seconds(KEY_RE.match(x).group(1))):
        stamp, cat, rest = KEY_RE.match(ln).groups()
        cells = [c.strip() for c in rest.split("|")] + [""] * 6
        point, quote, screen, todo, due, how = (c.replace("`", "") for c in cells[:6])  # 코드 표시(`)는 보기 흉해서 뺀다
        quote = _clip(quote, 150)
        screen = _clip(screen, 130)
        key = re.sub(r"\W", "", point)
        if not point or key in seen:
            continue
        seen.add(key)
        has = lambda v: v and v not in ("-", "–", "없음")
        item = [f"- **[{stamp}] {point}**"]
        when = " · ".join(x for x in (f"📅 마감·일정: {due}" if has(due) else "", f"📤 제출: {how}" if has(how) else "") if x)
        if when:
            item.append(f"  - {when}")
        if has(todo):
            item.append(f"  - 👉 {todo}")
        if has(quote):
            item.append(f"  - 🗣 {quote}")
        if has(screen):
            item.append(f"  - 🖥 그때 화면: {screen}")
        shot = frame_at(frames, _seconds(stamp))
        if shot:
            item.append(f"\n  ![{stamp} 화면](slides/{shot[1]})")
        groups["집중" if cat == "강조" else cat].append("\n".join(item))

    parts = ["## 🎯 교수님이 짚어준 것",
             "> 교수님이 수업 중 실제로 말한 것만 모았어요. [시각]은 강의 영상 기준이에요."]
    if any(groups.values()):
        for cat, name in CATEGORIES:
            if groups[cat]:
                parts.append(f"### {name}\n" + "\n".join(groups[cat]))
    else:
        parts.append("이번 강의에서는 교수님이 시험·과제·공지를 따로 말한 부분이 없었어요.")
    section = "\n\n".join(parts) + "\n"
    m = re.search(r"^# .*$", final, flags=re.M)
    if not m:
        return section + "\n" + final
    return final[:m.end()] + "\n\n" + section + "\n" + final[m.end():]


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
    for d in ("audio", "audio_chunks", "speech"):  # 소리 파일은 용량만 차지하므로 삭제
        shutil.rmtree(out / d, ignore_errors=True)
    zip_path = Path(shutil.make_archive(str(out), "zip", out))
    step(1.0, f"완료: {summary_path}")
    return Result(final, summary_path, zip_path, slides, logs)
