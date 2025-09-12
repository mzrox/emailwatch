from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional
import re

import streamlit as st
from sqlalchemy import func, select, case

from src.db import SessionLocal, init_db
from src.models import Campaign, Recipient, SendEvent, OpenEvent
from src.email_sender import send_campaign as send_campaign_smtp
from src import config


@contextmanager
def get_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_campaign_summaries(db, start: Optional[datetime], end: Optional[datetime]):
    # Aggregate sends and opens per campaign in a time window (by send created_at)
    se = SendEvent
    query = select(
        Campaign.id,
        Campaign.name,
        func.count(se.id),
        func.sum(case((se.status == "sent", 1), else_=0)),
        func.sum(case((se.status == "failed", 1), else_=0)),
    ).join(se, se.campaign_id == Campaign.id, isouter=True)
    if start:
        query = query.where(se.created_at >= start)
    if end:
        query = query.where(se.created_at <= end)
    query = query.group_by(Campaign.id, Campaign.name).order_by(Campaign.created_at.desc())
    rows = db.execute(query).all()

    # Opens per campaign
    oe = OpenEvent
    opens_query = select(Campaign.id, func.count(oe.id)).join(SendEvent, SendEvent.campaign_id == Campaign.id).join(
        oe, oe.send_event_id == SendEvent.id, isouter=True
    )
    if start:
        opens_query = opens_query.where(SendEvent.created_at >= start)
    if end:
        opens_query = opens_query.where(SendEvent.created_at <= end)
    opens_query = opens_query.group_by(Campaign.id)
    opens_map = {cid: cnt for cid, cnt in db.execute(opens_query).all()}

    data = []
    for cid, name, total, sent, failed in rows:
        total = total or 0
        sent = sent or 0
        failed = failed or 0
        opened = opens_map.get(cid, 0) or 0
        data.append({
            "id": cid,
            "name": name,
            "total_sends": int(total),
            "sent": int(sent),
            "failed": int(failed),
            "opens": int(opened),
            "open_rate": f"{(opened / sent * 100):.1f}%" if sent else "0.0%",
        })
    return data


def ui_campaigns():
    st.header("Campaigns")
    col1, col2 = st.columns(2)
    with col1:
        start = st.date_input("Start date", value=(datetime.now(timezone.utc).date() - timedelta(days=30)))
    with col2:
        end = st.date_input("End date", value=datetime.now(timezone.utc).date())
    start_dt = datetime.combine(start, datetime.min.time()) if start else None
    end_dt = datetime.combine(end, datetime.max.time()) if end else None
    with get_session() as db:
        data = get_campaign_summaries(db, start_dt, end_dt)
    st.subheader("Summary")
    st.dataframe(data, use_container_width=True, hide_index=True)

    st.subheader("Create new campaign")
    with st.form("create_campaign_form", clear_on_submit=True):
        c_name = st.text_input("Name", key="create_c_name")
        c_subject = st.text_input("Subject", key="create_c_subject")
        c_html = st.text_area("HTML Body", height=200, key="create_c_html")
        c_text = st.text_area("Text Body (fallback)", height=120, key="create_c_text")
        submitted = st.form_submit_button("Create campaign")
        if submitted:
            if not c_name.strip():
                st.error("Name is required.")
            elif not c_subject.strip():
                st.error("Subject is required.")
            elif not (c_html.strip() or c_text.strip()):
                st.error("Provide at least HTML or Text body.")
            else:
                with get_session() as db:
                    exists = db.scalar(select(Campaign).where(Campaign.name == c_name.strip()))
                    if exists:
                        st.error("A campaign with this name already exists.")
                    else:
                        camp = Campaign(
                            name=c_name.strip(),
                            subject=c_subject.strip(),
                            html_body=c_html.strip() or "",
                            text_body=c_text.strip() or "",
                        )
                        db.add(camp)
                        db.commit()
                        st.success("Campaign created.")
                        st.rerun() if hasattr(st, "rerun") else st.experimental_rerun()

    st.subheader("Edit or delete campaign")
    with get_session() as db:
        camps = db.execute(select(Campaign).order_by(Campaign.created_at.desc())).scalars().all()
    if not camps:
        st.info("No campaigns to edit.")
        return
    selected = st.selectbox(
        "Select campaign",
        camps,
        format_func=lambda c: f"{c.id} - {c.name}",
        key="edit_campaign_select",
    )
    c_edit_name = st.text_input("Name", value=selected.name, key="edit_c_name")
    c_edit_subject = st.text_input("Subject", value=selected.subject, key="edit_c_subject")
    c_edit_html = st.text_area("HTML Body", value=selected.html_body, height=200, key="edit_c_html")
    c_edit_text = st.text_area("Text Body (fallback)", value=selected.text_body, height=120, key="edit_c_text")
    col_a, col_b = st.columns(2)
    with col_a:
        if st.button("Save changes", key="save_campaign"):
            if not c_edit_name.strip():
                st.error("Name is required.")
            elif not c_edit_subject.strip():
                st.error("Subject is required.")
            elif not (c_edit_html.strip() or c_edit_text.strip()):
                st.error("Provide at least HTML or Text body.")
            else:
                with get_session() as db:
                    camp = db.get(Campaign, selected.id)
                    if not camp:
                        st.error("Campaign not found.")
                    else:
                        name_dupe = db.scalar(
                            select(Campaign).where(Campaign.name == c_edit_name.strip(), Campaign.id != selected.id)
                        )
                        if name_dupe:
                            st.error("Another campaign already uses this name.")
                        else:
                            camp.name = c_edit_name.strip()
                            camp.subject = c_edit_subject.strip()
                            camp.html_body = c_edit_html.strip() or ""
                            camp.text_body = c_edit_text.strip() or ""
                            db.add(camp)
                            db.commit()
                            st.success("Saved.")
                            st.rerun() if hasattr(st, "rerun") else st.experimental_rerun()
    with col_b:
        if st.button("Delete campaign", key="delete_campaign"):
            with get_session() as db:
                camp = db.get(Campaign, selected.id)
                if not camp:
                    st.error("Campaign not found.")
                else:
                    # Safe delete: prevent removal if there are sends
                    send_count = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.campaign_id == camp.id)) or 0
                    if send_count:
                        st.error("Cannot delete: campaign has send history.")
                    else:
                        db.delete(camp)
                        db.commit()
                        st.success("Deleted.")
                        st.rerun() if hasattr(st, "rerun") else st.experimental_rerun()


