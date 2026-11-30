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
4. 환경변수 입력
   - `GEMINI_API_KEY`: Gemini API 키
   - `APP_PASSWORD`: 접속 비밀번호 (로그인 아이디는 `user`)
5. **Apply** → 빌드가 끝나면 `https://lecture-summarizer-xxxx.onrender.com` 주소가 생깁니다.

> ⚠️ 주소는 누구나 접속할 수 있으므로 `APP_PASSWORD`를 꼭 설정하세요.
> 비워두면 아무나 내 Gemini 무료 한도를 쓸 수 있습니다.

## 2. 코드 수정 후 다시 배포

현재 서비스는 공개 저장소 주소로 연결되어 있어 **자동 배포가 꺼져 있습니다.**
main 브랜치에 push(또는 PR merge)한 뒤 Render 서비스 화면의 **Manual Deploy → Deploy latest commit**을 누르면 반영됩니다.
(Render에 GitHub 계정을 연결하면 push할 때마다 자동으로 배포되게 바꿀 수 있습니다.)

## 참고

- 무료 서비스는 15분 동안 접속이 없으면 잠들고, 다음 접속 때 깨어나느라 1분 정도 걸립니다.
- 서버 저장공간은 재시작하면 지워집니다. 정리본은 그때그때 zip으로 내려받으세요.
- 올린 영상·PDF는 분석을 위해 Gemini 서버로 전송됩니다(무료 등급은 Google 제품 개선에 쓰일 수 있음).
- 아주 큰 영상은 업로드 자체가 오래 걸리니, 발표 시연은 10~20분 분량 영상을 추천합니다.
