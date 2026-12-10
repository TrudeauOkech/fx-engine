from decimal import Decimal

from app.models import RateSnapshot


def add_rates(session, as_of, eur="0.8", kes="130", ngn="1400"):
    snapshot = RateSnapshot(
        source="test",
        provider_as_of=as_of,
        eur=Decimal(eur),
        kes=Decimal(kes),
        ngn=Decimal(ngn),
    )
    session.add(snapshot)
    session.commit()
    return snapshot.id
