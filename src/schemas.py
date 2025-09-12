from datetime import datetime
from pydantic import BaseModel, EmailStr


class CampaignCreate(BaseModel):
    name: str
    subject: str
    html_body: str
    text_body: str


class CampaignSummary(BaseModel):
    id: int
    name: str
    subject: str
    created_at: datetime
    total_recipients: int
    sent: int
    failed: int
    opens: int
    unique_opens: int

    class Config:
        from_attributes = True


class RecipientCreate(BaseModel):
    email: EmailStr
    name: str
