from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse

from app import pages, services
from app.schemas import Outcome
from app.state import PSP, get_psp

router = APIRouter()


@router.get("/pay/{session_id}", response_class=HTMLResponse)
async def pay(session_id: str, outcome: Outcome | None = None, psp: PSP = Depends(get_psp)):
    session = psp.sessions.get(session_id)
    if session is None:
        raise HTTPException(404, "Unknown session")
    if outcome is None:
        if session.status != "pending":
            return pages.already_settled_page(session)
        return pages.pay_page(session)
    if await services.settle(psp, session_id, outcome) is None:
        return pages.already_settled_page(session)
    return pages.done_page(session, outcome)
