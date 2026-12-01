"""[담당 D] 강의자료 파일을 'PDF처럼 페이지별 내용'으로 바꾼다.

PDF만이 아니라 PPT(pptx), 워드(docx), 한글(hwp·hwpx), 엑셀(xlsx), 글(txt·md), 사진(png·jpg)도 받는다.
- pdf          : 그대로 (페이지별 글자는 pypdf)
- 사진          : PDF로 묶어서 PDF처럼 처리 (Gemini가 사진 속 글·그림을 읽음)
- pptx         : 슬라이드 = 페이지. 제목·본문·표·발표자 메모 글자와 슬라이드 속 그림
- docx·hwp·hwpx·xlsx·txt : 글을 순서대로 꺼내 약 1,800자씩 페이지로 나눔
무거운 프로그램(LibreOffice 등) 없이 파이썬만으로 처리해서 약한 무료 서버에서도 빠르다.
"""
from __future__ import annotations

import re
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

DOC_EXT = {".pdf", ".pptx", ".docx", ".hwp", ".hwpx", ".xlsx", ".txt", ".md",
           ".png", ".jpg", ".jpeg", ".webp"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
PAGE_CHARS = 1800
MAX_IMAGES = 24  # 요약할 때 Gemini에 함께 보낼 슬라이드 그림 수


@dataclass
class Doc:
    kind: str                       # pdf / pptx / docx / hwp / xlsx / text / image
    pages: list[str]                # 페이지(슬라이드)별 글자
    pdf: Optional[Path] = None      # Gemini에 PDF로 통째로 보낼 수 있으면 그 경로
    images: list[tuple[int, Path]] = field(default_factory=list)  # (페이지 번호, 그림)


def load(path: str | Path, out_dir: Path) -> Doc:
    path = Path(path)
    ext = path.suffix.lower()
    out_dir.mkdir(parents=True, exist_ok=True)
    if ext == ".pdf":
        return Doc("pdf", _pdf_pages(path), pdf=path)
    if ext in IMAGE_EXT:
        return Doc("image", [""], pdf=_images_to_pdf([path], out_dir / (path.stem + ".pdf")))
    if ext == ".pptx":
        return _pptx(path, out_dir)
    if ext == ".docx":
        return Doc("docx", _paginate(_docx_text(path)))
    if ext == ".hwpx":
        return Doc("hwp", _paginate(_hwpx_text(path)))
    if ext == ".hwp":
        return Doc("hwp", _paginate(_hwp_text(path)))
    if ext == ".xlsx":
        return Doc("xlsx", _xlsx_pages(path))
    if ext in (".txt", ".md"):
        return Doc("text", _paginate(_read_text(path)))
    raise ValueError(f"{ext} 파일은 아직 읽을 수 없어요. PDF나 pptx·docx로 저장해서 올려 주세요.")


# ---------- 형식별 ----------
def _pdf_pages(path: Path) -> list[str]:
    try:
        from pypdf import PdfReader
        return [(pg.extract_text() or "").strip() for pg in PdfReader(str(path)).pages]
    except Exception as e:
        print(f"PDF 글자 추출 실패: {e}", flush=True)
        return []


def _images_to_pdf(paths: list[Path], dst: Path) -> Path:
    from PIL import Image
    ims = [Image.open(p).convert("RGB") for p in paths]
    ims[0].save(dst, save_all=True, append_images=ims[1:])
    return dst


def _pptx(path: Path, out_dir: Path) -> Doc:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    prs = Presentation(str(path))
    pages, images = [], []

    def walk(shapes, lines, n):
        for sh in shapes:
            if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
                walk(sh.shapes, lines, n)
                continue
            if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                for para in sh.text_frame.paragraphs:
                    t = "".join(r.text for r in para.runs).strip()
                    if t:
                        lines.append(("  " * para.level) + t)
            if getattr(sh, "has_table", False) and sh.has_table:
                for row in sh.table.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(cells):
                        lines.append(" | ".join(cells))
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE and len(images) < MAX_IMAGES:
                try:
                    img = sh.image
                    if len(img.blob) > 15_000:  # 작은 아이콘·로고는 빼고 내용 그림만
                        dst = out_dir / f"slide{n:03d}_{len(images)}.{img.ext}"
                        dst.write_bytes(img.blob)
                        images.append((n, dst))
                except Exception:
                    pass

    for n, slide in enumerate(prs.slides, 1):
        lines: list[str] = []
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        walk(slide.shapes, lines, n)
        if title and lines and lines[0].strip() == title:
            lines = lines[1:]
        text = (f"[제목] {title}\n" if title else "") + "\n".join(lines)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame else ""
            if notes:
                text += f"\n[발표자 메모] {notes}"
        pages.append(text.strip())
    return Doc("pptx", pages, images=images)


def _docx_text(path: Path) -> str:
    from docx import Document
    d = Document(str(path))
    out = []
    body = d.element.body
    for child in body.iterchildren():  # 문단과 표를 원래 순서대로
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            t = "".join(x.text or "" for x in child.iter() if x.tag.endswith("}t")).strip()
            if t:
                out.append(t)
        elif tag == "tbl":
            for row in child.iter():
                if row.tag.endswith("}tr"):
                    cells = ["".join(x.text or "" for x in c.iter() if x.tag.endswith("}t")).strip()
                             for c in row if c.tag.endswith("}tc")]
                    if any(cells):
                        out.append(" | ".join(cells))
    return "\n".join(out)


def _hwpx_text(path: Path) -> str:
    out = []
    with zipfile.ZipFile(path) as z:
        sections = sorted(n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n))
        for name in sections:
            xml = z.read(name).decode("utf-8", "ignore")
            for para in re.findall(r"<hp:p\b.*?</hp:p>", xml, flags=re.S):
                t = "".join(re.findall(r"<hp:t[^>]*>(.*?)</hp:t>", para, flags=re.S))
                t = re.sub(r"<[^>]+>", "", t)
                t = (t.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
                      .replace("&quot;", '"').replace("&apos;", "'")).strip()
                if t:
                    out.append(t)
    return "\n".join(out)


