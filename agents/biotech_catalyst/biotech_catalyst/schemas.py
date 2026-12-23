from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, Field, ConfigDict,field_validator

class ClinicalSignalRecord(BaseModel):
    ticker: Optional[str] = Field(None, description="Stock ticker symbol for the sponsoring organization")
    cusip: Optional[str] = Field(None, description="CUSIP identifier for the sponsoring organization")
    sponsor: str = Field(description="Organization or individual sponsoring the clinical trial")
    failure_status: Optional[str] = Field(None, description="Status of the clinical trial failure (e.g., TERMINATED, SUSPENDED)")
    failure_post_date: str | None = None  # was datetime / Optional[datetime]
    nct_id: Optional[str] = Field(None, description="ClinicalTrials.gov identifier (e.g., NCT01234567)")
    trial_title: Optional[str] = Field(None, description="Official title of the clinical trial study")
    failure_reason: Optional[str] = Field(None, description="Detailed explanation for termination or suspension")

    model_config = ConfigDict(frozen=True)

    @field_validator("failure_post_date", mode="before")
    @classmethod
    def _coerce_failure_post_date(cls, value):
        if value is None:
            return None
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)


class ClinicalSignalResponse(BaseModel):
    reference_date: str = Field(description="Reference timestamp used for the query cutoff")
    signals: List[ClinicalSignalRecord] = Field(default_factory=list, description="List of extracted clinical trial signals")
    count: int = Field(default=0, description="Total number of signals retrieved")
    error: Optional[str] = Field(None, description="Error message if the query or processing failed")

    model_config = ConfigDict(frozen=True)


########### INSIDER ANALYST TOOLS SCHEMAS ###########
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


class InsiderSaleEntry(BaseModel):
    date: str
    name: str
    title: str
    value_sold: float

    model_config = ConfigDict(frozen=True)


class InsiderSalesSummary(BaseModel):
    total_dollars_dumped: float = 0.0
    significant_sales: List[InsiderSaleEntry] = Field(default_factory=list)
    error_message: Optional[str] = None

    model_config = ConfigDict(frozen=True)


class InsiderNewsArticle(BaseModel):
    date: str
    title: str

    model_config = ConfigDict(frozen=True)


class InsiderNewsSummary(BaseModel):
    articles: List[InsiderNewsArticle] = Field(default_factory=list)
    error_message: Optional[str] = None

    model_config = ConfigDict(frozen=True)


class InsiderSqueezeSummary(BaseModel):
    short_percent_of_float: float = 0.0
    free_float: float = 999_999_999.0
    is_historical: bool = False

    model_config = ConfigDict(frozen=True)


class InsiderAnalystDossier(BaseModel):
    """Validated insider, news, and squeeze bundle for a candidate ticker."""

    ticker: str
    as_of_date: Optional[str] = None
    insider: InsiderSalesSummary = Field(default_factory=InsiderSalesSummary)
    news: InsiderNewsSummary = Field(default_factory=InsiderNewsSummary)
    squeeze: InsiderSqueezeSummary = Field(default_factory=InsiderSqueezeSummary)

    model_config = ConfigDict(frozen=True)


class StagedInsidersResponse(BaseModel):
    count: int = 0
    staged_insiders: List[InsiderAnalystDossier] = Field(default_factory=list)
    error: Optional[str] = None

    model_config = ConfigDict(frozen=True)