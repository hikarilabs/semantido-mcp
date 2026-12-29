"""Business concepts the tables and columns realise. Grain and DISTINCT_FROM edges let
semantido's linter reject joins that equate things that only look alike."""

from semantido import ConceptRegistry

REGISTRY = ConceptRegistry(namespace="https://example.org/markets/")

REGISTRY.concept(
    "counterparty",
    "A legal entity the firm trades with, identified externally by its LEI.",
    label="Counterparty",
    synonyms=["client", "customer", "cpty"],
    grain="legal entity",
)
TRADE = REGISTRY.concept(
    "trade",
    "One executed transaction with a counterparty, as booked and reported.",
    label="Trade",
    synonyms=["deal", "transaction"],
    grain="trade",
)
REGISTRY.concept(
    "trade_leg",
    "One side of a multi-leg trade, such as the fixed or floating leg of an interest rate swap.",
    label="Trade leg",
    synonyms=["leg", "swap leg"],
    grain="trade leg",
    distinct_from=TRADE,
)
REGISTRY.concept(
    "notional",
    "The face amount a trade or leg is based on, stated in its own currency.",
    label="Notional",
    synonyms=["trade size", "face amount"],
)
REGISTRY.concept(
    "fx_rate",
    "The USD value of one unit of a currency on a business date.",
    label="FX rate",
    synonyms=["exchange rate"],
    grain="currency per business date",
)
