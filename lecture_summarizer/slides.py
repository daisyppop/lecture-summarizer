"""[담당 D] OpenCV로 화면 전환(슬라이드 넘김)을 감지해 캡처한다.

음성만 보내는 모드에서도 이 캡처 이미지를 같이 보내서
'화면을 보며 설명하는' 강의의 화면 정보를 살린다.
"""
from dataclasses import dataclass
from pathlib import Path

import cv2


@dataclass
class SlideFrame:
    time: float  # 전체 영상 기준(초)
    path: Path


def detect_slides(video_path: str | Path, out_dir: Path,
                  offset: float = 0.0,
                  sample_sec: float = 1.0,
                  pixel_threshold: int = 25,
                  change_ratio: float = 0.12,
                  min_gap_sec: float = 5.0) -> list[SlideFrame]:
    """sample_sec 간격으로 프레임을 보고, 이전 샘플과 비교해 화면의
    change_ratio 이상이 바뀌면 새 슬라이드로 판단해 저장한다.
    offset: 잘린 구간 영상을 넣을 때 전체 영상 기준 시작 시각(초)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"영상을 열 수 없습니다: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(int(round(fps * sample_sec)), 1)
    prev, last_saved, slides, idx = None, -1e9, [], 0

    while cap.grab():
        if idx % step == 0:
            ok, frame = cap.retrieve()
            if ok:
                t = offset + idx / fps
                small = cv2.cvtColor(cv2.resize(frame, (160, 90)), cv2.COLOR_BGR2GRAY)
                if prev is None:
                    changed = True
                else:
                    diff = cv2.absdiff(small, prev)
                    changed = (diff > pixel_threshold).mean() > change_ratio
                if changed and t - last_saved >= min_gap_sec:
                    path = out_dir / f"slide_{int(t):05d}s.jpg"
                    cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    slides.append(SlideFrame(t, path))
                    last_saved = t
                prev = small
        idx += 1

    cap.release()
    return slides


def dedupe_frames(items: list[tuple[float, Path]], out_dir: Path,
                  pixel_threshold: int = 30, change_ratio: float = 0.03,
                  max_frames: int = 150) -> list[SlideFrame]:
    """일정 간격으로 뽑은 화면 중 직전에 남긴 화면과 달라진 것만 남긴다(정지 화면·같은 슬라이드 제거)."""
    kept: list[SlideFrame] = []
    prev = None
    for t, p in items:
        img = cv2.imread(str(p))
        if img is None:
            continue
        small = cv2.cvtColor(cv2.resize(img, (64, 36)), cv2.COLOR_BGR2GRAY)
        if prev is None or (cv2.absdiff(small, prev) > pixel_threshold).mean() > change_ratio:
            dst = out_dir / f"frame_{int(t):06d}.jpg"
            Path(p).replace(dst)
            kept.append(SlideFrame(t, dst))
            prev = small
    if len(kept) > max_frames:
        kept = [kept[round(i * (len(kept) - 1) / (max_frames - 1))] for i in range(max_frames)]
    return kept
