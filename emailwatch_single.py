"""
Single-file version of EmailWatch (send + tracking server + DB) using Outlook SMTP.
Requires: fastapi, uvicorn, sqlalchemy, python-dotenv, tenacity

Usage examples:
  python emailwatch_single.py --init-db
  python emailwatch_single.py --serve
  python emailwatch_single.py --create-campaign --name Welcome --subject "Hi {{name}}" --html-file examples/welcome.html --text-file examples/welcome.txt
  python emailwatch_single.py --import-recipients --csv recipients.csv
  python emailwatch_single.py --send --campaign Welcome
  python emailwatch_single.py --smtp-test
"""
from __future__ import annotations
import os, argparse, csv, time, uuid, ssl, smtplib
from datetime import datetime
from pathlib import Path
from email.message import EmailMessage
from typing import Iterable

from dotenv import load_dotenv
from tenacity import retry, stop_after_attempt, wait_exponential, RetryError
from fastapi import FastAPI, Depends, Response, Request, HTTPException
import uvicorn
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import sessionmaker, DeclarativeBase, Mapped, mapped_column, relationship, Session
from sqlalchemy import String, DateTime, ForeignKey, Integer, Text


# --- Config ---
load_dotenv()
OUTLOOK_USERNAME = os.getenv("OUTLOOK_USERNAME", "")
OUTLOOK_PASSWORD = os.getenv("OUTLOOK_PASSWORD", "")
SENDER_NAME = os.getenv("SENDER_NAME", OUTLOOK_USERNAME.split("@")[0] if OUTLOOK_USERNAME else "")
SENDER_EMAIL = os.getenv("SENDER_EMAIL", OUTLOOK_USERNAME)
TRACKING_BASE_URL = os.getenv("TRACKING_BASE_URL", "http://localhost:8000")
RATE_LIMIT_PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", "20"))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "10"))
DB_URL = os.getenv("DB_URL", "sqlite:///./emailwatch.db")
SMTP_HOST = os.getenv("SMTP_HOST", "smtp-mail.outlook.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))

def ensure_smtp_credentials():
    if not OUTLOOK_USERNAME or not OUTLOOK_PASSWORD:
        raise RuntimeError("Set OUTLOOK_USERNAME and OUTLOOK_PASSWORD in .env")


# --- DB ---
class Base(DeclarativeBase):
    pass

engine = create_engine(DB_URL, echo=False, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


class Campaign(Base):
    __tablename__ = "campaign"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    subject: Mapped[str] = mapped_column(String(255))
    html_body: Mapped[str] = mapped_column(Text)
    text_body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    sends: Mapped[list["SendEvent"]] = relationship(back_populates="campaign")


class Recipient(Base):
    __tablename__ = "recipient"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    sends: Mapped[list["SendEvent"]] = relationship(back_populates="recipient")


class SendEvent(Base):
    __tablename__ = "send_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaign.id"))
    recipient_id: Mapped[int] = mapped_column(ForeignKey("recipient.id"))
    status: Mapped[str] = mapped_column(String(30), default="pending")
    error: Mapped[str | None] = mapped_column(String(500))
    message_id: Mapped[str | None] = mapped_column(String(255), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True, default=lambda: uuid.uuid4().hex)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    campaign: Mapped[Campaign] = relationship(back_populates="sends")
    recipient: Mapped[Recipient] = relationship(back_populates="sends")


class OpenEvent(Base):
    __tablename__ = "open_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    send_event_id: Mapped[int] = mapped_column(ForeignKey("send_event.id"), index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    ip: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(255))


def init_db():
    Base.metadata.create_all(bind=engine)


# --- Deliverability helpers ---
def sanitize_text(text: str) -> str:
    return " ".join((text or "").split()).strip()

def personalize(template: str, name: str) -> str:
    return (template or "").replace("{{name}}", name or "")

COMMON_HEADERS = {
    "X-Mailer": "EmailWatch/1.0",
    "List-Unsubscribe": "<mailto:unsubscribe@example.com?subject=unsubscribe>",
}


# --- Email sending ---
SMTP_HOST = "smtp.office365.com"
SMTP_PORT = 587

