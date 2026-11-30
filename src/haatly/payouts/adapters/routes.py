from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from haatly.payouts.app.payouts import Payouts
from haatly.payouts.app.ports import PayoutStatement
from haatly.stores.public import SellerContextDep


class PayoutOut(BaseModel):
    id: UUID
    status: str
    amount_paise: int
    created_at: datetime
    orders: int


class StatementOut(BaseModel):
    ready_paise: int
    ready_orders: int
    paid_out_paise: int
    payouts: list[PayoutOut]

    @classmethod
    def of(cls, statement: PayoutStatement) -> "StatementOut":
        return cls(
            ready_paise=statement.ready_paise,
            ready_orders=statement.ready_orders,
            paid_out_paise=statement.paid_out_paise,
            payouts=[
                PayoutOut(
                    id=payout.id,
                    status=payout.status.value,
                    amount_paise=payout.amount_paise,
                    created_at=payout.created_at,
                    orders=payout.orders,
                )
                for payout in statement.payouts
            ],
        )


def payouts_of(request: Request) -> Payouts:
    payouts: Payouts = request.app.state.payouts
    return payouts


PayoutsDep = Annotated[Payouts, Depends(payouts_of)]
router = APIRouter()


@router.get("/seller/payouts")
async def statement(context: SellerContextDep, payouts: PayoutsDep) -> StatementOut:
    return StatementOut.of(await payouts.statement(context))
