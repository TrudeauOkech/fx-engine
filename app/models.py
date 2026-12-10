import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.currency import Currency


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    balances: Mapped[list["Balance"]] = relationship(order_by="Balance.currency")


class Balance(Base):
    __tablename__ = "balances"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_balances_amount_non_negative"),
        CheckConstraint(
            "currency IN ('EUR', 'KES', 'NGN', 'USD')", name="ck_balances_currency"
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customers.id"), primary_key=True
    )
    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))


class RateSnapshot(Base):
    """Mid rates as units per 1 USD. Only fetched_at ever changes."""

    __tablename__ = "rate_snapshots"
    __table_args__ = (
        CheckConstraint(
            "eur > 0 AND kes > 0 AND ngn > 0", name="ck_rate_snapshots_positive"
        ),
        UniqueConstraint("provider_as_of", name="uq_rate_snapshots_provider_as_of"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    provider_as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
    eur: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    kes: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    ngn: Mapped[Decimal] = mapped_column(Numeric(24, 12))

    @property
    def usd_rates(self) -> dict[Currency, Decimal]:
        return {
            Currency.EUR: self.eur,
            Currency.KES: self.kes,
            Currency.NGN: self.ngn,
        }
