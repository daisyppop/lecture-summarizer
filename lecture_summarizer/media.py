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


ADTS_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]


def adts_frames(path: str | Path) -> tuple[list[tuple[int, int]], int]:
    """AAC(ADTS) 파일의 프레임 위치 목록 [(시작 바이트, 길이)]과 샘플레이트.
    ADTS는 길이 정보가 없어 ffmpeg는 비트레이트로 어림하는데(10% 가까이 틀림),
    프레임 헤더를 직접 세면 정확한 길이와 자를 위치를 알 수 있다."""
    data = Path(path).read_bytes()
    frames, i, n, rate = [], 0, len(data), 0
    while i + 7 <= n:
        if data[i] != 0xFF or (data[i + 1] & 0xF6) != 0xF0:  # 동기 신호가 아니면 다음 바이트부터 다시 찾기
            i += 1
            continue
        length = ((data[i + 3] & 0x03) << 11) | (data[i + 4] << 3) | (data[i + 5] >> 5)
        if length < 7 or i + length > n:
            break
        if not rate:
            rate = ADTS_RATES[min((data[i + 2] >> 2) & 0x0F, 12)]
        frames.append((i, length))
        i += length
    return frames, rate or 44100


def get_duration(path: str | Path) -> float:
    """영상/음성 길이(초). AAC(ADTS)는 프레임을 세서 정확히 계산한다."""
    if Path(path).suffix.lower() == ".aac":
        frames, rate = adts_frames(path)
        if frames:
            return len(frames) * 1024 / rate
    result = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)],
                            capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not m:
        raise ValueError("파일을 읽을 수 없어요. 손상됐거나 지원하지 않는 형식일 수 있어요.")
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


GROQ_MAX_MB = 24  # Groq 무료 등급 파일 한도 25MB


def speech_file(src: str | Path, out_path: Path) -> Path:
    """받아쓰기(Groq)용 파일을 만든다. 무료 서버는 CPU가 매우 약해서 다시 인코딩하면 몇 분씩 걸리므로,
    25MB 안이면 소리를 그대로 m4a 상자에만 옮겨 담는다(재인코딩 없음, 1~2초).
    너무 클 때만 16kHz 모노 Opus로 줄인다."""
    src = Path(src)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    size_mb = src.stat().st_size / 1048576
    fmt = ["-f", "aac"] if src.suffix.lower() == ".aac" else []
    if size_mb <= GROQ_MAX_MB:
        if src.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg", ".flac", ".webm"):
            return src
        dst = out_path.with_suffix(".m4a")
        try:
            _run(["-y", *fmt, "-i", str(src), "-vn", "-c:a", "copy", "-movflags", "+faststart", str(dst)])
            return dst
        except RuntimeError:
            pass
    _run(["-y", *fmt, "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k",
          "-application", "voip", str(out_path)])
    return out_path


def fmt_time(sec: float) -> str:
    sec = int(sec)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# ---------- 큰 영상용: 재인코딩 없이 빠르게 줄이기 ----------

AUDIO_MIME = {".aac": "audio/aac", ".mp3": "audio/mp3", ".wav": "audio/wav", ".ogg": "audio/ogg",
              ".opus": "audio/ogg", ".flac": "audio/flac", ".m4a": "audio/aac", ".aiff": "audio/aiff"}


def audio_mime(path: str | Path) -> str:
    return AUDIO_MIME.get(Path(path).suffix.lower(), "audio/mpeg")


def audio_codec(path: str | Path) -> str:
    """첫 번째 오디오 스트림의 코덱 이름(예: aac, opus). 없으면 빈 문자열."""
    result = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)],
                            capture_output=True, text=True)
    m = re.search(r"Audio:\s*(\w+)", result.stderr)
    return m.group(1).lower() if m else ""


def extract_audio_fast(video: str | Path, out_dir: Path) -> Path:
    """영상에서 소리만 꺼낸다. AAC면 디코딩 없이 그대로 복사(수 초), 아니면 작은 mp3로 변환."""
    out_dir.mkdir(parents=True, exist_ok=True)
    codec = audio_codec(video)
    if not codec:
        raise RuntimeError("영상에 소리가 없습니다.")
    if codec == "aac":
        out = out_dir / "audio.aac"
        _run(["-y", "-i", str(video), "-vn", "-c:a", "copy", "-f", "adts", str(out)])
    else:
        out = out_dir / "audio.mp3"
        _run(["-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(out)])
    return out


def _split_adts(audio: Path, out_dir: Path, chunk_sec: float) -> list[Chunk]:
    """AAC(ADTS)는 프레임 경계에서 바이트를 그대로 잘라 붙인다. 빈 조각이나 깨진 조각이 생길 수 없다."""
    frames, rate = adts_frames(audio)
    per_chunk = max(1, int(chunk_sec * rate / 1024))
    total = len(frames)
    bounds, start = [], 0
    while start < total:
        end = min(start + per_chunk, total)
        if total - end < per_chunk * 0.25:  # 끝에 아주 짧게 남으면 앞 구간에 붙인다
            end = total
        bounds.append((start, end))
        start = end
    data = audio.read_bytes()
    chunks = []
    for i, (a, b) in enumerate(bounds):
        out = out_dir / f"chunk_{i:02d}.aac"
        first, last = frames[a], frames[b - 1]
        out.write_bytes(data[first[0]:last[0] + last[1]])
        chunks.append(Chunk(i, out, a * 1024 / rate, b * 1024 / rate))
    return chunks


def split_audio(audio: str | Path, out_dir: Path, chunk_sec: float) -> list[Chunk]:
    """소리를 chunk_sec 단위로 자른다(재인코딩 없음)."""
    audio = Path(audio)
    out_dir.mkdir(parents=True, exist_ok=True)
    if audio.suffix.lower() == ".aac" and adts_frames(audio)[0]:
        return _split_adts(audio, out_dir, chunk_sec)
    duration = get_duration(audio)
    fmt = ["-f", "adts"] if audio.suffix.lower() == ".aac" else []
    chunks, start, i = [], 0.0, 0
    while start < duration - 1:
        end = min(start + chunk_sec, duration)
        if duration - end < chunk_sec * 0.25:  # 끝에 아주 짧게 남으면 앞 구간에 붙인다
            end = duration
        out = out_dir / f"chunk_{i:02d}{audio.suffix}"
        _run(["-y", "-ss", f"{start:.2f}", "-i", str(audio), "-t", f"{end - start:.2f}",
              "-c", "copy", *fmt, str(out)])
        if out.exists() and out.stat().st_size > 1024:  # 비어 있는 조각은 버린다
            chunks.append(Chunk(len(chunks), out, start, end))
        start, i = end, i + 1
    return chunks


def extract_keyframes(video: str | Path, out_dir: Path, step_sec: float):
    """키프레임만 디코딩해서(-skip_frame nokey) step_sec 간격으로 화면을 뽑고,
    바뀐 화면만 남긴다. 전체 프레임을 디코딩하지 않아 약한 서버에서도 빠르다."""
    from .slides import dedupe_frames

    out_dir.mkdir(parents=True, exist_ok=True)
    raw = out_dir / "raw"
    raw.mkdir(exist_ok=True)
    try:
        _run(["-y", "-skip_frame", "nokey", "-i", str(video), "-an",
              "-vf", f"fps=1/{step_sec:.2f},scale=960:-2", "-q:v", "5", str(raw / "k_%05d.jpg")])
    except RuntimeError:
        return []
    items = [(i * step_sec, p) for i, p in enumerate(sorted(raw.glob("k_*.jpg")))]
    return dedupe_frames(items, out_dir)
