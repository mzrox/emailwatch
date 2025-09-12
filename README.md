# EmailWatch

Bulk email sending & open tracking system using any SMTP provider (e.g., Brevo, Elastic Email, Gmail App Password).

## Features
- Bulk campaign creation & sending via SMTP (STARTTLS)
- Per–recipient personalization (name merge tags: {{name}})
- Tracking pixel for opens (1x1 transparent GIF)
- Historical stats (campaign summary, per-send events, opens)
- Resilient sending with rate limiting + retry (exponential backoff)
- Deliverability best practices baked in (proper headers, plain + HTML, unsubscribe header, limited batch size)

## Hard Limits / Reality Check
You cannot programmatically guarantee Inbox vs Spam vs Promotions for arbitrary recipients nor detect where each landed. This system maximizes deliverability but cannot promise 100% inbox placement. For placement testing use seed/test mailboxes you control.

## Environment Variables (.env)
```
SENDER_NAME=Your Name
SENDER_EMAIL=you@yourdomain.com
TRACKING_BASE_URL=http://localhost:8000
RATE_LIMIT_PER_MINUTE=20
BATCH_SIZE=10
DB_URL=sqlite:///./emailwatch.db
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USERNAME=your_smtp_username
SMTP_PASSWORD=your_smtp_password
```

Outlook may throttle if you exceed reasonable limits. Adjust RATE_LIMIT_PER_MINUTE conservatively (10–30 typical for personal accounts). For higher volume use a dedicated ESP.

## Quick Start
1. Create `.env` from template above.
2. Install deps:
```
pip install -r requirements.txt
```
3. Initialize DB & run API (tracking + management):
```
python -m src.main --init-db --serve
```
4. Create a campaign (example):
```
python -m src.main --create-campaign --name "Welcome" --subject "Welcome {{name}}" --html-file examples/welcome.html --text-file examples/welcome.txt
```
5. Add recipients (CSV with headers: email,name):
```
python -m src.main --import-recipients recipients.csv
```
6. Send campaign:
```
python -m src.main --send --campaign "Welcome"
```
7. View stats (HTTP):
- `GET /stats/campaigns`
- `GET /stats/campaign/{campaign_id}/summary`

## Template Merge Tags
`{{name}}` is replaced with the recipient's name in subject, text, and HTML bodies.

## Unsubscribe (Optional)
Add an `List-Unsubscribe` header pointing to an email or URL you manage. Placeholder added; adapt to your needs.

## Deliverability Tips Implemented
- Plain text + HTML multipart
- Consistent Message-ID & Date headers
- Low sending velocity & batching
- Proper formatting & personalization
- Optionally configure SPF/DKIM/DMARC for your domain (external to this code). Without DKIM your deliverability may suffer.

## Disclaimer
Use responsibly. Do not send unsolicited bulk email. This is for legitimate, permission-based communication.

## Future Enhancements
- Bounce tracking (needs IMAP inbound processing)
- Click tracking (wrap links and log redirects)
- Seed inbox placement testing (requires seed mailbox credentials)
