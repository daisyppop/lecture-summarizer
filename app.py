"""[담당 A] 대화형 웹 화면 (Gradio).

실행: python app.py → http://127.0.0.1:7860
- 입력창의 📎로 강의 영상·PDF를 첨부하고 요청사항을 적어 보내면
  분석 과정을 실시간으로 보여주고, 정리본과 다운로드 파일을 답장으로 보낸다.
- 배포 시 환경변수 APP_PASSWORD 를 설정하면 비밀번호 로그인이 걸린다.
"""
import os
import queue
import threading
from pathlib import Path

import gradio as gr

from lecture_summarizer.config import get_settings
from lecture_summarizer.pipeline import run

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
MODES = {
    "자동 (추천)": "auto",
    "영상 그대로": "video",
    "음성 + 화면 캡처": "audio",
    "받아쓰기 + 화면 캡처": "transcript",
}
if not get_settings().enable_transcript:  # 무료 서버 배포판: 받아쓰기 끔
    MODES.pop("받아쓰기 + 화면 캡처")

EXAMPLES = [
    {"text": "시험 대비 위주로 정리해줘"},
    {"text": "핵심 개념만 짧게 요약해줘"},
    {"text": "코드 설명 부분을 자세히 정리해줘"},
]

WELCOME = """
<div class="welcome">
  <div class="logo">✦</div>
  <h1>어떤 강의를 정리할까요?</h1>
  <p>강의 영상과 강의자료 PDF를 첨부해 주세요.<br>긴 영상도 구간별로 나눠 분석한 뒤 하나의 정리본으로 만들어 드려요.</p>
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
#topbar { display:flex; align-items:center; gap:8px; padding: 6px 4px 2px; font-weight:600; font-size:15px; opacity:.8; }
#chat { background: transparent !important; border: none !important; }
#chat .message-row.user-row .message,
#chat .user { background: #efece6 !important; border: none !important; border-radius: 18px !important; }
.dark #chat .user { background: #2e2d2a !important; }
#chat .bot, #chat .message-row.bot-row .message { background: transparent !important; border: none !important; box-shadow: none !important; }
#input { border: 1px solid #e3dfd8 !important; border-radius: 26px !important; background: #fff !important;
         box-shadow: 0 4px 20px rgba(0,0,0,.06) !important; padding: 6px 10px !important; }
.dark #input { background: #2a2927 !important; border-color: #3a3935 !important; }
#input textarea { font-size: 15px !important; }
.welcome { text-align:center; margin-top: 12vh; }
.welcome .logo { font-size: 34px; color: #5b5bd6; }
.welcome h1 { font-size: 30px; font-weight: 500; margin: 8px 0 12px; letter-spacing: -0.5px; }
.welcome p { opacity: .65; line-height: 1.7; }
#chat .examples { display:flex !important; flex-wrap:wrap; justify-content:center; gap:8px !important; }
#chat button.example { border: 1px solid #e3dfd8 !important; border-radius: 999px !important; background: #fff !important;
                       padding: 8px 16px !important; width: auto !important; min-height: 0 !important; }
#chat button.example:hover { background: #f3f1ec !important; }
.dark #chat button.example { background: #2a2927 !important; border-color: #3a3935 !important; }
#hint { text-align:center; font-size:12px; opacity:.5; margin-top:-4px; }
"""


def _paths(files) -> list[str]:
    return [f if isinstance(f, str) else (f.get("path") or f.get("name")) for f in files or []]


