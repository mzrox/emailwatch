from __future__ import annotations
import os
import json
from datetime import datetime
from typing import Iterable

import msal
import requests
from sqlalchemy.orm import Session

from . import config
from .models import Campaign, Recipient, SendEvent
from .deliverability import personalize


def _ensure_cache():
    cache = msal.SerializableTokenCache()
    if os.path.exists(config.TOKEN_CACHE_PATH):
        with open(config.TOKEN_CACHE_PATH, "r", encoding="utf-8") as f:
            cache.deserialize(f.read())
    return cache


def graph_login():
    if not config.GRAPH_CLIENT_ID:
        raise RuntimeError("Set GRAPH_CLIENT_ID in .env before graph login")
    cache = _ensure_cache()
    app = msal.PublicClientApplication(
        client_id=config.GRAPH_CLIENT_ID,
        authority=f"https://login.microsoftonline.com/{config.GRAPH_TENANT}",
        token_cache=cache,
    )
    flow = app.initiate_device_flow(scopes=["Mail.Send"])
    if "user_code" not in flow:
        raise RuntimeError("Failed to start device code flow")
    print(f"To authorize, open {flow['verification_uri']} and enter code: {flow['user_code']}")
    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        raise RuntimeError(f"Graph auth failed: {result}")
    with open(config.TOKEN_CACHE_PATH, "w", encoding="utf-8") as f:
        f.write(cache.serialize())
    return True


def _get_token() -> str:
    cache = _ensure_cache()
    app = msal.PublicClientApplication(
        client_id=config.GRAPH_CLIENT_ID,
        authority=f"https://login.microsoftonline.com/{config.GRAPH_TENANT}",
        token_cache=cache,
    )
    accounts = app.get_accounts()
    result = None
    if accounts:
        result = app.acquire_token_silent(["Mail.Send"], account=accounts[0])
    if not result or "access_token" not in result:
        raise RuntimeError("No valid Graph token; run --graph-login")
    return result["access_token"]


def send_campaign_graph(db: Session, campaign: Campaign, recipients: Iterable[Recipient]):
    token = _get_token()
    url = "https://graph.microsoft.com/v1.0/me/sendMail"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    for recipient in recipients:
        send_event = SendEvent(campaign=campaign, recipient=recipient)
        db.add(send_event)
        db.commit()
        db.refresh(send_event)

        subject = personalize(campaign.subject, recipient.name)
        html = personalize(campaign.html_body, recipient.name)
        text = personalize(campaign.text_body, recipient.name)
        pixel_url = f"{config.TRACKING_BASE_URL}/t/{send_event.token}.gif"
        html_with_pixel = (html or text or "") + f"\n<img src=\"{pixel_url}\" alt=\"\" width=\"1\" height=\"1\" style=\"display:none;\" />"
        body_type = "HTML" if html else "Text"
        payload = {
            "message": {
                "subject": subject,
                "body": {"contentType": body_type, "content": html_with_pixel if html else text},
                "toRecipients": [{"emailAddress": {"address": recipient.email}}],
                "from": {"emailAddress": {"address": config.SENDER_EMAIL}},
            },
            "saveToSentItems": True,
        }
        try:
            resp = requests.post(url, headers=headers, data=json.dumps(payload), timeout=30)
            if resp.status_code in (202, 200):
                send_event.status = "sent"
                send_event.sent_at = datetime.utcnow()
            else:
                send_event.status = "failed"
                send_event.error = f"Graph send failed {resp.status_code}: {resp.text}"[:490]
        except Exception as e:  # noqa: BLE001
            send_event.status = "failed"
            send_event.error = str(e)[:490]
        finally:
            db.add(send_event)
            db.commit()