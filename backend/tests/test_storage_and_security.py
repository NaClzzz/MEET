import io
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile
from httpx import ASGITransport, AsyncClient

from app.core.config import ROOT_ENV_PATH, Settings
from app.core.security import create_material_access_token, verify_material_access_token
from app.main import app
from app.providers.storage import FileTooLargeError, LocalStorageProvider, StoragePathError


async def test_local_storage_duplicate_and_delete(tmp_path: Path) -> None:
    """验证同名文件多次上传互不覆盖且可安全删除"""
    provider = LocalStorageProvider(tmp_path)
    upload1 = UploadFile(filename="notes.md", file=io.BytesIO(b"first"))
    upload2 = UploadFile(filename="notes.md", file=io.BytesIO(b"second"))

    obj1 = await provider.save_upload(1, upload1, ".md", max_bytes=1024)
    obj2 = await provider.save_upload(1, upload2, ".md", max_bytes=1024)

    assert obj1.storage_key != obj2.storage_key
    assert obj1.file_size == 5
    assert obj2.file_size == 6
    assert provider.resolve_local_path(obj1.storage_key).read_bytes() == b"first"
    assert provider.resolve_local_path(obj2.storage_key).read_bytes() == b"second"

    provider.delete(obj1.storage_key)
    assert not provider.resolve_local_path(obj1.storage_key).exists()
    assert provider.resolve_local_path(obj2.storage_key).exists()


def test_local_storage_path_traversal_rejected(tmp_path: Path) -> None:
    """验证路径穿越与绝对路径均被拦截"""
    provider = LocalStorageProvider(tmp_path)
    with pytest.raises(StoragePathError):
        provider.resolve_local_path("../outside.txt")
    with pytest.raises(StoragePathError):
        provider.resolve_local_path("meetings/../../etc/passwd")
    with pytest.raises(StoragePathError):
        provider.resolve_local_path(str(tmp_path / "abs.txt"))


async def test_local_storage_oversize_cleans_temp_file(tmp_path: Path) -> None:
    """验证超出体积上限时中止写入且不残留临时文件"""
    provider = LocalStorageProvider(tmp_path)
    upload = UploadFile(filename="big.md", file=io.BytesIO(b"x" * 2048))

    with pytest.raises(FileTooLargeError):
        await provider.save_upload(99, upload, ".md", max_bytes=1024)

    leftovers = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert leftovers == []


async def test_material_access_token_scope_and_isolation() -> None:
    """验证短效资料票据的签发、过期、跨资料拦截及禁止用于业务接口"""
    token, expires_in = create_material_access_token(user_id=10, material_id=42, expires_minutes=10)
    assert expires_in > 0
    assert verify_material_access_token(token, expected_material_id=42) == 10

    with pytest.raises(HTTPException) as mismatch_exc:
        verify_material_access_token(token, expected_material_id=99)
    assert mismatch_exc.value.status_code == 403

    expired_token, _ = create_material_access_token(user_id=10, material_id=42, expires_minutes=-1)
    with pytest.raises(HTTPException) as expired_exc:
        verify_material_access_token(expired_token, expected_material_id=42)
    assert expired_exc.value.status_code == 401

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert res.status_code == 401


def test_storage_local_dir_resolves_relative_to_repo_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证相对 STORAGE_LOCAL_DIR 无论从何目录启动均按仓库根目录解析，绝对路径保持不变"""
    monkeypatch.chdir(ROOT_ENV_PATH.parent / "backend")
    rel_settings = Settings(storage_local_dir="backend/storage")
    assert rel_settings.storage_local_dir == str(
        (ROOT_ENV_PATH.parent / "backend" / "storage").resolve()
    )

    abs_target = (tmp_path / "custom_storage").resolve()
    abs_settings = Settings(storage_local_dir=str(abs_target))
    assert abs_settings.storage_local_dir == str(abs_target)


def test_llm_and_embedding_config_fallback_to_dashscope() -> None:
    """验证 LLM 与 Embedding 凭证/端点留空时自动回退 DASHSCOPE 配置，显式配置时优先生效"""
    fallback_settings = Settings(
        _env_file=None,
        dashscope_api_key="ds-key",
        dashscope_base_url="https://ws-demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/",
        llm_api_key="",
        llm_base_url="",
        embedding_api_key="",
        embedding_base_url="",
    )
    assert fallback_settings.llm_model == "deepseek-v4.1-flash-1017"
    assert fallback_settings.llm_enable_thinking is False
    assert fallback_settings.minutes_llm_enable_thinking is False
    assert fallback_settings.embedding_model == "qwen3.7-text-embedding-flash"
    assert fallback_settings.embedding_dimensions == 1024
    assert fallback_settings.embedding_batch_size == 16
    assert fallback_settings.resolved_llm_api_key == "ds-key"
    assert (
        fallback_settings.resolved_llm_base_url
        == "https://ws-demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )
    assert fallback_settings.resolved_embedding_api_key == "ds-key"
    assert (
        fallback_settings.resolved_embedding_base_url
        == "https://ws-demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )

    origin_only = Settings(
        _env_file=None,
        dashscope_api_key="ds-key",
        dashscope_base_url="https://dashscope.aliyuncs.com",
        llm_api_key="",
        llm_base_url="",
        embedding_api_key="",
        embedding_base_url="",
        llm_enable_thinking="",
        minutes_llm_enable_thinking="",
    )
    assert origin_only.resolved_llm_base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert origin_only.llm_enable_thinking is None
    assert origin_only.minutes_llm_enable_thinking is None

    custom_settings = Settings(
        _env_file=None,
        dashscope_api_key="ds-key",
        dashscope_base_url="https://dashscope.aliyuncs.com",
        llm_api_key="custom-llm-key",
        llm_base_url="https://api.deepseek.com/v1/",
        embedding_api_key="custom-emb-key",
        embedding_base_url="https://api.openai.com/v1/",
    )
    assert custom_settings.resolved_llm_api_key == "custom-llm-key"
    assert custom_settings.resolved_llm_base_url == "https://api.deepseek.com/v1"
    assert custom_settings.resolved_embedding_api_key == "custom-emb-key"
    assert custom_settings.resolved_embedding_base_url == "https://api.openai.com/v1"
