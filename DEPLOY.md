# 배포 방법 — Render (무료)

GitHub 저장소를 Render에 연결하면 `render.yaml` 설정대로 무료 웹 서비스가 만들어집니다.

## 무료 서버에 맞춘 점

Render 무료 플랜은 메모리가 512MB라서 배포판은 아래처럼 동작합니다. 로컬 실행(`python app.py`)은 영향 없이 모든 기능을 씁니다.

| 항목 | 배포판 | 이유 |
|---|---|---|
| 패키지 | `requirements-deploy.txt` (torch·transformers 제외) | Whisper 모델이 메모리에 안 들어감 |
| 받아쓰기(Whisper) | 꺼짐 (`ENABLE_TRANSCRIPT=0`) | 위와 같음. 자동 모드는 영상 → 음성 순으로만 시도 |
| 화면 전환 감지 | 음성 방식으로 넘어간 구간만 (`SLIDE_DETECTION=fallback`) | CPU가 약해서 긴 영상 전체 감지는 오래 걸림 |

## 1. 서비스 만들기

1. https://render.com → **GitHub로 가입/로그인**
2. 대시보드 → **New** → **Blueprint**
3. `lecture-summarizer` 저장소 선택 → `render.yaml`을 읽어 서비스 설정이 자동으로 채워짐
4. 환경변수 `GEMINI_API_KEY`에 Gemini API 키 입력 (선택: `GROQ_API_KEY`에 Groq 키를 넣으면 음성 받아쓰기를 Groq가 맡고, Gemini 사용량이 바닥나면 Groq가 대신 정리·대화)
5. **Apply** → 빌드가 끝나면 `https://lecture-summarizer-xxxx.onrender.com` 주소가 생깁니다.

## 공개 사용 제한

로그인 없이 누구나 쓰는 대신, 무료 한도를 한 사람이 다 쓰지 못하게 제한을 겁니다
(`lecture_summarizer/limits.py`, Render 환경변수로 조정 가능).

| 환경변수 | 기본값 | 뜻 |
|---|---|---|
| `PER_USER_DAILY_LIMIT` | 3 | 한 사람(IP)당 하루 정리 횟수 |
| `GLOBAL_DAILY_LIMIT` | 30 | 사이트 전체 하루 정리 횟수 |
| `MAX_VIDEO_MINUTES` | 60 | 영상 최대 길이(분) |
| `MAX_UPLOAD_MB` | 500 | 파일 최대 용량(MB) |

- 실패한 정리는 횟수에서 빠집니다. 날짜는 한국 시간 자정에 바뀝니다.
- 기록은 메모리에만 있어 서버가 재시작되면 초기화됩니다.
- 결제가 연결되지 않은 무료 등급 키라면 많이 쓰여도 요금은 나오지 않고, 한도가 차면 그날 분석만 멈춥니다.
- 비밀번호 로그인을 걸고 싶으면 환경변수 `APP_PASSWORD`를 추가하세요(아이디 `user`).

## 2. 코드 수정 후 다시 배포

현재 서비스는 공개 저장소 주소로 연결되어 있어 **자동 배포가 꺼져 있습니다.**
main 브랜치에 push(또는 PR merge)한 뒤 Render 서비스 화면의 **Manual Deploy → Deploy latest commit**을 누르면 반영됩니다.
(Render에 GitHub 계정을 연결하면 push할 때마다 자동으로 배포되게 바꿀 수 있습니다.)

## 참고

- 무료 서비스는 15분 동안 접속이 없으면 잠들고, 다음 접속 때 깨어나느라 1분 정도 걸립니다.
- 서버 저장공간은 재시작하면 지워집니다. 정리본은 그때그때 zip으로 내려받으세요.
- 올린 영상·PDF는 분석을 위해 Gemini 서버로 전송됩니다(무료 등급은 Google 제품 개선에 쓰일 수 있음).
- 아주 큰 영상은 업로드 자체가 오래 걸리니, 발표 시연은 10~20분 분량 영상을 추천합니다.