def _hwp_text(path: Path) -> str:
    """한글 97~ 형식(.hwp): BodyText/Section 레코드 중 문단 글자(PARA_TEXT=67)만 꺼낸다."""
    import olefile
    ole = olefile.OleFileIO(str(path))
    header = ole.openstream("FileHeader").read()
    compressed = bool(header[36] & 1)
    out = []
    sections = sorted((e for e in ole.listdir() if e[0] == "BodyText"), key=lambda e: int(re.sub(r"\D", "", e[1]) or 0))
    for entry in sections:
        data = ole.openstream(entry).read()
        if compressed:
            data = zlib.decompress(data, -15)
        i = 0
        while i + 4 <= len(data):
            head = struct.unpack_from("<I", data, i)[0]
            tag, size = head & 0x3FF, (head >> 20) & 0xFFF
            i += 4
            if size == 0xFFF:
                size = struct.unpack_from("<I", data, i)[0]
                i += 4
            if tag == 67:
                out.append(_hwp_para(data[i:i + size]))
            i += size
    ole.close()
    return "\n".join(t for t in out if t.strip())


def _hwp_para(raw: bytes) -> str:
    chars, i = [], 0
    while i + 1 < len(raw):
        c = struct.unpack_from("<H", raw, i)[0]
        if c < 32:
            if c == 9:               # 탭
                chars.append("\t")
            elif c in (10, 13):      # 줄바꿈·문단 끝
                chars.append("\n")
            # 확장·인라인 제어 문자는 8글자(16바이트) 차지, 일반 제어 문자는 1글자
            i += 16 if c in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23) else 2
            continue
        chars.append(chr(c))
        i += 2
    return "".join(chars).strip()


def _xlsx_pages(path: Path) -> list[str]:
    from openpyxl import load_workbook
    wb = load_workbook(str(path), read_only=True, data_only=True)
    pages = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(c.strip() for c in cells):
                rows.append(" | ".join(cells).rstrip(" |"))
        for part in _paginate("\n".join(rows)) or [""]:
            pages.append(f"[시트] {ws.title}\n{part}")
    return pages


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "cp949", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def _paginate(text: str, size: int = PAGE_CHARS) -> list[str]:
    """긴 글을 줄 단위로 약 size 글자씩 페이지로 나눈다."""
    pages, cur = [], ""
    for line in text.splitlines():
        if cur and len(cur) + len(line) > size:
            pages.append(cur.strip())
            cur = ""
        cur += line + "\n"
    if cur.strip():
        pages.append(cur.strip())
    return pages
