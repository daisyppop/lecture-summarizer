"""[담당 A] 웹 화면 (Gradio).

실행: python app.py → http://127.0.0.1:7860
- 강의 영상이나 PDF를 올리면 바로 분석을 시작하고,
  진행 상황과 정리본, 다운로드 파일을 대화창에 보여준다.
- 큰 영상은 브라우저에서 줄여서 올린다(static/client.js), 디자인은 static/style.css, API 키는 서버 환경변수 사용.
- 로그인 없이 공개하되, lecture_summarizer/limits.py 의 제한(1인·전체 하루 횟수, 영상 길이, 용량)을 건다.
- 환경변수 APP_PASSWORD 를 설정하면 비밀번호 로그인을 걸 수도 있다(선택).
"""
import json
import os
import queue
import re
import threading
from html import escape as html_escape
from urllib.parse import quote
from pathlib import Path

import gradio as gr

from lecture_summarizer.groq import enabled as groq_enabled

from lecture_summarizer import limits
from lecture_summarizer.chat import answer
from lecture_summarizer.config import get_settings
from lecture_summarizer.media import get_duration
from lecture_summarizer.pipeline import run

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

STATIC = Path(__file__).parent / "static"
gr.set_static_paths(paths=[STATIC])

# 아이콘은 style.css 에서 그린다(첫 화면의 HTML은 Gradio가 정리하면서 SVG 속성을 지워 버리기 때문)
def static_url(name: str) -> str:
    f = (STATIC / name).resolve()
    return f"/gradio_api/file={f}?v={int(f.stat().st_mtime)}"


ICON_MARK = f'<img class="ls-mark" src="{static_url("logo.png")}" alt="">'
ICON_PLUS = ""
ICON_UP = ""


def composer(busy: bool = False, welcome: bool = False, status: str = "") -> str:
    """입력창: 질문 입력 + 파일 올리기(+). 클릭·전송·끌어다 놓기·영상 줄이기는 static/client.js 가 맡는다."""
    hint = ("강의 영상이나 PDF를 올려 주세요. 원하는 정리 방향을 적어도 돼요"
            if welcome else "정리한 강의에 대해 물어보세요")
    return (f'<div class="ls-composer" data-state="{"busy" if busy else "ready"}">'
            f'<div class="ls-chips-slot"></div>'
            f'<div class="ls-hint">{hint}</div>'  # client.js 가 글 입력칸으로 바꾼다(첫 화면 HTML은 입력칸이 지워져서)
            f'<div class="ls-status">{status}</div>'  # 진행 상황은 입력칸 바로 아래, 버튼 줄은 항상 맨 아래
            f'<div class="ls-bar"><div class="ls-icon ls-plus ls-pick" role="button" tabindex="0" title="영상·PDF 올리기"></div>'
            f'<div class="ls-types">영상 · PDF·PPT·한글 · 최대 5시간</div>'
            f'<div class="ls-icon ls-go" role="button" tabindex="0" title="보내기"></div></div></div>')


def dock_html(busy: bool = False, status: str = "") -> str:
    """status: 처리 중일 때 입력창 아래 돌아가는 원 옆에 보여줄 문구"""
    return composer(busy, status=status) + '<div class="ls-dock-foot">AI가 만든 정리본은 틀릴 수 있어요. 중요한 내용은 강의자료로 확인하세요.</div>'


WELCOME = (f'<div class="ls-welcome">{ICON_MARK}<h1>어떤 강의를 정리해 드릴까요?</h1>{composer(welcome=True)}'
           '<div class="ls-foot">영상과 강의자료(PDF·PPT·워드·한글)를 함께 올리면 슬라이드 페이지까지 연결해서 정리해요 · 정리한 뒤에는 내용에 대해 물어볼 수 있어요</div></div>')

THEME = gr.themes.Base(
    primary_hue=gr.themes.colors.stone,
    neutral_hue=gr.themes.colors.stone,
    font=["Pretendard Variable", "Pretendard", "Noto Sans KR", "system-ui", "sans-serif"],
    radius_size=gr.themes.sizes.radius_lg,
).set(
    body_background_fill="#faf9f6",
    body_background_fill_dark="#1f1e1c",
    block_border_width="0px",
    block_shadow="none",
    block_background_fill="transparent",
)

