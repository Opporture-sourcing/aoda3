"""Pydantic request models."""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

_PHONE_ALLOWED = re.compile(r"^\+?[0-9\s().\-]+$")
ScanLevel = Literal["A", "AA", "AAA"]
SCAN_LEVELS = [
    {"id": "A", "label": "Level A", "description": "Essential barriers only"},
    {"id": "AA", "label": "Level AA", "description": "AODA / WCAG 2.2 AA standard"},
    {"id": "AAA", "label": "Level AAA", "description": "Highest, most thorough"},
]
LEVEL_LABELS = {lv["id"]: lv["label"] for lv in SCAN_LEVELS}


def _with_scheme(v: str) -> str:
    v = v.strip()
    return v if "://" in v else "https://" + v


def clean_name(v: str) -> str:
    v = " ".join(v.split())
    if len(v) < 2:
        raise ValueError("Name must be at least 2 characters")
    if not re.search(r"[^\W\d_]", v):
        raise ValueError("Name must contain letters")
    return v


def clean_phone(v: str) -> str:
    v = " ".join(v.split())
    digits = re.sub(r"\D", "", v)
    if not _PHONE_ALLOWED.match(v) or not 7 <= len(digits) <= 15:
        raise ValueError("Enter a valid phone number (7–15 digits, optional leading +)")
    return v


class ContactFields(BaseModel):
    user_name: str = Field(..., min_length=1, max_length=120)
    email: EmailStr
    phone: str = Field(..., min_length=1, max_length=32)

    _name = field_validator("user_name")(classmethod(lambda cls, v: clean_name(v)))
    _phone = field_validator("phone")(classmethod(lambda cls, v: clean_phone(v)))


class ScanCreateRequest(BaseModel):
    """Step 1 (website URL, scanning level, subdomains) + Step 2 (CAPTCHA token).

    The contact details are optional: the original scan form sends them with the scan (the report is e-mailed
    when ready); the step-by-step wizard asks for them after the scan (POST /api/scans/{id}/unlock).
    When any contact field is sent, all three are required."""
    website_url: str = Field(..., min_length=4, max_length=2048)
    scan_level: ScanLevel = "AA"
    subdomains: list[str] = Field(default_factory=list, max_length=20)
    force_rescan: bool = False
    captcha_token: str = Field("", max_length=4096)
    user_name: Optional[str] = Field(None, max_length=120)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=32)

    @field_validator("website_url")
    @classmethod
    def _url(cls, v: str) -> str:
        return _with_scheme(v)

    @field_validator("subdomains")
    @classmethod
    def _subs(cls, v: list[str]) -> list[str]:
        return [s.strip() for s in v if s and s.strip()]

    @field_validator("user_name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        return clean_name(v) if v and v.strip() else None

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return clean_phone(v) if v and v.strip() else None

    @field_validator("email", mode="before")
    @classmethod
    def _email(cls, v):
        return v if v and str(v).strip() else None

    @model_validator(mode="after")
    def _contact_complete(self):
        given = [f for f in ("user_name", "email", "phone") if getattr(self, f)]
        if given and len(given) < 3:
            missing = [f for f in ("user_name", "email", "phone") if not getattr(self, f)][0]
            raise ValueError(f"{missing}: this field is required")
        return self


class UnlockRequest(ContactFields):
    """Contact details required to unlock the detailed report (dashboard flow)."""


class LoginLinkRequest(BaseModel):
    email: EmailStr


# ---------------------------------------------------------------- password sign-in & profile
class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=200)
    new_password: str = Field(..., min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field("", max_length=128)
    new_password: str = Field(..., min_length=1, max_length=128)


class ProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(None, max_length=120)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=32)

    @field_validator("full_name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        return clean_name(v) if v is not None else None

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return clean_phone(v) if v else v


# ---------------------------------------------------------------- super admin
Role = Literal["super_admin", "user"]
UserStatus = Literal["pending", "active", "inactive"]


class AdminUserUpdate(BaseModel):
    full_name: Optional[str] = Field(None, max_length=120)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=32)
    status: Optional[UserStatus] = None          # the role can't be changed here (super admins aren't managed)

    @field_validator("full_name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        return clean_name(v) if v is not None else None

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return clean_phone(v) if v else v


class SettingsUpdate(BaseModel):
    values: dict[str, object] = Field(..., description="setting key -> new value")
