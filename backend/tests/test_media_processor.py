from pathlib import Path

import pytest

from app.services import media_processor
from app.services.media_processor import (
    MediaProcessingError,
    extract_mono_mp3,
    prepare_mono_audio,
    probe_media_duration_ms,
)


async def test_probe_media_duration_ms_success_and_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 ffprobe 时长解析成功与缺失/非正值处理"""
    sample = tmp_path / "demo.mp4"
    sample.write_bytes(b"fake")

    async def fake_run(args: list[str]) -> tuple[bytes, bytes, int]:
        return b'{"format": {"duration": "12.345"}}', b"", 0

    monkeypatch.setattr(media_processor, "_run_command", fake_run)
    assert await probe_media_duration_ms(sample) == 12345

    async def fake_run_empty(args: list[str]) -> tuple[bytes, bytes, int]:
        return b"{}", b"", 0

    monkeypatch.setattr(media_processor, "_run_command", fake_run_empty)
    assert await probe_media_duration_ms(sample) is None


async def test_extract_mono_mp3_and_prepare_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 ffmpeg 单声道抽轨及正常/异常退出时的临时文件清理"""
    source = tmp_path / "video.mp4"
    source.write_bytes(b"fake-video")

    async def fake_run(args: list[str]) -> tuple[bytes, bytes, int]:
        if args[0] == "ffprobe":
            return b'{"format": {"duration": "4.5"}}', b"", 0
        out_path = Path(args[-1])
        out_path.write_bytes(b"mp3-bytes")
        return b"", b"", 0

    monkeypatch.setattr(media_processor, "_run_command", fake_run)

    # 正常退出清理
    captured_tmp_path: Path | None = None
    async with prepare_mono_audio(source) as (mono_path, duration_ms):
        captured_tmp_path = mono_path
        assert mono_path.exists()
        assert mono_path.suffix == ".mp3"
        assert duration_ms == 4500

    assert captured_tmp_path is not None
    assert not captured_tmp_path.exists()
    assert not captured_tmp_path.parent.exists()

    # 内部抛异常同样清理
    captured_err_path: Path | None = None
    with pytest.raises(RuntimeError, match="boom"):
        async with prepare_mono_audio(source) as (mono_path, _duration_ms):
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
        out.write_bytes(b"partial")
        return b"", b"invalid data", 1

    monkeypatch.setattr(media_processor, "_run_command", fake_fail)
    with pytest.raises(MediaProcessingError, match="invalid data"):
        await extract_mono_mp3(src, out)
    assert not out.exists()
