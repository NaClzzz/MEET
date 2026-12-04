import subprocess
import sys
from pathlib import Path

import pytest

from app.services import media_processor
from app.services.media_processor import (
    MediaProcessingError,
    _run_command,
    extract_mono_mp3,
    prepare_mono_audio,
)


async def test_run_command_executes_via_thread_subprocess() -> None:
    """验证 _run_command 通过工作线程子进程正确返回 stdout 与退出码"""
    stdout, stderr, code = await _run_command(
        [sys.executable, "-c", "import sys; sys.stdout.write('ok')"]
    )
    assert code == 0
    assert stdout == b"ok"
    assert stderr == b""


async def test_run_command_missing_executable_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证找不到外部可执行文件时抛出 MediaProcessingError"""

    def raise_not_found(*_args: object, **_kwargs: object) -> object:
        """模拟子进程可执行文件缺失"""
        raise FileNotFoundError("no such binary")

    monkeypatch.setattr(subprocess, "run", raise_not_found)
    with pytest.raises(MediaProcessingError, match="未找到可执行文件"):
        await _run_command(["missing-ffmpeg"])


async def test_extract_mono_mp3_and_prepare_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 ffmpeg 单声道抽轨及正常/异常退出时的临时文件清理"""
    source = tmp_path / "video.mp4"
    source.write_bytes(b"fake-video")

    async def fake_run(args: list[str]) -> tuple[bytes, bytes, int]:
        """模拟 ffmpeg 抽轨写入临时 MP3 文件"""
        assert args[0] == "ffmpeg"
        out_path = Path(args[-1])
        out_path.write_bytes(b"mp3-bytes")
        return b"", b"", 0

    monkeypatch.setattr(media_processor, "_run_command", fake_run)

    # 正常退出清理
    captured_tmp_path: Path | None = None
    async with prepare_mono_audio(source) as mono_path:
        captured_tmp_path = mono_path
        assert mono_path.exists()
        assert mono_path.suffix == ".mp3"

    assert captured_tmp_path is not None
    assert not captured_tmp_path.exists()
    assert not captured_tmp_path.parent.exists()

    # 内部抛异常同样清理
    captured_err_path: Path | None = None
    with pytest.raises(RuntimeError, match="boom"):
        async with prepare_mono_audio(source) as mono_path:
            captured_err_path = mono_path
            assert mono_path.exists()
            raise RuntimeError("boom")

    assert captured_err_path is not None
    assert not captured_err_path.exists()
    assert not captured_err_path.parent.exists()


async def test_extract_mono_mp3_failure_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 ffmpeg 执行失败时抛出 MediaProcessingError 并清理残留输出"""
    src = tmp_path / "bad.mp4"
    src.write_bytes(b"bad")
    out = tmp_path / "out.mp3"

    async def fake_fail(args: list[str]) -> tuple[bytes, bytes, int]:
        """模拟 ffmpeg 异常退出"""
        out.write_bytes(b"partial")
        return b"", b"invalid data", 1

    monkeypatch.setattr(media_processor, "_run_command", fake_fail)
    with pytest.raises(MediaProcessingError, match="invalid data"):
        await extract_mono_mp3(src, out)
    assert not out.exists()
