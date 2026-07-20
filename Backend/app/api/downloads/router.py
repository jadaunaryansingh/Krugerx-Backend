import uuid
import datetime
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.database.session import get_db
from app.database.models import User, Download
from app.schemas.response import APIResponse
from app.schemas.downloads import DownloadCreate, DownloadUpdate, DownloadResponse
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limiter import check_rate_limit

router = APIRouter(
    prefix="/downloads",
    tags=["Downloads"],
    dependencies=[Depends(get_current_user), Depends(check_rate_limit)]
)


@router.post("", response_model=APIResponse[DownloadResponse], status_code=status.HTTP_201_CREATED)
async def start_download_tracking(
    body: DownloadCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> APIResponse[DownloadResponse]:
    """
    Start tracking a new download. Sets initial status as 'queued'.
    """
    download = Download(
        user_id=current_user.id,
        filename=body.filename,
        url=body.url,
        status="queued",
        progress=0.0,
        total_bytes=body.total_bytes,
        downloaded_bytes=0
    )
    db.add(download)
    await db.commit()
    await db.refresh(download)

    return APIResponse(
        success=True,
        message="Download tracking started.",
        data=DownloadResponse.model_validate(download)
    )


@router.get("", response_model=APIResponse[List[DownloadResponse]])
async def list_downloads(
    status_filter: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> APIResponse[List[DownloadResponse]]:
    """
    Retrieve active and completed download history for the user.
    """
    stmt = select(Download).where(Download.user_id == current_user.id).order_by(Download.created_at.desc())
    if status_filter:
        stmt = stmt.where(Download.status == status_filter)

    res = await db.execute(stmt)
    downloads = res.scalars().all()

    return APIResponse(
        success=True,
        message="Downloads retrieved successfully.",
        data=[DownloadResponse.model_validate(d) for d in downloads]
    )


@router.put("/{download_id}", response_model=APIResponse[DownloadResponse])
async def update_download_progress(
    download_id: uuid.UUID,
    body: DownloadUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> APIResponse[DownloadResponse]:
    """
    Update progress, download state, or final size details of a file download.
    Sets completed_time if status changes to 'completed'.
    """
    stmt = select(Download).where(Download.id == download_id, Download.user_id == current_user.id)
    res = await db.execute(stmt)
    download = res.scalars().first()

    if not download:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Download record not found."
        )

    update_data = body.model_dump(exclude_unset=True)
    for key, val in update_data.items():
        setattr(download, key, val)

    if body.status == "completed" and not download.completed_time:
        download.completed_time = datetime.datetime.now(datetime.timezone.utc)
        download.progress = 1.0

    await db.commit()
    await db.refresh(download)

    return APIResponse(
        success=True,
        message="Download progress updated.",
        data=DownloadResponse.model_validate(download)
    )


@router.post("/{download_id}/cancel", response_model=APIResponse[DownloadResponse])
async def cancel_download(
    download_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> APIResponse[DownloadResponse]:
    """
    Cancel an active file download. Sets status to 'cancelled'.
    """
    stmt = select(Download).where(Download.id == download_id, Download.user_id == current_user.id)
    res = await db.execute(stmt)
    download = res.scalars().first()

    if not download:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Download record not found."
        )

    if download.status in ["completed", "failed"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot cancel a download that is already {download.status}."
        )

    download.status = "cancelled"
    await db.commit()
    await db.refresh(download)

    return APIResponse(
        success=True,
        message="Download status marked as cancelled.",
        data=DownloadResponse.model_validate(download)
    )


@router.post("/{download_id}/retry", response_model=APIResponse[DownloadResponse])
async def retry_download(
    download_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> APIResponse[DownloadResponse]:
    """
    Retry a failed or cancelled download. Resets progress and schedules retry state as 'queued'.
    """
    stmt = select(Download).where(Download.id == download_id, Download.user_id == current_user.id)
    res = await db.execute(stmt)
    download = res.scalars().first()

    if not download:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Download record not found."
        )

    if download.status not in ["failed", "cancelled"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only failed or cancelled downloads can be retried."
        )

    download.status = "queued"
    download.progress = 0.0
    download.downloaded_bytes = 0
    download.completed_time = None
    
    await db.commit()
    await db.refresh(download)

    return APIResponse(
        success=True,
        message="Download scheduled for retry.",
        data=DownloadResponse.model_validate(download)
    )
