import asyncio
import shutil
import subprocess
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4


class MediaProcessingError(RuntimeError):
    """音视频音频抽轨失败异常"""


async def _run_command(args: list[str]) -> tuple[bytes, bytes, int]:
    """在工作线程中执行外部音视频处理子进程并返回 stdout、stderr 与退出码"""
    try:
        completed = await asyncio.to_thread(
            subprocess.run,
            args,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise MediaProcessingError(f"未找到可执行文件: {args[0]}") from exc

    return completed.stdout, completed.stderr, completed.returncode


async def extract_mono_mp3(source_path: Path, output_path: Path) -> Path:
    """使用 ffmpeg 将音视频抽取为 16kHz 单声道 32kbps MP3 音频文件"""
    _, stderr, code = await _run_command(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(source_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
            "-f",
            "mp3",
            str(output_path),
        ]
    )
    if code != 0 or not output_path.exists():
        if output_path.exists():
            output_path.unlink(missing_ok=True)
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        raise MediaProcessingError(f"ffmpeg 抽取单声道音频失败: {err_msg or f'exit {code}'}")
    return output_path


@asynccontextmanager
async def prepare_mono_audio(source_path: Path) -> AsyncIterator[Path]:
    """抽取临时单声道 MP3，退出上下文时自动清理临时目录与文件"""
    if not source_path.exists():
        raise MediaProcessingError("源音视频文件不存在")

    tmp_dir = Path(tempfile.mkdtemp(prefix="meet_asr_"))
    output_path = tmp_dir / f"{uuid4().hex}.mp3"
    try:
        await extract_mono_mp3(source_path, output_path)
        yield output_path
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
