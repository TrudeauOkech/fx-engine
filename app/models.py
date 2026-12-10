import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.currency import Currency

_CURRENCIES = ", ".join(f"'{currency}'" for currency in Currency)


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
        CheckConstraint(f"currency IN ({_CURRENCIES})", name="ck_balances_currency"),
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
    source: Mapped[str] = mapped_column(String(64))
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


class Quote(Base):
    """A fixed price. Execution uses these stored amounts and never reprices."""

    __tablename__ = "quotes"
    __table_args__ = (
        CheckConstraint(
            "source_amount > 0 AND destination_amount > 0",
            name="ck_quotes_amounts_positive",
        ),
        CheckConstraint(
            f"source_currency IN ({_CURRENCIES})"
            f" AND destination_currency IN ({_CURRENCIES})"
            " AND source_currency <> destination_currency",
            name="ck_quotes_currencies",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    source_currency: Mapped[str] = mapped_column(String(3))
    destination_currency: Mapped[str] = mapped_column(String(3))
    source_amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))
    destination_amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))
    effective_rate: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    spread: Mapped[Decimal] = mapped_column(Numeric())
    legs: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
    rate_snapshot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rate_snapshots.id"))
    correlation_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Transaction(Base):
    """One executed quote. Rows are never updated."""

    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("quote_id", name="uq_transactions_quote_id"),
        UniqueConstraint(
            "customer_id",
            "idempotency_key",
            name="uq_transactions_customer_id_idempotency_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    quote_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("quotes.id"))
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    idempotency_key: Mapped[str] = mapped_column(String(255))
    source_currency: Mapped[str] = mapped_column(String(3))
    destination_currency: Mapped[str] = mapped_column(String(3))
    source_amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))
    destination_amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LedgerEntry(Base):
    """One change to a balance. Summing a customer's entries gives their balances."""

    __tablename__ = "ledger_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["customer_id", "currency"],
            ["balances.customer_id", "balances.currency"],
            name="fk_ledger_entries_balance",
        ),
        CheckConstraint("amount <> 0", name="ck_ledger_entries_amount_non_zero"),
        # NULLs are distinct, so a customer can still have many manual credits.
        UniqueConstraint(
            "transaction_id", "currency", name="uq_ledger_entries_transaction_currency"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    customer_id: Mapped[uuid.UUID]
    currency: Mapped[str] = mapped_column(String(3))
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))
    # NULL means a manual credit.
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