def ui_recipients():
    st.header("Recipients")
    with get_session() as db:
        recs = db.execute(select(Recipient).order_by(Recipient.created_at.desc()).limit(1000)).scalars().all()
    st.subheader("All recipients (latest 1000)")
    st.dataframe(
        [{"id": r.id, "email": r.email, "name": r.name, "created_at": r.created_at} for r in recs],
        use_container_width=True,
        hide_index=True,
    )

    st.subheader("Add new recipient")
    with st.form("add_recipient_form", clear_on_submit=True):
        new_email = st.text_input("Email", key="add_email")
        new_name = st.text_input("Name", key="add_name")
        submitted = st.form_submit_button("Add")
        if submitted:
            email_ok = re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", new_email or "") is not None
            if not email_ok:
                st.error("Enter a valid email.")
            else:
                with get_session() as db:
                    exists = db.scalar(select(Recipient).where(Recipient.email == new_email))
                    if exists:
                        st.warning("Recipient already exists.")
                    else:
                        r = Recipient(email=new_email.strip(), name=(new_name or "").strip())
                        db.add(r)
                        db.commit()
                        st.success("Recipient added.")
                st.experimental_rerun() if hasattr(st, "experimental_rerun") else st.rerun()

    st.subheader("Edit recipient")
    if not recs:
        st.info("No recipients yet.")
        return
    rec = st.selectbox("Select recipient", recs, format_func=lambda r: f"{r.email} ({r.name})", key="edit_recipient_select")
    edit_email = st.text_input("Email", value=rec.email, key="edit_email")
    edit_name = st.text_input("Name", value=rec.name, key="edit_name")
    col1, col2 = st.columns(2)
    with col1:
        if st.button("Save changes", key="save_recipient"):
            email_ok = re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", edit_email or "") is not None
            if not email_ok:
                st.error("Enter a valid email.")
            else:
                with get_session() as db:
                    r = db.get(Recipient, rec.id)
                    if not r:
                        st.error("Recipient not found.")
                    else:
                        # Ensure email uniqueness
                        dupe = db.scalar(select(Recipient).where(Recipient.email == edit_email, Recipient.id != rec.id))
                        if dupe:
                            st.error("Another recipient already uses this email.")
                        else:
                            r.email = edit_email.strip()
                            r.name = (edit_name or "").strip()
                            db.add(r)
                            db.commit()
                            st.success("Saved.")
                            st.rerun() if hasattr(st, "rerun") else st.experimental_rerun()
    with col2:
        if st.button("Delete recipient", key="delete_recipient"):
            with get_session() as db:
                r = db.get(Recipient, rec.id)
                if not r:
                    st.error("Recipient not found.")
                else:
                    # Prevent deletion if referenced by sends unless you want cascade; keep simple safe behavior
                    has_sends = db.scalar(select(func.count(SendEvent.id)).where(SendEvent.recipient_id == r.id)) or 0
                    if has_sends:
                        st.error("Cannot delete: recipient has send history.")
                    else:
                        db.delete(r)
                        db.commit()
                        st.success("Deleted.")
                        st.rerun() if hasattr(st, "rerun") else st.experimental_rerun()


