import argparse
import csv
import sys
from pathlib import Path
import smtplib, ssl
from . import config
import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import init_db, SessionLocal
from .models import Campaign, Recipient
from .email_sender import send_campaign as send_campaign_smtp
# Graph support removed for SMTP-only setup


def load_file(path: str) -> str:
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"File not found: {path}")
    return p.read_text(encoding="utf-8")


def create_campaign(args):
    html_body = load_file(args.html_file)
    text_body = load_file(args.text_file)
    with SessionLocal() as db:
        if db.scalar(select(Campaign).where(Campaign.name == args.name)):
            raise SystemExit("Campaign name already exists")
        c = Campaign(name=args.name, subject=args.subject, html_body=html_body, text_body=text_body)
        db.add(c)
        db.commit()
        print(f"Created campaign id={c.id}")


def import_recipients(args):
    path = Path(args.csv)
    if not path.exists():
        raise SystemExit(f"File not found: {path}")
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


def send(args):
    with SessionLocal() as db:
        campaign = db.scalar(select(Campaign).where(Campaign.name == args.campaign))
        if not campaign:
            raise SystemExit("Campaign not found")
        recipients = db.scalars(select(Recipient)).all()
        if not recipients:
            raise SystemExit("No recipients")
    # SMTP-only send
    send_campaign_smtp(db, campaign, recipients)
    print("Send process complete")


def serve(args):
    uvicorn.run("src.tracking_server:app", host="0.0.0.0", port=8000, reload=False, workers=1)


def parse_args(argv):
    parser = argparse.ArgumentParser(description="EmailWatch CLI")
    parser.add_argument("--init-db", action="store_true")
    parser.add_argument("--create-campaign", action="store_true")
    parser.add_argument("--name")
    parser.add_argument("--subject")
    parser.add_argument("--html-file")
    parser.add_argument("--text-file")
    parser.add_argument("--import-recipients", action="store_true")
    parser.add_argument("--csv")
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--campaign")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--smtp-test", action="store_true")
    # Graph flags removed
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv or sys.argv[1:])
    if args.init_db:
        init_db()
        print("DB initialized")
    if args.create_campaign:
        if not all([args.name, args.subject, args.html_file, args.text_file]):
            raise SystemExit("Missing required campaign args")
        create_campaign(args)
    if args.import_recipients:
        if not args.csv:
            raise SystemExit("Provide --csv path")
        import_recipients(args)
    if args.send:
        if not args.campaign:
            raise SystemExit("Provide --campaign name")
        send(args)
    if args.serve:
        serve(args)
    if args.smtp_test:
        config.ensure_smtp_credentials()
        context = ssl.create_default_context()
        try:
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(config.SMTP_USERNAME, config.SMTP_PASSWORD)
            print("SMTP login successful.")
        except Exception as e:  # noqa: BLE001
            print(f"SMTP login failed: {e}")
    # Graph login removed


if __name__ == "__main__":  # pragma: no cover
    main()
