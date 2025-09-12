from fastapi import FastAPI, Depends, Response, Request, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func, select
from .db import SessionLocal
from .models import Campaign, SendEvent, OpenEvent, Recipient
from .schemas import CampaignSummary

app = FastAPI(title="EmailWatch")

TRANSPARENT_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


def get_db():  # dependency
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/t/{token}.gif")
def track_open(token: str, request: Request, db: Session = Depends(get_db)):
    send: SendEvent | None = db.scalar(select(SendEvent).where(SendEvent.token == token))
    if not send:
        raise HTTPException(404, "Not found")
    open_event = OpenEvent(send_event=send, ip=request.client.host if request.client else None, user_agent=request.headers.get("user-agent"))
    db.add(open_event)
    db.commit()
    headers = {"Cache-Control": "no-cache, no-store, must-revalidate"}
    return Response(content=TRANSPARENT_GIF, media_type="image/gif", headers=headers)


@app.get("/stats/campaigns", response_model=list[CampaignSummary])
def list_campaigns(db: Session = Depends(get_db)):
    data = []
    campaigns = db.scalars(select(Campaign)).all()
    for c in campaigns:
        total_recipients = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id)) or 0
        sent = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "sent")) or 0
        failed = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "failed")) or 0
        opens = db.scalar(select(func.count(OpenEvent.id)).join(SendEvent).where(SendEvent.campaign_id == c.id)) or 0
        unique_opens = db.scalar(select(func.count(func.distinct(OpenEvent.send_event_id))).join(SendEvent).where(SendEvent.campaign_id == c.id)) or 0
        data.append(CampaignSummary(
            id=c.id,
            name=c.name,
            subject=c.subject,
            created_at=c.created_at,
            total_recipients=total_recipients,
            sent=sent,
            failed=failed,
            opens=opens,
            unique_opens=unique_opens,
        ))
    return data


@app.get("/stats/campaign/{campaign_id}/summary")
def campaign_summary(campaign_id: int, db: Session = Depends(get_db)):
    c: Campaign | None = db.get(Campaign, campaign_id)
    if not c:
        raise HTTPException(404, "Not found")
    sent = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "sent")) or 0
    failed = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "failed")) or 0
    opens = db.scalar(select(func.count(OpenEvent.id)).join(SendEvent).where(SendEvent.campaign_id == c.id)) or 0
    unique_opens = db.scalar(select(func.count(func.distinct(OpenEvent.send_event_id))).join(SendEvent).where(SendEvent.campaign_id == c.id)) or 0
    return {
        "id": c.id,
        "name": c.name,
        "subject": c.subject,
        "created_at": c.created_at,
        "sent": sent,
        "failed": failed,
        "opens": opens,
        "unique_opens": unique_opens,
    }


@app.get("/recipients")
def recipients(db: Session = Depends(get_db)):
    recs = db.scalars(select(Recipient)).all()
    return [{"id": r.id, "email": r.email, "name": r.name} for r in recs]
