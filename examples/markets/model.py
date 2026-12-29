"""The semantic layer's source of truth: SQLAlchemy models annotated with semantido.

Everything the schema can't say lives here, next to the column it describes: what a column
means, the rules for using it, its sensitivity, default filters, the business time axis, and
how tables join (including joins with no foreign key, like trades to FX rates).
"""

from semantido import SemanticBase, semantic_table
from semantido.generators.semantic_layer import PrivacyLevel, TimeGrain
from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(SemanticBase, DeclarativeBase):
    """Own declarative base, so this layer's registry holds only these models."""


# Amounts are Numeric for the semantic layer (it reports DECIMAL) but returned as floats:
# SQLite has no fixed-point type and stores them as REAL.
Amount = Numeric(18, 2, asdecimal=False)


@semantic_table(
    description="Legal entities the firm trades with; one row per counterparty.",
    synonyms=["clients", "customers", "cpty"],
    business_context="Counterparties are identified externally by their LEI.",
    concept="counterparty",
)
class Counterparty(Base):
    __tablename__ = "counterparties"

    counterparty_id = Column(Integer, primary_key=True)
    lei = Column(String(20), unique=True, nullable=False)
    legal_name = Column(String(200), nullable=False)
    country = Column(String(2), nullable=False)
    sector = Column(String(16), nullable=False)
    relationship_manager_email = Column(String(255))

    counterparty_id_concept = "counterparty"
    lei_description = "Legal Entity Identifier (ISO 17442), 20 characters."
    lei_synonyms = ["legal entity identifier"]
    legal_name_description = "Registered legal name."
    legal_name_synonyms = ["name", "client name", "counterparty name"]
    country_description = "ISO 3166-1 alpha-2 country of incorporation."
    country_sample_values = ["GB", "US", "DE", "FR", "JP"]
    sector_description = "Counterparty sector."
    sector_sample_values = ["BANK", "INSURER", "FUND", "CORPORATE"]
    relationship_manager_email_description = "Internal contact who owns the relationship."
    relationship_manager_email_privacy_level = PrivacyLevel.CONFIDENTIAL

    trades = relationship("Trade", back_populates="counterparty")
    trades_relationship_description = "A counterparty has many trades."


@semantic_table(
    description="Executed trades with counterparties; one row per trade.",
    synonyms=["deals", "transactions"],
    business_context=(
        "Cancelled trades stay in this table for audit and are excluded by default. "
        "notional is unsigned and in the trade's own currency."
    ),
    sql_filters=["status <> 'CANCELLED'"],
    time_dimension="trade_date",
    concept="trade",
)
class Trade(Base):
    __tablename__ = "trades"

    trade_id = Column(Integer, primary_key=True)
    counterparty_id = Column(Integer, ForeignKey("counterparties.counterparty_id"), nullable=False)
    trade_date = Column(Date, nullable=False)
    asset_class = Column(String(2), nullable=False)
    product = Column(String(16), nullable=False)
    direction = Column(String(4), nullable=False)
    notional = Column(Amount, nullable=False)
    currency = Column(String(3), nullable=False)
    status = Column(String(10), nullable=False)
    reported_at = Column(DateTime, nullable=False)

    trade_id_concept = "trade"
    counterparty_id_concept = "counterparty"
    trade_date_description = "Business date the trade was executed."
    trade_date_time_grain = TimeGrain.DAY
    asset_class_description = (
        "Asset class: IR interest rates, FX foreign exchange, EQ equity, CR credit."
    )
    asset_class_sample_values = ["IR", "FX", "EQ", "CR"]
    product_sample_values = ["IRS", "FX_FORWARD", "EQ_OPTION", "CDS"]
    direction_description = "Side from the firm's point of view."
    direction_sample_values = ["BUY", "SELL"]
    notional_description = "Unsigned face amount, in `currency`."
    notional_synonyms = ["trade size", "amount", "exposure"]
    notional_concept = "notional"
    notional_application_rules = [
        "Never add notionals across currencies: convert to USD first with fx_rates "
        "(join on currency and trade_date = rate_date, multiply by usd_per_unit).",
        "For net exposure apply the side: "
        "SUM(CASE WHEN direction = 'SELL' THEN -notional ELSE notional END).",
    ]
    currency_description = "ISO 4217 currency of notional."
    currency_sample_values = ["USD", "EUR", "GBP", "JPY"]
    status_description = "Lifecycle status. Cancelled trades are filtered out by default."
    status_sample_values = ["NEW", "AMENDED", "CANCELLED"]
    reported_at_description = "When the trade was reported to the trade repository."
    reported_at_application_rules = [
        "Audit timestamp, not a business date: bucket trades by trade_date instead.",
    ]

    counterparty = relationship("Counterparty", back_populates="trades")
    legs = relationship("TradeLeg", back_populates="trade")
    legs_relationship_description = (
        "Swaps have one leg per side. Joining trades to trade_legs repeats each trade once per "
        "leg, so trade-level amounts must not be summed after this join."
    )
    # foreign() on the trade side makes this many-to-one: many trades share one rate row.
    fx_rate = relationship(
        "FxRate",
        primaryjoin="and_(foreign(Trade.currency) == FxRate.currency, "
        "foreign(Trade.trade_date) == FxRate.rate_date)",
        viewonly=True,
    )
    fx_rate_relationship_description = (
        "The USD rate for the trade's currency on its trade date; there is no foreign key."
    )


@semantic_table(
    description="Legs of interest rate swaps; one row per leg, two legs per swap.",
    synonyms=["legs", "swap legs"],
    business_context="Only IRS trades have legs. Each leg restates the trade notional.",
    concept="trade_leg",
)
class TradeLeg(Base):
    __tablename__ = "trade_legs"

    leg_id = Column(Integer, primary_key=True)
    trade_id = Column(Integer, ForeignKey("trades.trade_id"), nullable=False)
    leg_number = Column(Integer, nullable=False)
    pay_receive = Column(String(7), nullable=False)
    rate_type = Column(String(5), nullable=False)
    fixed_rate = Column(Numeric(9, 6, asdecimal=False))
    notional = Column(Amount, nullable=False)

    leg_id_concept = "trade_leg"
    trade_id_concept = "trade"
    pay_receive_sample_values = ["PAY", "RECEIVE"]
    rate_type_sample_values = ["FIXED", "FLOAT"]
    fixed_rate_description = "Annual fixed rate as a decimal (0.0325 is 3.25%); NULL if floating."
    notional_description = "Leg notional, in the parent trade's currency."
    notional_concept = "notional"
    notional_application_rules = [
        "Restates the trade notional per side: never add leg and trade notionals together.",
    ]

    trade = relationship("Trade", back_populates="legs")


@semantic_table(
    description="Daily FX rates to USD; one row per currency per business date.",
    synonyms=["fx", "exchange rates", "fx rates"],
    business_context="amount_in_usd = amount * usd_per_unit, using the rate for the same date.",
    time_dimension="rate_date",
    concept="fx_rate",
)
class FxRate(Base):
    __tablename__ = "fx_rates"

    currency = Column(String(3), primary_key=True)
    rate_date = Column(Date, primary_key=True)
    usd_per_unit = Column(Numeric(18, 8, asdecimal=False), nullable=False)

    currency_sample_values = ["USD", "EUR", "GBP", "JPY"]
    rate_date_time_grain = TimeGrain.DAY
    usd_per_unit_description = "USD value of one unit of `currency` on rate_date; 1.0 for USD."
