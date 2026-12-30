"""综合复盘接口。沿用统一认证、写守卫及事务；失败向外层传播以回滚整个请求。"""

from collections.abc import Generator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from app.core import Principal, db, principal
from app.modules.actions.domain import ActionError
from app.modules.matters.domain import MatterError
from .application import Summaries
from .domain import SummaryError
from .infrastructure import Repository
from .schemas import SaveSummary, SummaryResponse

router = APIRouter(prefix="/matters/{matter_id}/summary", tags=["business-summaries"])


def service(
    response: Response, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Generator[Summaries, None, None]:
    response.headers["Cache-Control"] = "no-store"
    try:
        yield Summaries(Repository(session, actor))
    except (SummaryError, ActionError, MatterError) as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc


Service = Annotated[Summaries, Depends(service)]
MatterId = Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,36}$")]


@router.get("", response_model=SummaryResponse)
def get_business_summary(
    matter_id: MatterId, matter_version: Annotated[int, Query(ge=1, le=2147483646)], s: Service
) -> dict[str, Any]:
    return {"data": s.read(matter_id, matter_version)}


@router.post("", response_model=SummaryResponse)
def save_business_summary(matter_id: MatterId, body: SaveSummary, s: Service) -> dict[str, Any]:
    return {"data": s.write(matter_id, body)}