def respond(message: dict, history: list, mode_label: str, api_key: str):
    text = (message or {}).get("text", "").strip()
    paths = _paths((message or {}).get("files"))
    video = next((p for p in paths if Path(p).suffix.lower() in VIDEO_EXT), None)
    pdf = next((p for p in paths if Path(p).suffix.lower() == ".pdf"), None)

    history = history + [{"role": "user", "content": {"path": p}} for p in paths]
    if text:
        history.append({"role": "user", "content": text})

    if not video and not pdf:
        history.append({"role": "assistant",
                        "content": "📎 버튼으로 **강의 영상**이나 **강의자료 PDF**를 첨부해 주세요."})
        yield history, gr.MultimodalTextbox(value=None, interactive=True)
        return
    if not api_key and not get_settings().api_key:
        history.append({"role": "assistant",
                        "content": "Gemini API 키가 없어요. 왼쪽 **설정**에서 본인 키를 입력해 주세요."})
        yield history, gr.MultimodalTextbox(value=None, interactive=True)
        return

    # Claude/Gemini의 '생각 중' 박스처럼 접히는 진행 상황 메시지
    status = {"role": "assistant", "content": "",
              "metadata": {"title": "분석 중...", "status": "pending"}}
    history.append(status)
    yield history, gr.MultimodalTextbox(value=None, interactive=False)

    q: queue.Queue = queue.Queue()
    box: dict = {}
    title = Path(video or pdf).stem

    def work():
        try:
            box["res"] = run(video_path=video, pdf_path=pdf, mode=MODES[mode_label],
                             title=title, request=text, api_key=api_key or None,
                             on_log=q.put)
        except Exception as e:  # 오류는 대화창에 보여준다
            box["err"] = e
        finally:
            q.put(None)

    threading.Thread(target=work, daemon=True).start()
    lines: list[str] = []
    while (msg := q.get()) is not None:
        lines.append(msg)
        status["content"] = "\n".join(f"- {line.strip()}" for line in lines[-30:])
        status["metadata"]["title"] = msg.strip()[:60]
        yield history, gr.MultimodalTextbox(value=None, interactive=False)

    if "err" in box:
        status["metadata"] = {"title": "분석 실패", "status": "done"}
        history.append({"role": "assistant", "content": f"⚠️ 처리 중 문제가 생겼어요.\n\n```\n{box['err']}\n```"})
    else:
        res = box["res"]
        status["metadata"] = {"title": f"분석 완료 · 화면 캡처 {len(res.slides)}장", "status": "done"}
        history.append({"role": "assistant", "content": res.summary_md})
        history.append({"role": "assistant", "content": {"path": str(res.zip_path)}})
    yield history, gr.MultimodalTextbox(value=None, interactive=True)


def use_example(evt: gr.SelectData):
    return gr.MultimodalTextbox(value={"text": evt.value["text"], "files": []})


with gr.Blocks(title="강의 정리 도우미", fill_height=True) as demo:
    with gr.Sidebar(open=False, label="설정"):
        gr.Markdown("### 설정")
        mode = gr.Radio(list(MODES), value="자동 (추천)", label="분석 방식",
                        info="자동: 영상으로 먼저 분석하고, 실패하면 음성"
                             + (" → 받아쓰기" if len(MODES) == 4 else "") + " 순으로 시도")
        api_key = gr.Textbox(label="Gemini API 키", type="password",
                             placeholder="비워두면 서버에 설정된 키 사용",
                             info="입력한 키는 저장되지 않아요.")
        gr.Markdown("[API 키 발급받기 ↗](https://aistudio.google.com/apikey)\n\n"
                    "긴 영상은 몇 분 이상 걸릴 수 있어요.")

    gr.HTML('<div id="topbar">✦ 강의 정리 도우미</div>')
    chatbot = gr.Chatbot(elem_id="chat", show_label=False, container=False,
                         placeholder=WELCOME, examples=EXAMPLES, scale=1,
                         buttons=["copy"], allow_file_downloads=True)
    textbox = gr.MultimodalTextbox(
        elem_id="input", show_label=False, container=False,
        placeholder="요청사항을 입력하고 📎로 강의 영상·PDF를 첨부하세요",
        file_types=["video", ".pdf"], file_count="multiple", sources=["upload"],
        max_lines=6, autofocus=True)
    gr.HTML('<div id="hint">AI가 만든 정리본은 틀릴 수 있어요. 중요한 내용은 강의자료로 확인하세요.</div>')

    textbox.submit(respond, [textbox, chatbot, mode, api_key], [chatbot, textbox])
    chatbot.example_select(use_example, None, textbox)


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
    )