CSS = (STATIC / "style.css").read_text(encoding="utf-8")


from lecture_summarizer.documents import DOC_EXT  # noqa: E402
from lecture_summarizer import submission  # noqa: E402

AUDIO_EXT = {".aac", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".opus"}
FRAME_RE = re.compile(r"^frame_(\d+)(?:_[a-z0-9]+)?\.jpg$")  # 뒤의 _abc123 은 브라우저가 붙인 올리기 묶음 표시
def _hms(sec: float) -> str:
    sec = int(sec)
    h, m = sec // 3600, sec % 3600 // 60
    if h:
        return f"{h}시간 {m}분" if m else f"{h}시간"
    return f"{m}분" if m else f"{sec % 60}초"


def _size(n: float) -> str:
    if n >= 1073741824:
        return f"{n / 1073741824:.1f}GB"
    return f"{n / 1048576:.0f}MB" if n >= 1048576 else f"{max(n / 1024, 1):.0f}KB"


def _describe(meta: dict, paths: list[str]) -> list[str]:
    """채팅창에 보여줄 '올린 파일' 설명. 줄여서 올린 영상은 얼마나 줄였는지도 보여준다."""
    lines = []
    for it in meta.get("items", []):
        name, kind = it.get("name", ""), it.get("kind")
        if kind == "compressed":
            lines.append(f"🎬 {name} · {_hms(it.get('duration', 0))} · {_size(it.get('size', 0))} → "
                         f"{_size(it.get('audio_size', 0))}로 줄여서 분석 (화면 {it.get('frames', 0)}장)")
        elif kind == "video":
            extra = f" · {_hms(it['duration'])}" if it.get("duration") else ""
            lines.append(f"🎬 {name}{extra} · {_size(it.get('size', 0))}")
        elif kind == "audio":
            lines.append(f"🎧 {name}")
        elif kind == "pdf":
            lines.append(f"📄 {name}")
    if not lines:
        lines = [("🎬 " if Path(p).suffix.lower() in VIDEO_EXT else "📄 ") + Path(p).name
                 for p in paths if not FRAME_RE.match(Path(p).name)]
    return lines


def handle(job: str, history: list, lectures: list, request: gr.Request):
    """client.js 가 보낸 일을 처리한다: 파일 정리({'paths': ...}) 또는 질문({'chat': ...}).
    정리한 강의 데이터는 브라우저에도 저장해서(ls-lec), 서버가 다시 시작돼도 대화를 이어 간다."""
    try:
        data = json.loads(job or "{}")
    except json.JSONDecodeError:
        return
    if data.get("chat"):
        if not lectures:  # 서버가 다시 시작돼 기억이 지워졌으면 브라우저에 저장된 것을 쓴다
            lectures = _restore(data.get("lectures"))
        gen = chat(str(data["chat"])[:4000], history, lectures, request, data.get("profile"))
    elif data.get("paths"):
        gen = process(data, history, lectures, request)
    else:
        return
    for hist, dock, lecs in gen:
        saved = json.dumps(lecs, ensure_ascii=False) if isinstance(lecs, list) else gr.skip()
        yield hist, dock, lecs, saved


OUT_ROOT = Path(get_settings().output_dir).resolve()


def _restore(raw) -> list:
    """브라우저가 보내 준 강의 데이터를 검사해서 쓸 수 있는 것만 받는다."""
    out = []
    for lec in (raw if isinstance(raw, list) else [])[-3:]:
        if not isinstance(lec, dict) or not isinstance(lec.get("summary"), str):
            continue
        item = {k: str(lec.get(k) or "")[:400_000] for k in ("title", "summary", "notes", "pdf_summary", "pdf_pages", "keypoints")}
        frames = []
        for fr in (lec.get("frames") or [])[:2000]:
            try:
                t, path = float(fr[0]), Path(str(fr[1])).resolve()
            except (TypeError, ValueError, IndexError):
                continue
            if OUT_ROOT in path.parents:  # 결과 폴더 안의 화면만
                frames.append((t, str(path)))
        item["frames"] = frames
        out.append(item)
    return out