def build_message(campaign: Campaign, recipient: Recipient, token: str) -> EmailMessage:
    msg = EmailMessage()
    subject = personalize(campaign.subject, recipient.name)
    html_body = personalize(campaign.html_body, recipient.name)
    text_body = personalize(campaign.text_body, recipient.name)

    pixel_url = f"{TRACKING_BASE_URL}/t/{token}.gif"
    html_with_pixel = html_body + f"\n<img src=\"{pixel_url}\" alt=\"\" width=\"1\" height=\"1\" style=\"display:none;\" />"

    msg["Subject"] = sanitize_text(subject)
    msg["From"] = f"{SENDER_NAME} <{SENDER_EMAIL}>"
    msg["To"] = recipient.email
    msg["Message-ID"] = f"<{uuid.uuid4().hex}@emailwatch.local>"
    for k, v in COMMON_HEADERS.items():
        msg[k] = v
    msg.set_content(text_body)
    msg.add_alternative(html_with_pixel, subtype="html")
    return msg


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=2, min=2, max=20))
def _send_message(msg: EmailMessage) -> None:
    context = ssl.create_default_context()
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        server.login(OUTLOOK_USERNAME, OUTLOOK_PASSWORD)
        server.send_message(msg)


def send_campaign(db: Session, campaign: Campaign, recipients: Iterable[Recipient]):
    ensure_smtp_credentials()
    per_minute = max(1, RATE_LIMIT_PER_MINUTE)
    interval = 60 / per_minute
    batch_size = max(1, BATCH_SIZE)
    last_sent_time: float | None = None
    for idx, recipient in enumerate(recipients, start=1):
        send_event = SendEvent(campaign_id=campaign.id, recipient_id=recipient.id)
        db.add(send_event)
        db.commit()
        db.refresh(send_event)
        msg = build_message(campaign, recipient, send_event.token)
        try:
            _send_message(msg)
            send_event.status = "sent"
            send_event.sent_at = datetime.utcnow()
            send_event.message_id = msg["Message-ID"]
        except Exception as e:
            send_event.status = "failed"
            detail = str(e)
            if isinstance(e, RetryError) and e.last_attempt:
                try:
                    detail = str(e.last_attempt.exception())
                except Exception:
                    pass
            send_event.error = detail[:490]
        finally:
            db.add(send_event)
            db.commit()
        now = time.time()
        if last_sent_time is None:
            last_sent_time = now
        else:
            elapsed = now - last_sent_time
            if elapsed < interval:
                time.sleep(interval - elapsed)
            last_sent_time = time.time()
        if idx % batch_size == 0:
            time.sleep(5)


# --- API ---
app = FastAPI(title="EmailWatch")

TRANSPARENT_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/t/{token}.gif")
def track_open(token: str, request: Request, db: Session = Depends(get_db)):
    send = db.scalar(select(SendEvent).where(SendEvent.token == token))
    if not send:
        raise HTTPException(404, "Not found")
    db.add(OpenEvent(send_event_id=send.id, ip=(request.client.host if request.client else None), user_agent=request.headers.get("user-agent")))
    db.commit()
    headers = {"Cache-Control": "no-cache, no-store, must-revalidate"}
    return Response(content=TRANSPARENT_GIF, media_type="image/gif", headers=headers)


@app.get("/stats/campaigns")
def list_campaigns(db: Session = Depends(get_db)):
    data = []
    campaigns = db.scalars(select(Campaign)).all()
    for c in campaigns:
        total_recipients = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id)) or 0
        sent = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "sent")) or 0
        failed = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "failed")) or 0
        opens = db.scalar(select(func.count(OpenEvent.id)).where(OpenEvent.send_event_id.in_(db.scalars(select(SendEvent.id).where(SendEvent.campaign_id == c.id))))) or 0
        unique_opens = db.scalar(select(func.count(func.distinct(OpenEvent.send_event_id))).where(OpenEvent.send_event_id.in_(db.scalars(select(SendEvent.id).where(SendEvent.campaign_id == c.id))))) or 0
        data.append({
            "id": c.id,
            "name": c.name,
            "subject": c.subject,
            "created_at": c.created_at,
            "total_recipients": total_recipients,
            "sent": sent,
            "failed": failed,
            "opens": opens,
            "unique_opens": unique_opens,
        })
    return data


