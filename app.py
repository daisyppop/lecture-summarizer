"""[담당 A] 웹 화면 (Gradio).

실행: python app.py → http://127.0.0.1:7860
- 강의 영상이나 PDF를 올리면 바로 분석을 시작하고,
  진행 상황과 정리본, 다운로드 파일을 대화창에 보여준다.
- 분석 방식은 자동(영상 → 실패 시 음성 → 받아쓰기)으로 고정, API 키는 서버 환경변수 사용.
- 로그인 없이 공개하되, lecture_summarizer/limits.py 의 제한(1인·전체 하루 횟수, 영상 길이, 용량)을 건다.
- 환경변수 APP_PASSWORD 를 설정하면 비밀번호 로그인을 걸 수도 있다(선택).
"""
import json
import os
import queue
import re
import threading
from pathlib import Path

import gradio as gr

from lecture_summarizer import limits
from lecture_summarizer.config import get_settings
from lecture_summarizer.media import get_duration
from lecture_summarizer.pipeline import run

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

WELCOME = """
<div class="welcome">
  <div class="logo">✦</div>
  <h1>강의 정리 도우미</h1>
  <p>강의 영상이나 강의자료 PDF를 올리면 바로 정리해 드려요.<br>
  영상과 PDF를 함께 선택하면 슬라이드 페이지까지 연결해서 정리해요.</p>
</div>
"""

THEME = gr.themes.Base(
    primary_hue=gr.themes.colors.indigo,
    neutral_hue=gr.themes.colors.stone,
    font=[gr.themes.GoogleFont("Noto Sans KR"), "system-ui", "sans-serif"],
    radius_size=gr.themes.sizes.radius_lg,
).set(
    body_background_fill="#faf9f7",
    body_background_fill_dark="#1e1e1c",
    block_border_width="0px",
    block_shadow="none",
    block_background_fill="transparent",
)

CSS = """
.gradio-container { width: 100% !important; max-width: 820px !important; margin: 0 auto !important; padding-top: 8px !important; }
footer { display: none !important; }
#chat { background: transparent !important; border: none !important; }
#chat .user { background: #efece6 !important; border: none !important; border-radius: 18px !important; }
.dark #chat .user { background: #2e2d2a !important; }
#chat .bot { background: transparent !important; border: none !important; box-shadow: none !important; }
/* 메시지 아래 복사·공유·삭제 아이콘 숨김 */
#chat .message-buttons, #chat .message-buttons-left, #chat .message-buttons-right,
#chat .icon-button-wrapper, #chat .icon-buttons, #chat button[aria-label="Share"],
#chat button[aria-label="Clear"], #chat .share-button { display: none !important; }
.welcome { text-align:center; margin-top: 16vh; }
.welcome .logo { font-size: 34px; color: #5b5bd6; }
.welcome h1 { font-size: 30px; font-weight: 500; margin: 8px 0 12px; letter-spacing: -0.5px; }
.welcome p { opacity: .65; line-height: 1.7; }
#ls-payload { display: none !important; }
#ls-box { width: 100%; }
#ls-pick { width: 100%; min-height: 64px; border: 1px solid #e3dfd8; border-radius: 26px; background: #fff;
           box-shadow: 0 4px 20px rgba(0,0,0,.06); font-size: 16px; font-weight: 500; color: #3f3d56; cursor: pointer; }
#ls-pick:hover:not(:disabled) { background: #f6f5f2; }
#ls-pick:disabled { opacity: .6; cursor: default; }
.dark #ls-pick { background: #2a2927; border-color: #3a3935; color: #e7e5e0; }
#ls-status { text-align: center; font-size: 13px; opacity: .7; margin-top: 6px; }
#ls-status:empty { display: none; }
body.ls-drag::after { content: "여기에 놓으면 바로 정리를 시작해요"; position: fixed; inset: 12px; z-index: 9999;
           display: flex; align-items: center; justify-content: center; font-size: 22px; font-weight: 500;
           color: #5b5bd6; background: rgba(250,249,247,.92); border: 2px dashed #8b8be8; border-radius: 24px; }
#hint { text-align:center; font-size:12px; opacity:.5; margin-top:-4px; }
"""


AUDIO_EXT = {".aac", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".opus"}
FRAME_RE = re.compile(r"^frame_(\d+)\.jpg$")
STATIC = Path(__file__).parent / "static"
gr.set_static_paths(paths=[STATIC])


def pick_html(busy: bool = False) -> str:
    """업로드 버튼. 클릭·파일 처리는 static/client.js 가 맡는다(브라우저에서 영상을 줄여서 올림)."""
    label = "정리하는 중..." if busy else "강의 영상 · PDF 올리기"
    return (f'<div id="ls-box"><button id="ls-pick" type="button" data-state="{"busy" if busy else "ready"}"'
            f'{" disabled" if busy else ""}>{label}</button>'
            '<input id="ls-input" type="file" multiple accept="video/*,audio/*,.pdf,.mkv,.avi" style="display:none">'
            '<div id="ls-status"></div></div>')