def _submission_messages(path: Path, check: str, profile: dict) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8")
    lines = text.splitlines()
    preview = "\n".join(lines[:60]) + ("\n…(파일에 전체 내용)" if len(lines) > 60 else "")
    msg = ("## 📝 오늘 제출할 실습·과제\n"
           "교수님이 수업에서 **제출하라고 한 것**을 말한 조건대로 작성했어요. 제출 전에 꼭 직접 실행해 보세요.\n\n")
    if not profile.get("initials"):
        msg += ("> 이니셜을 몰라서 이름 규칙이 필요한 곳은 `XXX`로 두었어요. "
                "아래에 **'이니셜 swkim으로 과제 파일 다시 만들어줘'**처럼 보내면 맞춰서 다시 만들어요.\n\n")
    if check:
        msg += "**반영한 지시와 확인할 점**\n" + check + "\n\n"
    msg += f"<details><summary>파일 미리보기 ({path.name})</summary>\n\n```\n{preview}\n```\n</details>"
    return [{"role": "assistant", "content": _bold(msg)}, {"role": "assistant", "content": {"path": str(path)}}]


def make_submission_reply(question: str, lectures: list, profile_raw) -> list[dict]:
    """대화에서 '과제 파일 만들어줘' 하면 정리한 강의를 근거로 제출 파일을 (다시) 만든다."""
    from lecture_summarizer import pipeline as _p  # 분석과 같은 Gemini 연결 방식을 쓴다
    GeminiClient = _p.GeminiClient
    lec = lectures[-1]
    profile = submission.parse_profile(question, profile_raw if isinstance(profile_raw, dict) else None)
    tasks = "\n".join(submission.task_lines(lec.get("keypoints") or "")) or "\n".join(
        submission.task_lines(lec.get("summary") or ""))
    res = submission.build(GeminiClient(get_settings(), lambda m: print(m, flush=True)), lec.get("notes") or "", tasks, lec.get("pdf_pages") or "",
                           profile, question, submission.new_dir(OUT_ROOT), lec.get("title") or "강의")
    if not res:
        return [{"role": "assistant", "content":
                 "이 강의에서는 교수님이 제출하라고 한 실습·과제를 찾지 못했어요. 어떤 과제인지 알려주면(예: '43분쯤 말한 구조체 실습') 그걸로 만들어 볼게요."}]
    return _submission_messages(res[0], res[1], profile)


def _file_url(path: str) -> str:
    return "/gradio_api/file=" + quote(path)


def _shots_for(answer_md: str, lectures: list, limit: int = 2) -> str:
    """답에 나온 [mm:ss] 시각의 실제 화면 캡처를 작게 붙인다(서버에 남아 있을 때만)."""
    from lecture_summarizer.pipeline import frame_at
    frames = (lectures[-1].get("frames") if lectures else None) or []
    shots, seen = [], set()
    for stamp in re.findall(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]", answer_md):
        parts = [int(x) for x in stamp.split(":")]
        sec = parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]
        hit = frame_at(frames, sec)
        if hit and hit[1] not in seen:  # 서버에서 지워졌어도 브라우저 사본으로 보여줄 수 있어서 넣는다
            seen.add(hit[1])
            shots.append(f"![{stamp} 화면]({_file_url(hit[1])})")
        if len(shots) >= limit:
            break
    return ("\n\n" + "\n".join(shots)) if shots else ""


def chat(question: str, history: list, lectures: list, request: gr.Request, profile=None):
    """분석한 강의 자료를 근거로 답한다(글자가 흘러나오듯 표시)."""
    history = history + [{"role": "user", "content": question}]
    busy, ready, keep = gr.HTML(dock_html(True, "답을 쓰고 있어요…")), gr.HTML(dock_html(False)), gr.skip()
    keep_lecs = lectures if lectures else keep  # 브라우저에서 되살린 강의는 서버 기억에도 다시 넣는다
    blocked = limits.try_chat(limits.client_id(request))
    if blocked:
        history.append({"role": "assistant", "content": blocked})
        yield history, ready, keep
        return
    if lectures and submission.wants_submission(question):  # 제출 파일 만들기 요청
        history.append({"role": "assistant", "content": "", "metadata": {"title": "제출할 과제 파일 만드는 중...", "status": "pending"}})
        yield history, busy, keep_lecs
        try:
            msgs = make_submission_reply(question, lectures, profile)
        except Exception as e:
            msgs = [{"role": "assistant", "content": f"⚠️ 과제 파일을 만들지 못했어요: {e}"}]
        history.pop()
        history.extend(msgs)
        yield history, ready, keep
        return
    reply = {"role": "assistant", "content": ""}
    history.append(reply)
    yield history, busy, keep_lecs
    try:
        for piece in answer(question, history[:-2], lectures):
            reply["content"] += piece
            yield history, keep, keep
        text = re.sub(r"\n?\s*!\[[^\]]*\]\([^)]*\)", "", reply["content"])  # AI가 직접 쓴 이미지 주소는 지운다
        reply["content"] = _bold(text) + _shots_for(text, lectures)
    except Exception as e:
        reply["content"] = (reply["content"] + "\n\n" if reply["content"] else "") + f"⚠️ {e}"
    yield history, ready, keep


