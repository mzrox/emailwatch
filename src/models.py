import uuid
from datetime import datetime
from sqlalchemy import String, DateTime, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base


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
    status: Mapped[str] = mapped_column(String(30), default="pending")  # pending|sent|failed
    error: Mapped[str | None] = mapped_column(String(500))
    message_id: Mapped[str | None] = mapped_column(String(255), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True, default=lambda: uuid.uuid4().hex)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    campaign: Mapped[Campaign] = relationship(back_populates="sends")
    recipient: Mapped[Recipient] = relationship(back_populates="sends")
    opens: Mapped[list["OpenEvent"]] = relationship(back_populates="send_event")


class OpenEvent(Base):
    __tablename__ = "open_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    send_event_id: Mapped[int] = mapped_column(ForeignKey("send_event.id"), index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    ip: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    send_event: Mapped[SendEvent] = relationship(back_populates="opens")