@app.get("/stats/campaign/{campaign_id}/summary")
def campaign_summary(campaign_id: int, db: Session = Depends(get_db)):
    c = db.get(Campaign, campaign_id)
    if not c:
        raise HTTPException(404, "Not found")
    sent = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "sent")) or 0
    failed = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == c.id, SendEvent.status == "failed")) or 0
    opens = db.scalar(select(func.count(OpenEvent.id)).where(OpenEvent.send_event_id.in_(db.scalars(select(SendEvent.id).where(SendEvent.campaign_id == c.id))))) or 0
    unique_opens = db.scalar(select(func.count(func.distinct(OpenEvent.send_event_id))).where(OpenEvent.send_event_id.in_(db.scalars(select(SendEvent.id).where(SendEvent.campaign_id == c.id))))) or 0
    return {"id": c.id, "name": c.name, "subject": c.subject, "created_at": c.created_at, "sent": sent, "failed": failed, "opens": opens, "unique_opens": unique_opens}


# --- CLI ---
def load_file(path: str) -> str:
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"File not found: {path}")
    return p.read_text(encoding="utf-8")


def create_campaign(name: str, subject: str, html_file: str, text_file: str):
    with SessionLocal() as db:
        if db.scalar(select(Campaign).where(Campaign.name == name)):
            raise SystemExit("Campaign name already exists")
        c = Campaign(name=name, subject=subject, html_body=load_file(html_file), text_body=load_file(text_file))
        db.add(c)
        db.commit()
        print(f"Created campaign id={c.id}")


def import_recipients(csv_path: str):
    path = Path(csv_path)
    if not path.exists():
        raise SystemExit(f"File not found: {csv_path}")
    added = 0
    with path.open(newline='', encoding='utf-8') as f, SessionLocal() as db:
        reader = csv.DictReader(f)
        for row in reader:
            email = row.get("email")
            name = row.get("name") or "Friend"
            if not email:
                continue
            if db.scalar(select(Recipient).where(Recipient.email == email)):
                continue
            db.add(Recipient(email=email, name=name))
            added += 1
        db.commit()
    print(f"Imported {added} recipients")


def send_cli(campaign_name: str):
    with SessionLocal() as db:
        campaign = db.scalar(select(Campaign).where(Campaign.name == campaign_name))
        if not campaign:
            raise SystemExit("Campaign not found")
        recipients = db.scalars(select(Recipient)).all()
        if not recipients:
            raise SystemExit("No recipients")
        send_campaign(db, campaign, recipients)
        print("Send process complete")


def smtp_test():
    ensure_smtp_credentials()
    ctx = ssl.create_default_context()
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as server:
            server.ehlo()
            server.starttls(context=ctx)
            server.ehlo()
            server.login(OUTLOOK_USERNAME, OUTLOOK_PASSWORD)
        print("SMTP login successful.")
    except Exception as e:
        print(f"SMTP login failed: {e}")


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--init-db", action="store_true")
    p.add_argument("--serve", action="store_true")
    p.add_argument("--create-campaign", action="store_true")
    p.add_argument("--name")
    p.add_argument("--subject")
    p.add_argument("--html-file")
    p.add_argument("--text-file")
    p.add_argument("--import-recipients", action="store_true")
    p.add_argument("--csv")
    p.add_argument("--send", action="store_true")
    p.add_argument("--campaign")
    p.add_argument("--smtp-test", action="store_true")
    args = p.parse_args(argv)

    if args.init_db:
        init_db()
        print("DB initialized")
    if args.serve:
        uvicorn.run("emailwatch_single:app", host="0.0.0.0", port=8000, reload=False)
    if args.create_campaign:
        if not all([args.name, args.subject, args.html_file, args.text_file]):
            raise SystemExit("Missing required campaign args")
        create_campaign(args.name, args.subject, args.html_file, args.text_file)
    if args.import_recipients:
        if not args.csv:
            raise SystemExit("Provide --csv path")
        import_recipients(args.csv)
    if args.send:
        if not args.campaign:
            raise SystemExit("Provide --campaign name")
        send_cli(args.campaign)
    if args.smtp_test:
        smtp_test()


if __name__ == "__main__":
    main()
