from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.providers.storage import StorageProvider, get_storage_provider
from app.schemas.material import MaterialAccessTokenResponse, MaterialItem
from app.services import material_service

router = APIRouter(tags=["materials"])


@router.get("/meetings/{meeting_id}/materials", response_model=list[MaterialItem])
async def list_meeting_materials(
    meeting_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MaterialItem]:
    """获取指定会议下的资料列表（仅会议所有者可查看）"""
    return await material_service.list_materials(db, meeting_id, current_user.id)


@router.post(
    "/meetings/{meeting_id}/materials",
    response_model=MaterialItem,
    status_code=status.HTTP_201_CREATED,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                        },
                        "required": ["file"],
                    }
                }
            },
        }
    },
)
async def upload_meeting_material(
    meeting_id: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: StorageProvider = Depends(get_storage_provider),
) -> MaterialItem:
    """先鉴权与校验归属，再流式解析上传音视频或 Markdown 资料至指定会议"""
    return await material_service.upload_material_from_request(
        db=db,
        storage=storage,
        meeting_id=meeting_id,
        user=current_user,
        request=request,
    )


@router.delete(
    "/meetings/{meeting_id}/materials/{material_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_meeting_material(
    meeting_id: int,
    material_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: StorageProvider = Depends(get_storage_provider),
) -> Response:
    """删除指定会议下的一份资料"""
    await material_service.delete_material(db, storage, meeting_id, material_id, current_user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/materials/{material_id}/access-token", response_model=MaterialAccessTokenResponse)
async def create_material_access_token_endpoint(
    material_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MaterialAccessTokenResponse:
    """签发用于受保护在线预览或下载的短效资源访问票据"""
    return await material_service.issue_material_access_token(db, material_id, current_user.id)


@router.get("/materials/{material_id}/content")
async def get_material_content(
    material_id: int,
    token: str = Query(..., description="短效资料访问票据"),
    download: bool = Query(default=False, description="是否以附件形式下载"),
    db: AsyncSession = Depends(get_db),
    storage: StorageProvider = Depends(get_storage_provider),
) -> FileResponse:
    """凭短效访问票据读取资料内容，原生支持 HTTP Range 与附件下载"""
    material, local_path = await material_service.resolve_material_for_content(
        db,
        storage,
        material_id,
        token,
    )
    media_type = material.mime_type
    original_filename = material.original_filename
    # 读取资料元数据与路径后立即结束读事务归还连接，避免文件传输期间占用数据库连接池
    await db.rollback()

    headers: dict[str, str] = {}
    if download:
        encoded_name = quote(original_filename)
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{encoded_name}"

    return FileResponse(
        path=local_path,
        media_type=media_type,
        headers=headers,
    )
