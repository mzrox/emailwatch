from __future__ import annotations
import smtplib
import time
import socket
import ssl
import uuid
from datetime import datetime
from email.message import EmailMessage
from typing import Iterable
from tenacity import retry, stop_after_attempt, wait_exponential, RetryError
from sqlalchemy.orm import Session

from . import config
from .models import Campaign, Recipient, SendEvent
from .deliverability import sanitize_text, personalize, COMMON_HEADERS


def build_message(campaign: Campaign, recipient: Recipient, token: str) -> EmailMessage:
    msg = EmailMessage()
    subject = personalize(campaign.subject, recipient.name)
    html_body = personalize(campaign.html_body, recipient.name)
    text_body = personalize(campaign.text_body, recipient.name)

    # Tracking pixel
    pixel_url = f"{config.TRACKING_BASE_URL}/t/{token}.gif"
    tracking_img = f'<img src="{pixel_url}" alt="" width="1" height="1" style="display:none;" />'
    html_with_pixel = html_body + "\n" + tracking_img

    msg["Subject"] = sanitize_text(subject)
    msg["From"] = f"{config.SENDER_NAME} <{config.SENDER_EMAIL}>"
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
    # Use implicit TLS for providers that require 465, else STARTTLS on 587
    use_ssl = config.SMTP_USE_SSL or config.SMTP_PORT == 465
    if use_ssl:
        with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=context, timeout=30) as server:
            server.set_debuglevel(1)
            server.ehlo()
            server.login(config.SMTP_USERNAME, config.SMTP_PASSWORD)
            from_addr = config.SENDER_EMAIL
            to_addr = msg["To"]
            server.sendmail(from_addr, [to_addr], msg.as_string())
    else:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as server:
            server.set_debuglevel(1)
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(config.SMTP_USERNAME, config.SMTP_PASSWORD)
            from_addr = config.SENDER_EMAIL
            to_addr = msg["To"]
            server.sendmail(from_addr, [to_addr], msg.as_string())


def send_campaign(db: Session, campaign: Campaign, recipients: Iterable[Recipient]):
    # Validate credentials only when sending
    config.ensure_smtp_credentials()
    per_minute = max(1, config.RATE_LIMIT_PER_MINUTE)
    interval = 60 / per_minute
    batch_size = max(1, config.BATCH_SIZE)
    last_sent_time: float | None = None

    for idx, recipient in enumerate(recipients, start=1):
        send_event = SendEvent(campaign=campaign, recipient=recipient)
        db.add(send_event)
        db.commit()
        db.refresh(send_event)
        msg = build_message(campaign, recipient, send_event.token)
        try:
            _send_message(msg)
            send_event.status = "sent"
            send_event.sent_at = datetime.utcnow()
            send_event.message_id = msg["Message-ID"]
        except Exception as e:  # noqa: BLE001
            send_event.status = "failed"
            detail = str(e)
            if isinstance(e, RetryError) and e.last_attempt:
                try:
                    detail = str(e.last_attempt.exception())
                except Exception:  # noqa: BLE001
                    detail = str(e)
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
            # small pause between batches to mimic natural sending
            time.sleep(5)
