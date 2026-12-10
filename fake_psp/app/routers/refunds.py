from fastapi import APIRouter, Depends, HTTPException

from app import services
from app.schemas import RefundIn
from app.state import PSP, get_psp

router = APIRouter()


@router.post("/refunds")
async def create_refund(body: RefundIn, psp: PSP = Depends(get_psp)):
    try:
        return await services.create_refund(psp, body)
    except services.ServiceError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
