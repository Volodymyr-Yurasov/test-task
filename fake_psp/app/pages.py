import html

from fastapi.responses import HTMLResponse

from app.state import Session


def page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    doc = f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title></head><body>{body}</body></html>"
    return HTMLResponse(doc, status_code=status_code)


def pay_page(session: Session) -> HTMLResponse:
    amount = f"{session.amount_cents / 100:.2f} {html.escape(session.currency)}"
    return page(
        "Fake PSP",
        f"<h1>Pay {amount}</h1><p>Order {html.escape(session.reference)}</p>"
        f"<p><a href='?outcome=succeeded'>Pay</a> | <a href='?outcome=failed'>Fail</a></p>",
    )


def already_settled_page(session: Session) -> HTMLResponse:
    return page("Already settled", f"<p>Payment {html.escape(session.reference)} is already {session.status}.</p>", 409)


def done_page(session: Session, outcome: str) -> HTMLResponse:
    return page("Done", f"<p>Payment {html.escape(session.reference)} {outcome}. You can close this tab.</p>")
