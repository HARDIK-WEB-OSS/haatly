from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from haatly.inventory.kernel import Holds, Line
from haatly.ledger.kernel import Intent, IntentStatus
from haatly.ordering.app.ports import (
    NotAllowedToBuyError,
    Order,
    OrderingUnitOfWork,
    OrderNotFoundError,
    Placer,
    Transition,
    VariantOffer,
)
from haatly.ordering.domain.model import (
    CaptureOutcome,
    CheckoutLine,
    Delivery,
    OrderStatus,
    PricedLine,
    capture_outcome,
    check_limits,
    checkout_lines,
    move,
    total_of,
)
from haatly.platform.kernel import ActorRole, Clock, IdSource, NewEvent, TenantContext, record_event

ORDER_CHANGED = "ordering.order_changed"
HOLD_KIND = "inventory.hold"
REFUND_REASONS = {True: "amount_mismatch", False: "late_capture"}
RELEASING = frozenset({OrderStatus.EXPIRED, OrderStatus.CANCELLED, OrderStatus.REFUND_PENDING})


class OrderChangedConcurrentlyError(RuntimeError):
    pass


def placer_of(context: TenantContext) -> Placer:
    if context.role not in (ActorRole.BUYER, ActorRole.SELLER) or context.user_id is None:
        raise NotAllowedToBuyError
    return Placer(context.role, context.user_id, context.store_id)


def priced(lines: Sequence[CheckoutLine], offers: Sequence[VariantOffer]) -> tuple[PricedLine, ...]:
    by_variant = {offer.variant_id: offer for offer in offers}
    result = []
    for line in lines:
        offer = by_variant.get(line.variant_id)
        if offer is None or offer.price_paise is None:
            raise OrderNotFoundError
        result.append(PricedLine(line.variant_id, offer.label, line.quantity, offer.price_paise))
    return tuple(result)


@dataclass(frozen=True)
class PlacedOrder:
    order: Order
    hold: Intent


@dataclass(frozen=True)
class Changed:
    changed: bool
    intents: tuple[Intent, ...] = ()


@dataclass
class Ordering:
    ids: IdSource
    clock: Clock
    holds: Holds
    hold_seconds: int = 600

    async def place(
        self,
        uow: OrderingUnitOfWork,
        store_id: UUID,
        lines: Sequence[CheckoutLine],
        delivery: Delivery,
    ) -> PlacedOrder:
        placer = placer_of(uow.context)
        if placer.store_id == store_id:
            raise NotAllowedToBuyError
        wanted = checkout_lines(lines)
        await uow.orders.lock_buyer(placer.user_id)
        now = self.clock.now()
        usage = await uow.orders.live_usage(placer.user_id, now)
        check_limits(wanted, usage.orders, usage.units)
        fee = await uow.orders.fee_bps(store_id)
        if fee is None:
            raise OrderNotFoundError
        offers = await uow.orders.offers(store_id, [line.variant_id for line in wanted])
        priced_lines = priced(wanted, offers)
        held = tuple(Line(line.variant_id, line.quantity) for line in wanted)
        movement, intent = await self.holds.hold(uow, store_id, held, self.hold_seconds)
        order = Order(
            id=self.ids.new_id(),
            store_id=store_id,
            placer=placer,
            status=OrderStatus.PENDING_PAYMENT,
            total_paise=total_of(priced_lines),
            platform_fee_bps=fee,
            delivery=delivery,
            hold_id=movement.id,
            expires_at=now + timedelta(seconds=self.hold_seconds),
            placed_at=now,
            updated_at=now,
            lines=priced_lines,
        )
        await uow.orders.add(order)
        await self.announce(uow, order, None, OrderStatus.PENDING_PAYMENT, None)
        return PlacedOrder(order, intent)

    async def announce(
        self,
        uow: OrderingUnitOfWork,
        order: Order,
        current: OrderStatus | None,
        target: OrderStatus,
        reason: str | None,
    ) -> None:
        payload = {
            "order_id": str(order.id),
            "store_id": str(order.store_id),
            "from": None if current is None else current.value,
            "to": target.value,
            "reason": reason,
        }
        await record_event(uow, self.ids, self.clock, NewEvent(ORDER_CHANGED, order.id, payload))

    async def change(
        self,
        uow: OrderingUnitOfWork,
        order: Order,
        target: OrderStatus,
        reason: str | None = None,
        capture_id: UUID | None = None,
    ) -> Changed:
        move(order.status, target)
        transition = Transition(order.id, order.status, target, reason, capture_id)
        now = self.clock.now()
        if not await uow.orders.transition(transition, self.ids.new_id(), uow.context.role, now):
            return Changed(changed=False)
        await self.announce(uow, order, order.status, target, reason)
        if order.status is OrderStatus.PENDING_PAYMENT and target in RELEASING:
            return Changed(True, await self.release_all(uow, order))
        return Changed(changed=True)

    async def release_all(self, uow: OrderingUnitOfWork, order: Order) -> tuple[Intent, ...]:
        intent = await uow.intents.find_by_reference(HOLD_KIND, order.hold_id)
        hold = await uow.movements.get(order.hold_id)
        if intent is None or intent.status is not IntentStatus.APPLIED or hold is None:
            return ()
        released = []
        for position in range(len(hold.lines)):
            _, intent = await self.holds.release(uow, hold, position)
            released.append(intent)
        return tuple(released)

    async def capture(
        self, uow: OrderingUnitOfWork, order: Order, amount_paise: int
    ) -> tuple[CaptureOutcome, Changed]:
        outcome = capture_outcome(order.status, amount_matches=amount_paise == order.total_paise)
        if outcome is CaptureOutcome.PAY:
            hold = await uow.movements.get(order.hold_id)
            if hold is None:
                raise OrderNotFoundError
            capture, intent = await self.holds.capture(uow, hold)
            changed = await self.change(uow, order, OrderStatus.PAID, capture_id=capture.id)
            if not changed.changed:
                raise OrderChangedConcurrentlyError
            return outcome, Changed(changed=True, intents=(intent,))
        if outcome is CaptureOutcome.REFUND:
            reason = REFUND_REASONS[order.status is OrderStatus.PENDING_PAYMENT]
            return outcome, await self.change(uow, order, OrderStatus.REFUND_PENDING, reason)
        return outcome, Changed(changed=False)
