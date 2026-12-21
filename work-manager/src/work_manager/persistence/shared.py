"""Small shared primitives for repositories in one SQLAlchemy transaction."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from work_manager.application.queries import Page, PageQuery

RowT = TypeVar("RowT")
DomainT = TypeVar("DomainT")


@dataclass(slots=True)
class ReadScope:
    allows_history: bool = True


def fetch_page(
    session: Session,
    statement: Select[RowT],
    query: PageQuery,
    convert: Callable[[RowT], DomainT],
) -> Page[DomainT]:
    total = (
        session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        or 0
    )
    items = session.scalars(statement.limit(query.limit).offset(query.offset))
    return Page([convert(row) for row in items], total, query.limit, query.offset)
