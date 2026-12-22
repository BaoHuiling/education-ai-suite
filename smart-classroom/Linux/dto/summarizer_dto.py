from pydantic import BaseModel, Field

from utils.session_manager import PATH_SAFE_SESSION_ID


class SummaryRequest(BaseModel):
    session_id: str = Field(pattern=PATH_SAFE_SESSION_ID)
