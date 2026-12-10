from fastapi import APIRouter, Depends

from app import services
from app.schemas import SessionIn
from app.state import PSP, get_psp

router = APIRouter()


@router.post("/sessions", status_code=201)
async def create_session(body: SessionIn, psp: PSP = Depends(get_psp)):
    session = await services.create_session(psp, body)
    base = psp.settings.public_base_url.rstrip("/")
    return {"session_id": session.session_id, "payment_url": f"{base}/pay/{session.session_id}"}
