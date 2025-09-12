import re

def sanitize_text(text: str) -> str:
    # Basic cleanup to avoid spammy patterns
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned

def personalize(template: str, name: str) -> str:
    return template.replace("{{name}}", name)

COMMON_HEADERS = {
    "X-Mailer": "EmailWatch/1.0",
    "List-Unsubscribe": "<mailto:unsubscribe@example.com?subject=unsubscribe>",
}