def _bold(md: str) -> str:
    # 한국어에서 '**굵게**를'처럼 조사가 붙으면 마크다운 굵게가 안 먹는 경우가 있어 HTML로 바꿔 둔다
    return re.sub(r"\*\*([^*\n]+?)\*\*", r"<strong>\1</strong>", md)


def process(data: dict, history: list, lectures: list, request: gr.Request):
    """브라우저(client.js)가 올린 파일 경로와 설명(meta)을 받아 정리한다.
    경로는 이 서버의 업로드 기록(demo.upload_file_set)에 있는 것만 받는다(다른 파일 읽기 방지)."""
    meta: dict = data.get("meta") or {}
    print("받은 파일:", json.dumps(meta, ensure_ascii=False)[:600], flush=True)  # 브라우저에서 줄이기 실패 원인 확인용
    request_text = str(data.get("text") or "")[:500]
    uploaded = demo.upload_file_set
    paths = [p for p in (data.get("paths") or []) if isinstance(p, str) and p in uploaded]
    if not paths:
        return
    frames: list[tuple[float, str]] = []
    video = audio = pdf = None
    for p in paths:
        name, ext = Path(p).name, Path(p).suffix.lower()
        if FRAME_RE.match(name):
            frames.append((float(FRAME_RE.match(name).group(1)), p))
        elif ext in VIDEO_EXT:
            video = video or p
        elif ext in AUDIO_EXT:
            audio = audio or p
        elif ext in DOC_EXT:  # PDF·PPT·워드·한글·엑셀·사진 → 강의자료로
            pdf = pdf or p

    busy, ready, keep = gr.HTML(dock_html(True, "강의를 듣고 정리하는 중이에요…")), gr.HTML(dock_html(False)), gr.skip()
    desc = _describe(meta, paths) + ([f"💬 {request_text}"] if request_text else [])
    if desc:
        history = history + [{"role": "user", "content": "  \n".join(desc)}]

    def reply(text):
        history.append({"role": "assistant", "content": text})
        return history, ready, keep

    if not (video or audio or pdf):
        yield reply("강의 영상(mp4 등)이나 강의자료(PDF·PPT·워드·한글 등)를 올려 주세요.")
        return
    if not get_settings().api_key:
        yield reply("서버에 Gemini API 키가 설정되지 않았어요. 관리자에게 문의해 주세요.")
        return
    seconds = max([it.get("duration", 0) for it in meta.get("items", [])] or [0])
    if not seconds and (video or audio):
        try:
            seconds = get_duration(video or audio)
        except Exception:
            seconds = 0
    if seconds / 60 > limits.MAX_VIDEO_MINUTES:
        yield reply(f"강의가 {_hms(seconds)}이에요. {_hms(limits.MAX_VIDEO_MINUTES * 60)} 이하만 정리할 수 있어요.")
        return

    user = limits.client_id(request)
    blocked = limits.try_acquire(user)
    if blocked:
        yield reply(blocked)
        return

    status = {"role": "assistant", "content": "",
              "metadata": {"title": "정리하는 중...", "status": "pending"}}
    history.append(status)
    yield history, busy, keep

    title = next((Path(it["name"]).stem for it in meta.get("items", []) if it.get("kind") != "pdf"),
                 Path(video or audio or pdf).stem)
    q: queue.Queue = queue.Queue()
    box: dict = {}

    def work():
        try:
            box["res"] = run(video_path=video, pdf_path=pdf, audio_path=audio, frames=frames,
                             mode="auto", title=title, request=request_text, on_log=q.put,
                             profile=submission.parse_profile(request_text, data.get("profile")))
        except Exception as e:  # 오류는 대화창에 보여주고 서버 로그에도 남긴다
            import traceback
            traceback.print_exc()
            box["err"] = e
        finally:
            q.put(None)

    threading.Thread(target=work, daemon=True).start()
    lines: list[str] = []
    while (msg := q.get()) is not None:
        lines.append(msg)
        status["content"] = "\n".join(f"- {line.strip()}" for line in lines[-30:])
        status["metadata"]["title"] = msg.strip()[:60]
        yield history, keep, keep

    if "err" in box:
        limits.release(user)  # 실패한 건 사용 횟수에서 빼준다
        status["metadata"] = {"title": "정리 실패", "status": "done"}
        err = re.sub(r"(/[\w.\-]+)+", "", str(box["err"])).strip()  # 서버 내부 경로는 숨긴다
        history.append({"role": "assistant",
                        "content": f"⚠️ 처리 중 문제가 생겼어요. 잠시 후 다시 올려 주세요.\n\n```\n{err}\n```"})
    else:
        res = box["res"]
        status["metadata"] = {"title": "정리 완료", "status": "done"}
        shown = res.summary_md.replace("](slides/", "](" + _file_url(str(res.summary_path.parent.resolve() / "slides")) + "/")
        history.append({"role": "assistant", "content": _bold(shown)})
        if res.submission:  # 이 프로젝트의 최종 결과물: 오늘 제출할 실습·과제 파일
            history.extend(_submission_messages(res.submission, res.submission_check,
                                                submission.parse_profile(request_text, data.get("profile"))))
        history.append({"role": "assistant", "content": {"path": str(res.zip_path)}})
        history.append({"role": "assistant", "content":
                        "강의 전체를 받아 적어 두었어요. 무엇이든 물어보세요. 예) 10분~15분 사이에 무슨 말 했어? · p.7은 무슨 내용이야? · "
                        "이니셜 swkim으로 과제 파일 만들어줘"})
        lectures = lectures + [{"title": title, "summary": res.summary_md, "notes": res.notes,
                                "pdf_summary": res.pdf_summary, "pdf_pages": res.pdf_pages,
                                "frames": res.frames, "keypoints": "\n".join(res.keypoints)}]
    yield history, ready, lectures


