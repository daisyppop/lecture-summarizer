# 팀 협업 가이드

교수님 채점 기준 요약:
- **main 브랜치**만 채점합니다.
- **commit이 한 번도 없는 팀원은 그 팀원만 0점**입니다.
- 조장이 혼자 다 올리지 말고, **각자 Pull Request → 조장이 승인(merge)** 하는 방식으로 진행합니다.
- **제출 마감(12/13 23:59) 이후 repository 수정 금지** (발견 시 0점).

## 역할 분담

| 담당 | 파일 | 할 일 |
|---|---|---|
| A (조장) | `pipeline.py`, `app.py`, `README.md` | 전체 흐름 연결, 웹 화면, README·데모 이미지, PR 승인 |
| B | `media.py` | 영상 길이·용량 확인, 구간 분할, 음성 추출 테스트 및 개선 |
| C | `transcribe.py` | Whisper 받아쓰기, 모델 크기별 속도 비교, 한국어 정확도 확인 |
| D | `slides.py`, `gemini.py`, `prompts.py` | 화면 전환 감지 기준값 조정, 프롬프트 개선, 한도 초과 대응 |

3명이면 C와 D를 한 사람이 맡습니다.

### 각자 해볼 만한 개선 거리 (commit 거리)
- B: 구간 경계에 30초 정도 겹침(overlap) 넣기, 유튜브 링크 입력 지원
- C: `whisper-base`/`small` 속도·정확도 비교표를 README에 추가
- D: 강의 종류별로 `change_ratio` 기준값 조정, 비슷한 캡처 중복 제거
- A: 결과 페이지 꾸미기, PDF만 올렸을 때 동작 확인, 데모 gif 제작

## 작업 순서 (Pull Request 방식)

```bash
# 1. 처음 한 번: 저장소 받기 (조장이 collaborator로 초대하거나, fork 후 clone)
git clone https://github.com/<조장아이디>/lecture-summarizer.git
cd lecture-summarizer

# 2. 작업 전 항상 최신 main 받기
git checkout main
git pull origin main

# 3. 내 브랜치 만들기 (이름 예: feature/media-overlap)
git checkout -b feature/<작업내용>

# 4. 작업 후 commit (작게 자주!)
git add lecture_summarizer/media.py
git commit -m "media: 구간 경계 30초 겹치기 추가"

# 5. GitHub에 올리기
git push origin feature/<작업내용>
```

6. GitHub 저장소 화면에서 **Compare & pull request** → 무엇을 바꿨는지 적고 생성
7. 조장이 확인 후 **Merge**

### 주의
- `.env`(API 키)는 절대 commit하지 마세요. `git status`로 확인!
- 강의 영상, 결과물(`outputs/`)도 올리지 않습니다.
- commit 메시지는 `파일/기능: 무엇을 했는지` 형식으로 적어 주세요.

## 참고
- Pull request: https://docs.github.com/en/pull-requests/collaborating-with-pull-requests
- 제출물: GitHub 주소 + 팀원 목록(조장 표기) txt, 본인 아이디가 보이는 commit 내역 스크린샷 → 압축해서 15주차 과제방에 **개인별** 제출
