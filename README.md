# Lecture Summarizer

**From a one-hour lecture recording to today's submission file.**

강의 영상과 강의자료를 올리면, 교수가 실제로 말한 시험·과제·실습 지시를 찾아내고
그 조건대로 작성한 제출용 실습 파일까지 만들어 주는 웹 도구입니다.

Demo: https://lecture-summarizer-tgsr.onrender.com
Repository: https://github.com/daisyppop/lecture-summarizer
Author: 김상우 (Gachon University, Computer Engineering) / Open Source SW Term Project

![Start screen](docs/screenshot.png)

---

## Overview

| Input | Output |
|---|---|
| Lecture video or audio (any length, up to 5 hours) | **Submission file** — 교수가 제출하라고 한 실습을 지시 조건대로 작성한 txt |
| Lecture material: PDF, PPTX, DOCX, HWP/HWPX, XLSX, TXT, images | **Key instructions** — 시험, 과제, 실습, 강조, 공지 (시각, 원문 인용, 당시 화면, 마감, 제출 방법) |
| Optional request in plain text (e.g. initials for naming rules) | **Summary** — 주제별 정리와 핵심 개념 |
| | **Grounded Q&A** — 받아쓰기, 화면 내용, 강의자료를 근거로 한 대화 |

## Motivation

기존의 대형 AI 모델은 긴 영상이나 대용량 파일을 입력받기 어렵고, 처리하더라도 많은 토큰과 시간이 소요됩니다.
또한 수강생에게 실질적으로 중요한 정보는 시험 범위나 과제 제출 방식처럼 교수가 **구두로만 전달하는 지시**인데,
일반적인 요약은 전체 내용 압축에 치중하여 이러한 지시를 누락합니다.

This project addresses both problems:

- **Any size** — 무거운 처리는 브라우저에서, 서버에는 수 MB만 올립니다.
- **Spoken, not guessed** — 추측이 아닌 교수의 실제 발언만 근거로 지시를 추출하고, 원문과 다시 대조합니다.
- **Ready to submit** — 추출한 조건을 그대로 반영해 바로 제출할 수 있는 파일을 생성합니다.

## How It Works

```mermaid
flowchart LR
    subgraph Browser
        A[Lecture video] --> B[Demux<br/>MP4 / MPEG-TS]
        B --> C[Audio<br/>Opus 16 kHz mono]
        B --> D[Keyframes<br/>scene change only]
    end
    subgraph Server
        C --> E[Speech-to-text<br/>Whisper]
        D --> F[Screen captions<br/>Gemini]
        M[Lecture material<br/>PDF, PPTX, HWP ...] --> G[Pages]
        E --> H[Lecture record]
        F --> H
        G --> H
        H --> I[Instruction extraction]
        I --> J[Verification<br/>against transcript]
        J --> K[Submission file]
        J --> L[Summary]
        H --> N[Grounded Q&A]
    end
```

1. **Client-side compression** — MP4(mp4box.js)과 MPEG-TS(자체 구현)에서 음성을 재인코딩 없이 꺼내고, WebCodecs로 16 kHz mono Opus로 다시 압축합니다. 화면은 장면이 바뀐 키프레임만 남깁니다.
2. **Transcription** — 음성을 약 15분 구간으로 나눠 Groq Whisper로 동시에 받아씁니다.
3. **Screen understanding** — 화면 캡처의 글, 코드, 수식, 표, 필기를 글로 옮기고 강의자료의 쪽 번호와 맞춥니다.
4. **Instruction extraction** — 시험·과제·실습·강조·공지 발언을 찾고, 단서 구간을 원문과 다시 대조해 거짓 항목을 제거하고 마감·제출 방법을 보완합니다.
5. **Submission** — 지정된 원본 코드, 변경·제외 조건, 이름 규칙(예: 객체 이름을 본인 이니셜로)을 반영해 제출 파일을 작성합니다.

## Results

Measured on a real 78-minute lecture recording (MPEG-TS, 659 MB).

| | Before | After |
|---|---|---|
| Upload size | 659 MB (original file) | about 12 MB (audio) + screenshots |
| Server processing | about 4 min 30 s | about 30 s |

개선 전에는 서버의 화면 추출과 음성 재인코딩이 대부분의 시간을 차지했습니다. 두 단계를 브라우저로 옮겨 서버에서 제거했습니다.
After 수치는 검증(4단계)과 제출 파일 생성(5단계)을 추가하기 전에 측정한 값이며, 두 단계를 포함하면 수십 초가 더 걸립니다.

## Tech Stack

| Area | Tools |
|---|---|
| Web | Gradio 6.32, FastAPI 0.165, Uvicorn 0.54 |
| Browser media | mp4box.js 2.6, WebCodecs (AudioEncoder, VideoDecoder) |
| AI | Gemini API (google-genai 3.6), Groq API (httpx 0.29) |
| Media | imageio-ffmpeg 0.6, OpenCV 5.0, Pillow 12.3, NumPy 2.5 |
| Documents | pypdf 6.17, python-pptx 1.0, python-docx 1.2, openpyxl 3.1, olefile 0.47 |
| Hosting | Render (free plan) |

| Task | Model |
|---|---|
| Speech-to-text | Groq `whisper-large-v3` |
| Captions, extraction, summary, Q&A | Gemini `gemini-3.5-flash-lite` |
| Submission file | Gemini `gemini-3.6-flash` (falls back to Flash-Lite after the daily limit) |

정확도가 중요한 단계는 모델의 thinking level을 높이고 seed를 고정했습니다. Gemini 사용량이 소진되면 Groq 언어 모델로 대체합니다.

## Getting Started

Requires Python 3.10+.

```bash
git clone https://github.com/daisyppop/lecture-summarizer.git
cd lecture-summarizer
pip install -r requirements.txt
cp .env.example .env      # set GEMINI_API_KEY and GROQ_API_KEY
python app.py             # http://127.0.0.1:7860
```

- API keys: [Google AI Studio](https://aistudio.google.com/), [Groq Console](https://console.groq.com/keys). `.env` is not committed.
- CLI: `python cli.py lecture.mp4 --pdf slides.pdf`
- Deploy (Render): start command `python app.py`, set `GEMINI_API_KEY` and `GROQ_API_KEY`, packages in `requirements-deploy.txt`.

## Project Structure

```
app.py                      Web UI, request handling, link preview
cli.py                      Command-line entry
static/
  client.js                 File staging, upload, chat behavior
  fastmedia.js              MPEG-TS demux, keyframe capture, Opus encoding
lecture_summarizer/
  pipeline.py               End-to-end processing
  submission.py             Submission file generation
  documents.py              Lecture material conversion
  gemini.py, groq.py        API clients, retries, quota handling
  media.py, slides.py       Audio splitting, scene detection (server fallback)
  chat.py, prompts.py       Grounded Q&A, prompts
```

## Limitations

- 결과의 정확도는 음성 인식 품질에 의존합니다. 잡음이 많거나 발음이 불분명한 구간에서는 발언을 놓칠 수 있습니다.
- 구형 오피스 형식(ppt, doc, xls)은 지원하지 않습니다.

## References

- Gemini API — https://ai.google.dev/gemini-api/docs
- Groq Speech-to-Text — https://console.groq.com/docs/speech-to-text
- Gradio — https://www.gradio.app/docs
- mp4box.js — https://github.com/gpac/mp4box.js