s_cfg = get_settings()
FONTS = ('<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">'
         '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Noto+Serif+KR:wght@500;600&display=swap">')
HEAD = (
    FONTS + f'<link rel="icon" type="image/png" href="{static_url("favicon.png")}">' + "<script>window.LS_CFG = " + json.dumps({
        "directMaxMin": 0 if groq_enabled() else s_cfg.direct_max_minutes,  # Groq를 쓰면 항상 브라우저에서 줄인다
        "directMaxMB": s_cfg.direct_max_mb,
        "maxFrames": 150, "rawMaxMB": limits.MAX_UPLOAD_MB}) + ";</script>"
    + "".join(f'<script src="/gradio_api/file={(STATIC / n).resolve()}?v={int((STATIC / n).stat().st_mtime)}"></script>'
              for n in ("mp4box.bundle.js", "fastmedia.js", "client.js"))
)

with gr.Blocks(title="강의 정리 도우미", fill_height=True) as demo:
    chatbot = gr.Chatbot(elem_id="chat", show_label=False, container=False,
                         placeholder=WELCOME, scale=1, buttons=[],
                         allow_file_downloads=True,
                         autoscroll=False)  # 스크롤은 client.js 가 클로드처럼 처리(아래를 보고 있을 때만 따라감)
    pick = gr.HTML(dock_html(False), elem_id="ls-dock")
    job = gr.Textbox(elem_id="ls-job", show_label=False, container=False, lines=1)  # client.js 가 채움(숨김)

    lec_box = gr.Textbox(elem_id="ls-lec", show_label=False, container=False, lines=1)  # 브라우저 저장용(숨김)
    lectures = gr.State([])  # 이 사용자가 분석한 강의들(대화 근거)
    # show_progress="hidden": Gradio가 처리 중에 대화 영역 위에 띄우는 진행 막(시간 표시 "0.7s"와 흰 스크롤바)을 끈다.
    # 진행 상황은 입력창의 돌아가는 원과 대화창의 '정리하는 중' 상자로 보여준다.
    job.change(handle, [job, chatbot, lectures], [chatbot, pick, lectures, lec_box],  # 매번 고유한 값이 들어옴
               show_progress="hidden")


