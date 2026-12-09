import datetime

from pydantic import BaseModel


class LegalSettings(BaseModel):
    # Current MSA version (the date the MSA was finalized); optional, empty when unset
    msa_version: str = ""
    # Day the MSA starts being enforced in admin; unset keeps enforcement off
    msa_effective_from: datetime.date | None = None
    msa_grace_days: int = 60
    # Accounts created before this day get the grace period; defaults to msa_effective_from
    msa_grace_signup_cutoff: datetime.date | None = None
    # Lets users set their own MSA test settings; dev only
    msa_test_overrides_enabled: bool = False