def ui_sends():
    st.header("Sends")
    with get_session() as db:
        campaigns = db.execute(select(Campaign).order_by(Campaign.created_at.desc())).scalars().all()
    if not campaigns:
        st.info("No campaigns. Create one via CLI first.")
        return
    campaign = st.selectbox("Campaign", campaigns, format_func=lambda c: f"{c.id} - {c.name}", key="sends_campaign_select")
    with get_session() as db:
        s = SendEvent
        r = Recipient
        oe = OpenEvent
        q = (
            select(
                s.id,
                r.email,
                s.status,
                s.error,
                s.created_at,
                s.sent_at,
                func.count(oe.id).label("open_count"),
            )
            .join(r, s.recipient_id == r.id)
            .join(oe, oe.send_event_id == s.id, isouter=True)
            .where(s.campaign_id == campaign.id)
            .group_by(s.id, r.email, s.status, s.error, s.created_at, s.sent_at)
            .order_by(s.id.desc())
            .limit(500)
        )
        results = db.execute(q).all()
        rows = [
            {
                "id": id_,
                "email": email,
                "status": status,
                "error": error or "",
                "created_at": created_at,
                "sent_at": sent_at,
                "opens": int(open_count or 0),
            }
            for id_, email, status, error, created_at, sent_at, open_count in results
        ]
    st.dataframe(rows, use_container_width=True, hide_index=True)


def ui_opens():
    st.header("Opens (recent)")
    limit = st.slider("Show last N opens", 10, 500, 100)
    with get_session() as db:
        q = (
            select(OpenEvent, SendEvent, Campaign, Recipient)
            .join(SendEvent, OpenEvent.send_event_id == SendEvent.id)
            .join(Campaign, SendEvent.campaign_id == Campaign.id)
            .join(Recipient, SendEvent.recipient_id == Recipient.id)
            .order_by(OpenEvent.id.desc())
            .limit(limit)
        )
        rows = db.execute(q).all()
    data = []
    for oe, se, c, r in rows:
        data.append({
            "opened_at": oe.opened_at,
            "campaign": c.name,
            "recipient": r.email,
            "send_id": se.id,
            "user_agent": oe.user_agent or "",
            "ip": oe.ip or "",
        })
    st.dataframe(data, use_container_width=True, hide_index=True)


