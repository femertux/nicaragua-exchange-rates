from datetime import datetime, timezone
from decimal import Decimal, DecimalException
from src.utils.time_utils import (
    nicaragua_today,
)
import json

import requests
from bs4 import BeautifulSoup

from src.models.exchange_rate import ExchangeRate


BANPRO_URL = (
    "https://www.banprogrupopromerica.com.ni/"
    "umbraco/surface/tipocambio/Run"
)

BANPRO_PARAMS = {
    "json": '{"operacion":2}'
}


def parse_banpro_rate(columns: list[str]) -> tuple[Decimal, Decimal]:
    if len(columns) < 2:
        raise ValueError("Incomplete Banpro exchange rate")

    buying = Decimal(columns[0])
    selling = Decimal(columns[1])

    validate_banpro_rate(buying, selling)

    return buying, selling


def validate_banpro_rate(buying: Decimal, selling: Decimal) -> None:
    if (
        not buying.is_finite()
        or not selling.is_finite()
        or buying <= 0
        or selling <= 0
        or selling < buying
    ):
        raise ValueError("Invalid Banpro exchange rate")


def fetch_banpro_rates() -> list[ExchangeRate]:
    response = requests.get(
        BANPRO_URL,
        params=BANPRO_PARAMS,
        timeout=30,
    )

    response.raise_for_status()

    outer_json = response.json()

    value = outer_json.get("value")

    if not value:
        raise ValueError(
            "Banpro response does not contain value"
        )

    inner_json = json.loads(value)

    # En algunas respuestas viene serializado
    # una segunda vez como string.
    if isinstance(inner_json, str):
        inner_json = json.loads(inner_json)

    html = inner_json.get(
        "obtieneTipoCambioCajaResult"
    )

    if not html:
        raise ValueError(
            "Banpro response does not contain exchange rate HTML"
        )

    soup = BeautifulSoup(
        html,
        "html.parser",
    )

    rows = soup.find_all("tr")

    rates = {}

    for row in rows:
        columns = [
            column.get_text(
                strip=True
            )
            for column in row.find_all("td")
        ]

        if not columns:
            continue

        currency = columns[0].rstrip(":")

        if currency not in ("Dólar", "Euro"):
            continue

        rates[currency] = columns[1:]

    if "Dólar" not in rates:
        raise ValueError(
            "USD exchange rate not found in Banpro response"
        )

    usd_buying, usd_selling = parse_banpro_rate(rates["Dólar"])

    fetched_at = datetime.now(timezone.utc)
    rate_date = nicaragua_today()

    result = [
        ExchangeRate(
            bank="BANPRO",
            currency="USD",
            base_currency="NIO",
            buying=usd_buying,
            selling=usd_selling,
            rate_date=rate_date,
            fetched_at=fetched_at,
        )
    ]

    try:
        eur_buying, eur_selling = parse_banpro_rate(rates.get("Euro", []))

        # Banpro publica EUR/USD: convertir cada operación con su tasa USD/NIO.
        buying = eur_buying * usd_buying
        selling = eur_selling * usd_selling
        validate_banpro_rate(buying, selling)

        result.append(
            ExchangeRate(
                bank="BANPRO",
                currency="EUR",
                base_currency="NIO",
                buying=buying,
                selling=selling,
                rate_date=rate_date,
                fetched_at=fetched_at,
            )
        )
    except (ValueError, DecimalException):
        print("WARNING: BANPRO EUR omitted: missing, incomplete or invalid rates")

    return result
