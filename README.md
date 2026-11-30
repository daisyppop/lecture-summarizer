# 🎓 Lecture Summarizer — 긴 강의 영상도 한 번에 정리하기

긴 강의 영상은 Gemini에 한 번에 올리거나 요약하기 어렵습니다.
이 프로그램은 영상을 **구간별로 나눠 분석한 뒤 하나의 정리본으로 합쳐** 줍니다.
강의자료 PDF를 함께 올리면 슬라이드 페이지와 연결해서 정리합니다.

> 2026-2 가천대학교 오픈소스SW 텀프로젝트 · N조

![화면](docs/screenshot.png)

**배포 주소:** https://lecture-summarizer-tgsr.onrender.com (로그인 없이 바로 사용, 1인당 하루 3회)

> 무료 서버라 한동안 접속이 없으면 잠들어서, 처음 열 때 1분 정도 걸릴 수 있습니다.

<!-- 실제 강의로 돌린 데모: docs/demo.gif 를 추가하고 아래 줄 주석을 해제하세요 -->
<!-- ![demo](docs/demo.gif) -->

## 주요 기능

- **PDF + 영상 동시 분석**: 강의자료를 먼저 요약해 두고, 영상 구간 분석 때 참고 자료로 붙입니다.
- **긴 영상 자동 분할**: 일정 길이 이상이면 ffmpeg로 잘라서 구간별로 분석합니다.
- **화면 + 설명 강의 대응**: OpenCV로 화면 전환(슬라이드 넘김)을 감지해 캡처합니다.
  음성만 보내는 경우에도 캡처 이미지를 같이 보내 화면 정보를 살립니다.
- **무료 API 한도 대응**: 영상 → 음성 → 받아쓰기(Whisper) 순으로 자동 대체하고,
  요청 간격 조절과 재시도로 무료 등급 한도 초과(429 오류)에 대응합니다.
- **최종 정리본**: 한눈에 보기 / 주제별 정리(타임스탬프·페이지 참조) / 핵심 개념 / 시험 힌트 / 예상 문제

## 처리 흐름

```
PDF ──▶ [Gemini] 페이지별 요약 ────────────────────────────┐
                                                           ▼
영상 ─▶ [OpenCV] 화면 전환 감지·캡처 ─▶ [ffmpeg] 구간 분할 ─▶ 구간별 분석 ─▶ [Gemini] 최종 취합 ─▶ summary.md
                                                        │
                              ① 영상 그대로 (저해상도)  │  실패 시
                              ② 음성 + 화면 캡처        │  다음 방식으로
                              ③ Whisper 받아쓰기 + 캡처 ┘
```

## 사용한 패키지