def ui_send_campaign():
    st.header("Send Campaign")
    st.caption("Sends via current SMTP settings (.env). Tracks opens via the FastAPI pixel server.")
    # Warn if tracking URL is not publicly reachable
    if any(host in (config.TRACKING_BASE_URL or "").lower() for host in ["localhost", "127.0.0.1", "0.0.0.0"]):
        st.warning("TRACKING_BASE_URL points to localhost. External recipients cannot reach this to log opens. Use a public URL (e.g., via a tunnel or server) and update .env.")
    with get_session() as db:
        campaigns = db.execute(select(Campaign).order_by(Campaign.created_at.desc())).scalars().all()
        recips = db.execute(select(Recipient).order_by(Recipient.created_at.desc())).scalars().all()
        recips_count = len(recips)
    if not campaigns:
        st.info("No campaigns found.")
        return
    st.text(f"Recipients in DB: {recips_count}")
    campaign = st.selectbox("Campaign", campaigns, format_func=lambda c: f"{c.id} - {c.name}", key="send_campaign_select")

    st.subheader("Select recipients")
    if recips_count == 0:
        st.info("No recipients in the database. Add recipients first.")
        return

    # Build selection table with checkboxes and persist across reruns
    prev_rows = st.session_state.get("send_rows")
    prev_map = {row["id"]: bool(row.get("select")) for row in prev_rows} if prev_rows else {}
    table_rows = []
    for r in recips:
        table_rows.append({
            "select": prev_map.get(r.id, False),
            "id": r.id,
            "email": r.email,
            "name": r.name,
        })

    sel_all = st.checkbox("Select all", key="send_select_all")
    if sel_all:
        for row in table_rows:
            row["select"] = True

    edited = st.data_editor(
        table_rows,
        key="send_recipients_editor",
        hide_index=True,
        use_container_width=True,
        num_rows="fixed",
        column_config={
            "select": st.column_config.CheckboxColumn("Send?"),
            "id": st.column_config.NumberColumn("ID", disabled=True),
            "email": st.column_config.TextColumn("Email", disabled=True),
            "name": st.column_config.TextColumn("Name", disabled=True),
        },
    )
    # Persist edited state
    st.session_state["send_rows"] = edited
    selected_ids = [row["id"] for row in edited if row.get("select")]
    st.caption(f"Selected: {len(selected_ids)}")

    send_disabled = (len(selected_ids) == 0)
    if st.button("Send to selected", type="primary", disabled=send_disabled):
        with get_session() as db:
            # Reload campaign and recipients in this session to avoid detached instances
            camp = db.get(Campaign, campaign.id)
            if not camp:
                st.error("Campaign not found.")
            else:
                chunk_ids = selected_ids
                if not chunk_ids:
                    st.warning("No recipients selected.")
                else:
                    recips_to_send = db.execute(
                        select(Recipient).where(Recipient.id.in_(chunk_ids))
                    ).scalars().all()
                    send_campaign_smtp(db, camp, recips_to_send)
                    st.success("Send complete.")


def ui_tracking_server():
    st.header("Tracking Server")
    st.caption("This app uses src.tracking_server on port 8000 for the open pixel.")
    st.text(f"TRACKING_BASE_URL: {config.TRACKING_BASE_URL}")
    if any(host in (config.TRACKING_BASE_URL or "").lower() for host in ["localhost", "127.0.0.1", "0.0.0.0"]):
        st.warning("External opens won't be logged when TRACKING_BASE_URL is localhost. Expose your server publicly and update .env.")
    server_running = False
    try:
        import socket
        with socket.create_connection(("127.0.0.1", 8000), timeout=0.5):
            server_running = True
    except Exception:
        server_running = False
    st.write(f"Status: {'Running' if server_running else 'Stopped'}")

    def start_server():
        return subprocess.Popen([
            "./.venv/bin/python", "-m", "uvicorn", "src.tracking_server:app", "--host", "0.0.0.0", "--port", "8000"
        ], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

    if not server_running:
        if st.button("Start server"):
            start_server()
            # Streamlit >= 1.27 uses st.rerun; keep fallback for older versions
            if hasattr(st, "rerun"):
                st.rerun()
            elif hasattr(st, "experimental_rerun"):
                st.experimental_rerun()
    else:
        st.info("Server was started outside Streamlit; stop it in that terminal if needed.")


def main():
    st.set_page_config(page_title="EmailWatch Dashboard", layout="wide")
    st.title("EmailWatch Dashboard")
    st.sidebar.header("Actions")
    if st.sidebar.button("Initialize DB"):
        init_db()
        st.sidebar.success("DB initialized")
    st.sidebar.markdown("""
    Limitations:
    - Exact Inbox/Spam/Promotions placement for arbitrary recipients cannot be detected.
    - Use seed inboxes you control if you need placement testing.
    """)

    tabs = st.tabs(["Recipients", "Campaigns", "Sends", "Opens", "Send", "Tracking server"])
    with tabs[0]:
        ui_recipients()
    with tabs[1]:
        ui_campaigns()
    with tabs[2]:
        ui_sends()
    with tabs[3]:
        ui_opens()
    with tabs[4]:
        ui_send_campaign()
    with tabs[5]:
        ui_tracking_server()


if __name__ == "__main__":
    main()
