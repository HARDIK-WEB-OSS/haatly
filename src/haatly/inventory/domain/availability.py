from enum import StrEnum

LOW_STOCK = 3


class StockState(StrEnum):
    IN_STOCK = "in_stock"
    LOW = "low"
    OUT_OF_STOCK = "out_of_stock"


def state_of(available: int) -> StockState:
    if available <= 0:
        return StockState.OUT_OF_STOCK
    if available <= LOW_STOCK:
        return StockState.LOW
    return StockState.IN_STOCK