| 패키지 | 용도 |
|---|---|
| [google-genai](https://pypi.org/project/google-genai/) | Gemini API (영상·음성·PDF 분석, 최종 취합) |
| [opencv-python-headless](https://pypi.org/project/opencv-python-headless/) | 화면 전환 감지, 슬라이드 캡처 |
| [transformers](https://huggingface.co/docs/transformers) + [torch](https://pytorch.org/) | Whisper 음성 인식 |
| [imageio-ffmpeg](https://pypi.org/project/imageio-ffmpeg/) | ffmpeg 실행파일 (영상 분할, 음성 추출) |
| [gradio](https://www.gradio.app/) (6.x) | 대화형 웹 화면 |
| python-dotenv, soundfile, numpy | 설정, 오디오 읽기 |

정확한 버전은 `pip freeze`로 확인 후 이 표에 채워 주세요.

## 설치

Python 3.10 이상이 필요합니다.

```bash
git clone https://github.com/<조장아이디>/lecture-summarizer.git
cd lecture-summarizer
python -m venv .venv
# Windows: .venv\Scripts\activate   /   macOS·Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### API 키 설정

1. [Google AI Studio](https://aistudio.google.com/)에서 API 키를 발급받습니다.
2. `.env.example`을 복사해 `.env`로 이름을 바꾸고 키를 넣습니다.

```bash
cp .env.example .env    # Windows: copy .env.example .env
```

> ⚠️ `.env`는 `.gitignore`에 포함되어 있습니다. **API 키를 절대 커밋하지 마세요.**

## 실행

```bash
python app.py              # 웹 페이지 → http://127.0.0.1:7860
```

**📎 강의 영상 · PDF 올리기** 버튼으로 파일을 올리면 바로 정리가 시작됩니다.
분석 과정을 실시간으로 보여준 뒤 정리본과 다운로드 파일(zip)을 대화창에 보내 줍니다.
분석 방식은 자동(영상 → 실패 시 음성 → 받아쓰기)이고, API 키는 서버의 `.env`/환경변수 값을 씁니다.

인터넷에 배포하는 방법은 [DEPLOY.md](DEPLOY.md)를 참고하세요 (Render 무료 플랜).

명령줄로도 쓸 수 있습니다.

```bash
python cli.py lecture.mp4 --pdf slides.pdf --mode auto --title "14주차 OpenCV"
```

결과는 `outputs/<날짜_시간>/`에 저장됩니다: `summary.md`(최종 정리본), `pdf_summary.md`, `note_XX.md`(구간별 메모), `slides/`(화면 캡처), 그리고 전체를 묶은 zip.

### 분석 방식

| 방식 | 보내는 것 | 특징 |
|---|---|---|
| `auto` (기본) | 영상 → 실패 시 음성 → 받아쓰기 | 가장 정확한 방식부터 시도 |
| `video` | 영상(화면+음성), 저해상도 | 화면 정보가 가장 풍부함 |
| `audio` | 음성 + 화면 캡처 이미지 | 영상보다 토큰이 적게 듦 |
| `transcript` | Whisper 받아쓰기 텍스트 + 캡처 | 토큰 최소. 대신 컴퓨터에서 Whisper를 돌리므로 느릴 수 있음 |

## 무료 API 사용 시 참고

- 무료 등급은 분당·일일 요청 한도가 있습니다(수치는 Google AI Studio에서 확인).
  한도에 자주 걸리면 `.env`의 `REQUEST_INTERVAL_SEC`를 늘리거나 `CHUNK_MINUTES`를 키워 요청 수를 줄이세요.
- 무료 등급에서 보낸 데이터는 Google 제품 개선에 사용될 수 있으니 민감한 자료는 넣지 마세요.
- 영상 분할은 재인코딩 없이 자르기 때문에 구간 경계가 몇 초 어긋날 수 있습니다.
- 저작권이 있는 강의 영상을 이 저장소에 올리지 마세요. 데모는 직접 녹화한 영상을 사용합니다.

## 폴더 구조

```
lecture-summarizer/
├── app.py                    # 대화형 웹 화면 (Gradio)
├── cli.py                    # 명령줄 실행
├── lecture_summarizer/
│   ├── config.py             # .env 설정 읽기
│   ├── limits.py             # 공개 배포용 사용량 제한
│   ├── media.py              # ffmpeg: 길이 확인, 분할, 음성 추출
│   ├── slides.py             # OpenCV: 화면 전환 감지
│   ├── transcribe.py         # Huggingface Whisper 받아쓰기
│   ├── gemini.py             # Gemini 호출, 재시도, 파일 업로드
│   ├── prompts.py            # 프롬프트
│   └── pipeline.py           # 전체 처리 흐름
├── docs/screenshot.png
├── requirements.txt          # 전체 기능 (로컬 실행용)
├── requirements-deploy.txt   # 무료 배포 서버용 경량 버전 (받아쓰기 제외)
├── render.yaml               # Render 배포 설정
├── .env.example
├── DEPLOY.md                 # 배포 방법
└── CONTRIBUTING.md           # 팀원 역할·협업 방법
```

## 참고 자료

- Gemini API — Video understanding: https://ai.google.dev/gemini-api/docs/video-understanding
- Gemini API — Document understanding: https://ai.google.dev/gemini-api/docs/document-processing
- Gemini API — Rate limits: https://ai.google.dev/gemini-api/docs/rate-limits
- Hugging Face — Whisper: https://huggingface.co/openai/whisper-small
- OpenCV 문서: https://docs.opencv.org/
<!-- 참고한 블로그·영상·코드가 있으면 반드시 여기에 추가하세요 -->

## 팀원

| 이름 | 역할 |
|---|---|
| (조장) | 전체 흐름(pipeline), 웹 페이지(app), README |
| | 영상 분할·음성 추출 (media) |
| | Whisper 받아쓰기 (transcribe) |
| | 화면 전환 감지(slides), Gemini 호출·프롬프트 (gemini, prompts) |
