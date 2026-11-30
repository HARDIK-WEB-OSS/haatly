from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.platform.public import SqlUnitOfWork, TenantContext
from haatly.shopping.adapters.sql_shopping import (
    SqlAddressRepository,
    SqlCartRepository,
    SqlWishlistRepository,
)


class SqlShoppingUnitOfWork(SqlUnitOfWork):
    @property
    def wishlist(self) -> SqlWishlistRepository:
        return SqlWishlistRepository(self.connection)

    @property
    def cart(self) -> SqlCartRepository:
        return SqlCartRepository(self.connection)

    @property
    def addresses(self) -> SqlAddressRepository:
        return SqlAddressRepository(self.connection)


class SqlShoppingUnitOfWorkFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def __call__(self, context: TenantContext) -> SqlShoppingUnitOfWork:
        return SqlShoppingUnitOfWork(self.engine, context)
