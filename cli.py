"""명령줄 실행용. 예) python cli.py lecture.mp4 --pdf slides.pdf --mode auto"""
import argparse

from lecture_summarizer.pipeline import run


def main() -> None:
    p = argparse.ArgumentParser(description="강의 영상·자료 정리 도우미")
    p.add_argument("video", nargs="?", help="강의 영상 파일")
    p.add_argument("--pdf", help="강의자료 PDF")
    p.add_argument("--mode", default="auto", choices=["auto", "video", "audio"],
                   help="auto: 짧으면 영상 그대로, 길면 소리+화면 / video: 영상 그대로 / audio: 항상 소리+화면")
    p.add_argument("--title", default="강의 정리")
    args = p.parse_args()

    res = run(video_path=args.video, pdf_path=args.pdf, mode=args.mode, title=args.title)
    print(f"\n정리본: {res.summary_path}\n압축본: {res.zip_path}")


if __name__ == "__main__":
    main()
