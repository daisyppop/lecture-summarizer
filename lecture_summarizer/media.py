"""[담당 B] 영상 길이 확인, 구간 분할, 음성 추출 (ffmpeg)."""
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Chunk:
    index: int
    path: Path
    start: float  # 전체 영상 기준 시작(초)
    end: float    # 전체 영상 기준 끝(초)


def ffmpeg_bin() -> str:
    """시스템 ffmpeg가 없으면 imageio-ffmpeg에 포함된 실행파일을 사용한다."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _run(args: list[str]) -> None:
    result = subprocess.run([ffmpeg_bin(), "-hide_banner", "-loglevel", "error", *args],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg 실패: {result.stderr.strip()}")


def get_duration(path: str | Path) -> float:
    """영상/음성 길이(초)."""
    result = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)],
                            capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not m:
        raise ValueError(f"영상 길이를 읽을 수 없습니다: {path}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def split_video(path: str | Path, out_dir: Path, chunk_sec: float) -> list[Chunk]:
    """영상을 chunk_sec 단위로 자른다. 재인코딩 없이(-c copy) 자르므로 빠르지만
    경계가 키프레임에 맞춰 몇 초 어긋날 수 있다."""
    path = Path(path)
    duration = get_duration(path)
    if duration <= chunk_sec:
        return [Chunk(0, path, 0.0, duration)]

    out_dir.mkdir(parents=True, exist_ok=True)
    chunks, start, i = [], 0.0, 0
    while start < duration - 1:
        end = min(start + chunk_sec, duration)
        out = out_dir / f"chunk_{i:02d}{path.suffix}"
        _run(["-y", "-ss", f"{start:.2f}", "-i", str(path), "-t", f"{end - start:.2f}",
              "-c", "copy", "-avoid_negative_ts", "make_zero", str(out)])
        chunks.append(Chunk(i, out, start, end))
        start, i = end, i + 1
    return chunks


def extract_audio(video: str | Path, out_path: Path, wav: bool = False) -> Path:
    """영상에서 음성만 추출한다. Gemini 전송용은 mp3, Whisper용은 16kHz wav."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    codec = ["-c:a", "pcm_s16le"] if wav else ["-b:a", "64k"]
    _run(["-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", *codec, str(out_path)])
    return out_path


def fmt_time(sec: float) -> str:
    sec = int(sec)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
