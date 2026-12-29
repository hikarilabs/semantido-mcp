"""Builds the demo SQLite database: `python -m examples.markets.data data/markets.db`.

Deterministic (fixed seed): about 160 trades with 8 counterparties over November and December
2026, two legs per interest rate swap, daily FX rates, and a few cancelled trades. The tables
come from the same models the semantic layer is built from.
"""

import random
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from examples.markets.model import Base, Counterparty, FxRate, Trade, TradeLeg

START, END = date(2026, 11, 2), date(2026, 12, 16)
BASE_RATES = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "JPY": 0.0067}
PRODUCTS = {"IR": "IRS", "FX": "FX_FORWARD", "EQ": "EQ_OPTION", "CR": "CDS"}
COUNTERPARTIES = [
    ("Northwind Bank plc", "GB", "BANK"),
    ("Helix Asset Management", "US", "FUND"),
    ("Rhein Versicherung AG", "DE", "INSURER"),
    ("Banque Lumiere SA", "FR", "BANK"),
    ("Sakura Pension Fund", "JP", "FUND"),
    ("Atlas Industrial Corp", "US", "CORPORATE"),
    ("Thames Capital Partners", "GB", "FUND"),
    ("Nordlicht Energie GmbH", "DE", "CORPORATE"),
]


def business_days(start: date, end: date) -> list[date]:
    days = (start + timedelta(n) for n in range((end - start).days + 1))
    return [day for day in days if day.weekday() < 5]


def build(path: str | Path, seed: int = 7) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    rng = random.Random(seed)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    days = business_days(START, END)

    with Session(engine) as session:
        for number, (name, country, sector) in enumerate(COUNTERPARTIES, start=1):
            session.add(
                Counterparty(
                    counterparty_id=number,
                    lei=f"5493{number:04d}{rng.randrange(10**11, 10**12)}"[:20],
                    legal_name=name,
                    country=country,
                    sector=sector,
                    relationship_manager_email=f"rm{number}@firm.example",
                )
            )
        for day in days:
            for currency, base in BASE_RATES.items():
                drift = 1 if currency == "USD" else 1 + rng.uniform(-0.01, 0.01)
                session.add(
                    FxRate(currency=currency, rate_date=day, usd_per_unit=round(base * drift, 8))
                )

        leg_id = 0
        for trade_id in range(1, 161):
            asset_class = rng.choice(list(PRODUCTS))
            trade_date = rng.choice(days)
            notional = rng.choice([1, 2, 5, 10, 25, 50]) * 1_000_000
            status = rng.choices(["NEW", "AMENDED", "CANCELLED"], weights=[85, 10, 5])[0]
            session.add(
                Trade(
                    trade_id=trade_id,
                    counterparty_id=rng.randint(1, len(COUNTERPARTIES)),
                    trade_date=trade_date,
                    asset_class=asset_class,
                    product=PRODUCTS[asset_class],
                    direction=rng.choice(["BUY", "SELL"]),
                    notional=notional,
                    currency=rng.choice(list(BASE_RATES)),
                    status=status,
                    reported_at=datetime.combine(trade_date, time(18, rng.randrange(60))),
                )
            )
            if asset_class == "IR":
                fixed_rate = round(rng.uniform(0.02, 0.045), 6)
                for leg_number, (side, rate_type, rate) in enumerate(
                    [("PAY", "FIXED", fixed_rate), ("RECEIVE", "FLOAT", None)], start=1
                ):
                    leg_id += 1
                    session.add(
                        TradeLeg(
                            leg_id=leg_id,
                            trade_id=trade_id,
                            leg_number=leg_number,
                            pay_receive=side,
                            rate_type=rate_type,
                            fixed_rate=rate,
                            notional=notional,
                        )
                    )
        session.commit()
    engine.dispose()
    return path


if __name__ == "__main__":
    target = build(sys.argv[1] if len(sys.argv) > 1 else "data/markets.db")
    print(f"Wrote {target}")