# ---------- 링크 미리보기(카카오톡·인스타 DM·슬랙 등) ----------
SITE_TITLE = "강의 정리 도우미"
SITE_DESC = "긴 강의 영상과 PDF를 올리면 교수님이 말한 시험·과제·공지를 찾아서 정리해 드려요. 정리한 강의로 대화도 할 수 있어요."
META_RE = re.compile(r'<meta\s+(?:property="og:[^"]*"|name="twitter:[^"]*")[^>]*?/?>', re.S)


def build_app():
    """Gradio 기본 미리보기(그루트 그림)를 이 사이트 전용 이미지·제목·설명으로 바꿔서 내보낸다."""
    import gzip
    import uvicorn  # noqa: F401  (아래 실행부에서 사용)
    from fastapi import FastAPI, Request
    from fastapi.responses import FileResponse, Response

    app = FastAPI()

    @app.get("/og.png", include_in_schema=False)
    def og_image():
        return FileResponse(STATIC / "og.png", media_type="image/png",
                            headers={"Cache-Control": "public, max-age=86400"})

    @app.middleware("http")
    async def share_meta(request: Request, call_next):
        response = await call_next(request)
        if request.url.path not in ("/", "") or "text/html" not in response.headers.get("content-type", ""):
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-encoding")}
        if "gzip" in response.headers.get("content-encoding", ""):
            body = gzip.decompress(body)
        base = (os.getenv("RENDER_EXTERNAL_URL") or str(request.base_url)).rstrip("/")
        # 공유한 주소 그대로를 대표 주소로 알린다(?s=2 처럼 바꿔 보내면 인스타가 새 주소로 보고 미리보기를 새로 가져감)
        page_url = base + "/" + (("?" + html_escape(request.url.query, quote=True)) if request.url.query else "")
        meta = (f'<title>{SITE_TITLE}</title>'
                f'<meta name="description" content="{SITE_DESC}" />'
                f'<meta property="og:type" content="website" />'
                f'<meta property="og:site_name" content="{SITE_TITLE}" />'
                f'<meta property="og:title" content="{SITE_TITLE}" />'
                f'<meta property="og:description" content="{SITE_DESC}" />'
                f'<meta property="og:url" content="{page_url}" />'
                f'<meta property="og:image" content="{base}/og.png" />'
                f'<meta property="og:image:width" content="1200" /><meta property="og:image:height" content="630" />'
                f'<meta property="og:image:alt" content="{SITE_TITLE} — 교수님이 짚어준 시험·과제·공지" />'
                f'<meta name="twitter:card" content="summary_large_image" />'
                f'<meta name="twitter:title" content="{SITE_TITLE}" />'
                f'<meta name="twitter:description" content="{SITE_DESC}" />'
                f'<meta name="twitter:image" content="{base}/og.png" />')
        html = META_RE.sub("", body.decode("utf-8"))
        html = html.replace("<head>", "<head>" + meta, 1)
        return Response(html, status_code=response.status_code, headers=headers, media_type="text/html")

    password = os.getenv("APP_PASSWORD")
    return gr.mount_gradio_app(
        app, demo.queue(default_concurrency_limit=2), path="/",
        theme=THEME, css=CSS, head=HEAD,
        auth=("user", password) if password else None,
        auth_message="비밀번호를 입력하세요 (아이디: user)",
        allowed_paths=[str(Path(get_settings().output_dir).resolve())],
        max_file_size=f"{limits.MAX_UPLOAD_MB}mb",
        favicon_path=str(STATIC / "favicon.png"),
    )


if __name__ == "__main__":
    import uvicorn
    port = os.getenv("PORT")  # Render 등 배포 서버가 정해주는 포트
    print(f"* Running on local URL:  http://{'0.0.0.0' if port else '127.0.0.1'}:{port or 7860}", flush=True)
    uvicorn.run(build_app(), host="0.0.0.0" if port else "127.0.0.1", port=int(port or 7860), log_level="warning")
