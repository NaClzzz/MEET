import asyncio
import json
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4


class MediaProcessingError(RuntimeError):
    """音视频时长探测或音频抽轨失败异常"""


async def _run_command(args: list[str]) -> tuple[bytes, bytes, int]:
    """执行外部音视频处理子进程并返回 stdout、stderr 与退出码"""
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise MediaProcessingError(f"未找到可执行文件: {args[0]}") from exc

    stdout, stderr = await process.communicate()
    return stdout, stderr, process.returncode or 0


async def probe_media_duration_ms(file_path: Path) -> int | None:
    """使用 ffprobe 探测媒体总时长（毫秒），无法解析时返回 None"""
    stdout, stderr, code = await _run_command(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            str(file_path),
        ]
    )
    if code != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        raise MediaProcessingError(f"ffprobe 探测媒体失败: {err_msg or f'exit {code}'}")

    try:
        payload = json.loads(stdout.decode("utf-8", errors="replace") or "{}")
    except json.JSONDecodeError:
        return None

    raw_duration = payload.get("format", {}).get("duration")
    if raw_duration is None:
        return None
    try:
        seconds = float(raw_duration)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return int(round(seconds * 1000))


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
async def prepare_mono_audio(source_path: Path) -> AsyncIterator[tuple[Path, int | None]]:
    """探测时长并抽取临时单声道 MP3，退出上下文时自动清理临时目录与文件"""
    if not source_path.exists():
        raise MediaProcessingError("源音视频文件不存在")

    tmp_dir = Path(tempfile.mkdtemp(prefix="meet_asr_"))
    output_path = tmp_dir / f"{uuid4().hex}.mp3"
    try:
        duration_ms = await probe_media_duration_ms(source_path)
        await extract_mono_mp3(source_path, output_path)
        yield output_path, duration_ms
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
