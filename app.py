"""[담당 A] 웹 화면 (Gradio).

실행: python app.py → http://127.0.0.1:7860
- 강의 영상이나 PDF를 올리면 바로 분석을 시작하고,
  진행 상황과 정리본, 다운로드 파일을 대화창에 보여준다.
- 분석 방식은 자동(영상 → 실패 시 음성 → 받아쓰기)으로 고정, API 키는 서버 환경변수 사용.
- 로그인 없이 공개하되, lecture_summarizer/limits.py 의 제한(1인·전체 하루 횟수, 영상 길이, 용량)을 건다.
- 환경변수 APP_PASSWORD 를 설정하면 비밀번호 로그인을 걸 수도 있다(선택).
"""
import os
import queue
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
#upload { width: 100% !important; max-width: 100% !important; min-height: 64px !important;
          border: 1px solid #e3dfd8 !important; border-radius: 26px !important; background: #fff !important;
          box-shadow: 0 4px 20px rgba(0,0,0,.06) !important; font-size: 16px !important; font-weight: 500 !important;
          color: #3f3d56 !important; }
#upload:hover { background: #f6f5f2 !important; }
.dark #upload { background: #2a2927 !important; border-color: #3a3935 !important; color: #e7e5e0 !important; }
#hint { text-align:center; font-size:12px; opacity:.5; margin-top:-4px; }
"""


def _paths(files) -> list[str]:
    if not files:
        return []
    files = files if isinstance(files, list) else [files]
    return [f if isinstance(f, str) else getattr(f, "name", None) or f.get("path") for f in files]


def process(files, history: list, request: gr.Request):
    paths = _paths(files)
    video = next((p for p in paths if Path(p).suffix.lower() in VIDEO_EXT), None)
    pdf = next((p for p in paths if Path(p).suffix.lower() == ".pdf"), None)
    busy = gr.UploadButton(value=None, interactive=False, label="정리하는 중...")
    ready = gr.UploadButton(value=None, interactive=True, label="📎  강의 영상 · PDF 올리기")

    if paths:  # 올린 파일은 큰 미리보기 대신 이름만 간단히 보여준다
        names = [("🎬 " if Path(p).suffix.lower() in VIDEO_EXT else "📄 ") + Path(p).name for p in paths]
        history = history + [{"role": "user", "content": "  \n".join(names)}]
    if not video and not pdf:
        history.append({"role": "assistant", "content": "강의 영상(mp4 등)이나 PDF 파일을 올려 주세요."})
        yield history, ready
        return
    if not get_settings().api_key:
        history.append({"role": "assistant", "content": "서버에 Gemini API 키가 설정되지 않았어요. 관리자에게 문의해 주세요."})
        yield history, ready
        return
    if video:
        try:
            minutes = get_duration(video) / 60
        except Exception:
            minutes = 0
        if minutes > limits.MAX_VIDEO_MINUTES:
            history.append({"role": "assistant", "content":
                            f"영상이 {minutes:.0f}분이에요. {limits.MAX_VIDEO_MINUTES:g}분 이하 영상만 정리할 수 있어요."})
            yield history, ready
            return

    user = limits.client_id(request)
    blocked = limits.try_acquire(user)
    if blocked:
        history.append({"role": "assistant", "content": blocked})
        yield history, ready
        return

    status = {"role": "assistant", "content": "",
              "metadata": {"title": "정리하는 중...", "status": "pending"}}
    history.append(status)
    yield history, busy

    q: queue.Queue = queue.Queue()
    box: dict = {}

    def work():
        try:
            box["res"] = run(video_path=video, pdf_path=pdf, mode="auto",
                             title=Path(video or pdf).stem, on_log=q.put)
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
        yield history, busy

    if "err" in box:
        limits.release(user)  # 실패한 건 사용 횟수에서 빼준다
        status["metadata"] = {"title": "정리 실패", "status": "done"}
        history.append({"role": "assistant",
                        "content": f"⚠️ 처리 중 문제가 생겼어요. 잠시 후 다시 올려 주세요.\n\n```\n{box['err']}\n```"})
    else:
        res = box["res"]
        status["metadata"] = {"title": "정리 완료", "status": "done"}
        history.append({"role": "assistant", "content": res.summary_md})
        history.append({"role": "assistant", "content": {"path": str(res.zip_path)}})
    yield history, ready


with gr.Blocks(title="강의 정리 도우미", fill_height=True) as demo:
    chatbot = gr.Chatbot(elem_id="chat", show_label=False, container=False,
                         placeholder=WELCOME, scale=1, buttons=[],
                         allow_file_downloads=True)
    upload = gr.UploadButton("📎  강의 영상 · PDF 올리기", elem_id="upload",
                             file_types=["video", ".pdf"], file_count="multiple",
                             variant="secondary")
    gr.HTML(f'<div id="hint">1인당 하루 {limits.PER_USER_DAILY}회 · 영상 {limits.MAX_VIDEO_MINUTES:g}분 · '
            f'{limits.MAX_UPLOAD_MB}MB 이하 · AI 정리본은 틀릴 수 있어요</div>')

    # 같은 파일을 다시 올려도 인식되도록, 처리가 끝나면 파일 선택칸을 비운다.
    upload.upload(process, [upload, chatbot], [chatbot, upload]).then(
        None, None, None,
        js="() => document.querySelectorAll('input[type=file]').forEach(i => i.value = '')")


if __name__ == "__main__":
    password = os.getenv("APP_PASSWORD")
    port = os.getenv("PORT")  # Render 등 배포 서버가 정해주는 포트
    demo.queue(default_concurrency_limit=2).launch(
        server_name="0.0.0.0" if port else None,
        server_port=int(port) if port else None,
        theme=THEME, css=CSS,
        auth=("user", password) if password else None,
        auth_message="비밀번호를 입력하세요 (아이디: user)",
        allowed_paths=[str(Path(get_settings().output_dir).resolve())],
        max_file_size=f"{limits.MAX_UPLOAD_MB}mb",
    )