def _paths(files) -> list[str]:
    if not files:
        return []
    files = files if isinstance(files, list) else [files]
    return [f if isinstance(f, str) else getattr(f, "name", None) or f.get("path") for f in files]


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


def process(files, history: list, request: gr.Request):
    paths = _paths(files)
    meta: dict = {}
    frames: list[tuple[float, str]] = []
    video = audio = pdf = None
    for p in paths:
        name, ext = Path(p).name, Path(p).suffix.lower()
        if name == "meta.json":
            try:
                meta = json.loads(Path(p).read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        elif FRAME_RE.match(name):
            frames.append((float(FRAME_RE.match(name).group(1)), p))
        elif ext in VIDEO_EXT:
            video = video or p
        elif ext in AUDIO_EXT:
            audio = audio or p
        elif ext == ".pdf":
            pdf = pdf or p

    busy, ready = gr.HTML(pick_html(True)), gr.HTML(pick_html(False))
    desc = _describe(meta, paths)
    if desc:
        history = history + [{"role": "user", "content": "  \n".join(desc)}]

    def reply(text):
        history.append({"role": "assistant", "content": text})
        return history, ready, None

    if not (video or audio or pdf):
        yield reply("강의 영상(mp4 등)이나 PDF 파일을 올려 주세요.")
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
    yield history, busy, None

    title = next((Path(it["name"]).stem for it in meta.get("items", []) if it.get("kind") != "pdf"),
                 Path(video or audio or pdf).stem)
    q: queue.Queue = queue.Queue()
    box: dict = {}

    def work():
        try:
            box["res"] = run(video_path=video, pdf_path=pdf, audio_path=audio, frames=frames,
                             mode="auto", title=title, on_log=q.put)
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
        yield history, busy, None

    if "err" in box:
        limits.release(user)  # 실패한 건 사용 횟수에서 빼준다
        status["metadata"] = {"title": "정리 실패", "status": "done"}
        err = re.sub(r"(/[\w.\-]+)+", "", str(box["err"])).strip()  # 서버 내부 경로는 숨긴다
        history.append({"role": "assistant",
                        "content": f"⚠️ 처리 중 문제가 생겼어요. 잠시 후 다시 올려 주세요.\n\n```\n{err}\n```"})
    else:
        res = box["res"]
        status["metadata"] = {"title": "정리 완료", "status": "done"}
        history.append({"role": "assistant", "content": res.summary_md})
        history.append({"role": "assistant", "content": {"path": str(res.zip_path)}})
    yield history, ready, None


s_cfg = get_settings()
HEAD = (
    "<script>window.LS_CFG = " + json.dumps({
        "directMaxMin": s_cfg.direct_max_minutes, "directMaxMB": s_cfg.direct_max_mb,
        "maxFrames": 150, "rawMaxMB": limits.MAX_UPLOAD_MB}) + ";</script>"
    + "".join(f'<script src="/gradio_api/file={(STATIC / n).resolve()}?v={int((STATIC / n).stat().st_mtime)}"></script>'
              for n in ("mp4box.bundle.js", "client.js"))
)

with gr.Blocks(title="강의 정리 도우미", fill_height=True) as demo:
    chatbot = gr.Chatbot(elem_id="chat", show_label=False, container=False,
                         placeholder=WELCOME, scale=1, buttons=[],
                         allow_file_downloads=True)
    pick = gr.HTML(pick_html(False), elem_id="ls-pick-wrap")
    payload = gr.File(file_count="multiple", elem_id="ls-payload", show_label=False)
    gr.HTML(f'<div id="hint">1인당 하루 {limits.PER_USER_DAILY}회 · 최대 {_hms(limits.MAX_VIDEO_MINUTES * 60)} · '
            f'큰 영상은 자동으로 줄여서 분석 · 끌어다 놓아도 돼요</div>')

    payload.upload(process, [payload, chatbot], [chatbot, pick, payload])


if __name__ == "__main__":
    password = os.getenv("APP_PASSWORD")
    port = os.getenv("PORT")  # Render 등 배포 서버가 정해주는 포트
    demo.queue(default_concurrency_limit=2).launch(
        server_name="0.0.0.0" if port else None,
        server_port=int(port) if port else None,
        theme=THEME, css=CSS, head=HEAD,
        auth=("user", password) if password else None,
        auth_message="비밀번호를 입력하세요 (아이디: user)",
        allowed_paths=[str(Path(get_settings().output_dir).resolve())],
        max_file_size=f"{limits.MAX_UPLOAD_MB}mb",
    )
