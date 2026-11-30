from collections.abc import Sequence
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from haatly.inventory.app.availability import Availability
from haatly.inventory.app.ports import StockLevel, VariantNotInStoreError
from haatly.inventory.app.stock import Stock, StockChange
from haatly.inventory.domain.model import MAX_QUANTITY, MovementKind
from haatly.ledger.public import IntentStatus
from haatly.platform.public import ApiError, Outcome, TenantContext, idempotent
from haatly.stores.public import ContextDep, SellerContextDep

Quantity = Annotated[int, Field(gt=0, le=MAX_QUANTITY, strict=True)]
CHANGE_STATUS = {IntentStatus.APPLIED: status.HTTP_201_CREATED, IntentStatus.PENDING: 202}


class StockChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"quantity": 1}]})

    quantity: Quantity


class StockChangeOut(BaseModel):
    movement_id: UUID
    kind: str
    variant_id: UUID
    quantity: int
    status: str

    @classmethod
    def of(cls, change: StockChange) -> "StockChangeOut":
        return cls(
            movement_id=change.movement_id,
            kind=change.kind.value,
            variant_id=change.line.variant_id,
            quantity=change.line.quantity,
            status=change.status.value,
        )


class StockLevelOut(BaseModel):
    variant_id: UUID
    on_hand: int
    held: int
    available: int

    @classmethod
    def of(cls, level: StockLevel) -> "StockLevelOut":
        return cls(
            variant_id=level.variant_id,
            on_hand=level.on_hand,
            held=level.held,
            available=level.available,
        )


def stock_of(request: Request) -> Stock:
    stock: Stock = request.app.state.stock
    return stock


def outcome_of(change: StockChange) -> Outcome:
    code = CHANGE_STATUS.get(change.status)
    if code is None:
        raise ApiError(status.HTTP_409_CONFLICT, "insufficient_stock", "not enough stock")
    return code, StockChangeOut.of(change).model_dump(mode="json")


async def change_stock(
    request: Request,
    context: TenantContext,
    kind: MovementKind,
    variant_id: UUID,
    quantity: int,
) -> Response:
    async def run() -> Outcome:
        try:
            change = await stock_of(request).change(context, kind, variant_id, quantity)
        except VariantNotInStoreError as error:
            raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "no such variant") from error
        return outcome_of(change)

    return await idempotent(request, context, f"stock:{context.store_id}", run)


router = APIRouter()
RESPONSES: dict[int | str, dict[str, Any]] = {201: {"model": StockChangeOut}}


@router.post("/seller/variants/{variant_id}/stock/receipts", responses=RESPONSES)
async def receive_stock(
    request: Request, variant_id: UUID, body: StockChangeIn, context: SellerContextDep
) -> Response:
    return await change_stock(request, context, MovementKind.RECEIPT, variant_id, body.quantity)


@router.post("/seller/variants/{variant_id}/stock/write-downs", responses=RESPONSES)
async def write_down_stock(
    request: Request, variant_id: UUID, body: StockChangeIn, context: SellerContextDep
) -> Response:
    return await change_stock(request, context, MovementKind.WRITE_DOWN, variant_id, body.quantity)


@router.get("/seller/stock")
async def seller_stock(request: Request, context: SellerContextDep) -> Sequence[StockLevelOut]:
    return [StockLevelOut.of(level) for level in await stock_of(request).levels(context)]


@router.get("/stock-states")
async def stock_states(
    request: Request,
    context: ContextDep,
    variant: Annotated[list[UUID], Query(max_length=50)],
) -> dict[str, str]:
    availability: Availability = request.app.state.availability
    states = await availability.states(context, variant)
    return {str(key): value.value for key, value in states.items()}
