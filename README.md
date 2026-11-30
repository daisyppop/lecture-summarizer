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

- **큰 영상도 일단 받는다 (브라우저에서 먼저 줄이기)**: 영상을 통째로 올리지 않고 사용자 컴퓨터에서
  - 소리: mp4 안의 AAC 오디오를 **재인코딩 없이 그대로 꺼냄** ([mp4box.js](https://github.com/gpac/mp4box.js)) → 원본의 5~10% 크기
  - 화면: 영상을 훑으며 **화면이 바뀐 순간만 캡처** (정지 화면·같은 슬라이드 구간은 버림)
  - 예) 2시간·1.3GB 영상 → 소리 112MB + 캡처 150장(3.5MB), 브라우저 처리 약 36초
- **짧은 영상은 그대로**: 10분·150MB 이하는 원본을 Gemini에 보내 화면과 소리를 직접 분석
- **Groq 함께 쓰기(선택)**: `GROQ_API_KEY`를 넣으면 음성은 Groq Whisper가 받아 적고 Gemini는 화면·정리만 맡아 사용량을 아낌. Gemini 하루 한도가 바닥나면 정리·대화도 Groq가 대신함
- **브라우저가 못 줄이는 영상(mp4가 아님 등)**: 원본을 받아 서버에서 소리만 복사 추출(재인코딩 없음)하고, 키프레임만 디코딩해 바뀐 화면을 OpenCV로 골라냄
- **긴 강의는 나눠서 동시에**: 40분 단위로 소리를 잘라(재인코딩 없음) 최대 3개 구간을 동시에 분석한 뒤 합침
- **PDF 연결**: 강의자료를 먼저 요약해 두고 정리본에 'p.N' 페이지로 연결
- **무료 API 대응**: 모델이 바쁘거나 응답이 없으면 다른 모델로 즉시 전환, 요청 간격 조절·재시도
- **📌 수업 중 공지 · 시험 · 과제**: 요약과 별도로, 음성 전체에서 교수가 *실제로 말한* 시험·과제·공지·강조 발언만 찾는 요청을 동시에 보내 정리본 맨 위에 시간순으로 붙임 (AI가 추측한 내용은 넣지 않음, 들은 말 인용 포함)
- **최종 정리본**: 수업 중 공지·시험·과제 / 한눈에 보기 / 주제별 정리(타임스탬프·페이지, 시험 언급 ⭐) / 핵심 개념
- **정리한 강의로 대화**: 정리가 끝나면 입력창에 질문(예: "과제 마감이 언제야?")을 쓰고 Enter. 정리본·시간대별 상세 메모·공지 목록을 근거로 답이 실시간으로 흘러나옴 (근거 시각 표시, 자료에 없으면 없다고 답함)

## 처리 흐름

```
[브라우저]  영상 ─┬─ 짧은 영상 ───────────────────────────────▶ 원본 업로드
                 ├─ mp4box.js: AAC 소리 그대로 추출 ─┐
                 └─ <video>+canvas: 바뀐 화면만 캡처 ─┴──────▶ 소리 + 캡처 업로드
[서버]      PDF ─▶ Gemini 페이지별 요약 ─────────────────────────────┐
            소리(+캡처) ─▶ 40분 이하: 한 번에 정리 ─────────────────────┼─▶ summary.md + zip
                        └▶ 더 길면: 구간 분할 → 동시 분석 → 합치기 ─────┘
            원본(못 줄인 영상) ─▶ ffmpeg 소리 복사 + 키프레임 → OpenCV 중복 제거 ─▶ 위와 동일
```

## 사용한 패키지

| 패키지 | 용도 |
|---|---|
| [google-genai](https://pypi.org/project/google-genai/) | Gemini API (영상·음성·PDF 분석, 최종 취합) |
| [Groq API](https://console.groq.com/docs) (httpx로 호출) | Whisper 음성 받아쓰기, Gemini 사용량 소진 시 정리·대화 대체 |
| [pypdf](https://pypi.org/project/pypdf/) | 강의자료 PDF 페이지별 원문 추출 (대화 근거) |
| [opencv-python-headless](https://pypi.org/project/opencv-python-headless/) | 바뀐 화면만 골라내기(중복 화면 제거) |
| [mp4box.js](https://github.com/gpac/mp4box.js) (`static/`에 포함) | 브라우저에서 mp4의 소리를 재인코딩 없이 추출 |
| [transformers](https://huggingface.co/docs/transformers) + [torch](https://pytorch.org/) | Whisper 음성 인식 (Gemini가 소리를 못 받을 때 대체, 로컬 실행용) |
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

**강의 영상 · PDF 올리기** 버튼으로 파일을 고르거나 화면에 끌어다 놓으면 바로 정리가 시작됩니다.
분석 과정을 실시간으로 보여준 뒤 정리본과 다운로드 파일(zip)을 대화창에 보내 줍니다.
큰 영상은 브라우저에서 자동으로 줄여서 올리고, API 키는 서버의 `.env`/환경변수 값을 씁니다.

인터넷에 배포하는 방법은 [DEPLOY.md](DEPLOY.md)를 참고하세요 (Render 무료 플랜).

명령줄로도 쓸 수 있습니다.

```bash
python cli.py lecture.mp4 --pdf slides.pdf --mode auto --title "14주차 OpenCV"
```

결과는 `outputs/<날짜_시간>/`에 저장됩니다: `summary.md`(최종 정리본), `pdf_summary.md`, `note_XX.md`(구간별 메모), `slides/`(화면 캡처), 그리고 전체를 묶은 zip.

### 분석 방식

| 방식 | 보내는 것 | 특징 |
|---|---|---|
| `auto` (기본) | 짧으면 영상 그대로, 길면 소리 + 바뀐 화면 | 가장 빠른 길을 자동 선택 |
| `video` | 영상(화면+소리)을 그대로 | 짧은 영상에서 화면 정보가 가장 풍부함 |
| `audio` | 소리 + 바뀐 화면 캡처 | 길이와 상관없이 가장 가볍고 빠름 |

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
├── static/
│   ├── client.js             # 브라우저에서 영상 줄이기 (소리 추출, 바뀐 화면 캡처)
│   ├── mp4box.bundle.js      # mp4box.js 2.6.0 (esbuild로 한 파일로 묶음)
│   └── style.css             # 화면 디자인
├── cli.py                    # 명령줄 실행
├── lecture_summarizer/
│   ├── config.py             # .env 설정 읽기
│   ├── limits.py             # 공개 배포용 사용량 제한
│   ├── media.py              # ffmpeg: 소리 복사 추출, 키프레임 추출, 구간 분할
│   ├── slides.py             # OpenCV: 바뀐 화면만 남기기
│   ├── transcribe.py         # Huggingface Whisper 받아쓰기
│   ├── gemini.py             # Gemini 호출, 재시도, 파일 업로드, 하루 한도 감지
│   ├── groq.py               # Groq Whisper 받아쓰기·글 정리·대화 (Gemini 대체)
│   ├── prompts.py            # 프롬프트
│   ├── chat.py               # 정리한 강의 자료를 근거로 질문에 답하기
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
