"""Constants for the card benefit integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "card_benefit"
NAME: Final = "Card Benefit"
VERSION: Final = "0.7.6"

PLATFORMS: Final = ["sensor", "text", "number"]

# Config entry data / options.
CONF_SOURCE_ENTITY: Final = "source_entity"
CONF_PACKAGE_ALLOWLIST: Final = "package_allowlist"
CONF_DETAILED_SENSORS: Final = "detailed_sensors"
CONF_KEEP_DAYS: Final = "keep_days"
CONF_MAX_TRANSACTIONS: Final = "max_transactions"
CONF_SAMPLE: Final = "sample"

DEFAULT_KEEP_DAYS: Final = 90
DEFAULT_MAX_TRANSACTIONS: Final = 400

# Config subentry (one card per subentry).
SUBENTRY_TYPE_CARD: Final = "card"
CONF_NAME: Final = "name"
CONF_SLUG: Final = "slug"
CONF_BRAND: Final = "brand"
CONF_PRODUCT: Final = "product"
CONF_CARD_REF: Final = "card_ref"
CONF_CARD_KIND: Final = "card_kind"
CONF_HOLDER: Final = "holder"
CONF_GROUP: Final = "group"
CONF_TEMPLATE_ID: Final = "template_id"
CONF_TEMPLATE: Final = "template"
CONF_BILLING_DAY: Final = "billing_day"
CONF_RESET_BASIS: Final = "reset_basis"
CONF_TRANSIT_TYPE: Final = "transit_type"
CONF_REGISTERED_MONTH: Final = "registered_month"
CONF_PLAN_DAY: Final = "plan_day"
CONF_DETECT_KEYWORDS: Final = "detect_keywords"
CONF_EXCLUDE_KEYWORDS: Final = "exclude_keywords"
CONF_TIERS: Final = "tiers"
CONF_SERVICES: Final = "services"
CONF_EXCLUSIONS: Final = "exclusions"
CONF_CATEGORY_OVERRIDES: Final = "category_overrides"
CONF_ADVANCED: Final = "advanced"

# A transaction tag (also a panel flag): the purchase counts toward spend but
# earns nothing, so it uses no daily/monthly count and no Plan Day chance.
TAG_NO_BENEFIT: Final = "no_benefit"

# Shinhan's overseas conversion: 전신환매도율 spread ~1.0% + brand fee (Master
# 1.0% / Visa 1.1%) + overseas service fee 0.18%. Each card can override it
# (0 turns the correction off).
CONF_FX_MARKUP_PCT: Final = "fx_markup_pct"
DEFAULT_FX_MARKUP_PCT: Final = 2.18

RESET_BASIS_CALENDAR: Final = "calendar"
RESET_BASIS_STATEMENT: Final = "statement"
RESET_BASES: Final = [RESET_BASIS_CALENDAR, RESET_BASIS_STATEMENT]

TRANSIT_PHYSICAL: Final = "physical"
TRANSIT_MOBILE: Final = "mobile"
TRANSIT_NONE: Final = "none"
TRANSIT_TYPES: Final = [TRANSIT_MOBILE, TRANSIT_PHYSICAL, TRANSIT_NONE]

CARD_KIND_CREDIT: Final = "신용"
CARD_KIND_CHECK: Final = "체크"
CARD_KINDS: Final = [CARD_KIND_CREDIT, CARD_KIND_CHECK]

HOLDER_OWNER: Final = "본인"
HOLDER_FAMILY: Final = "가족"
HOLDERS: Final = [HOLDER_OWNER, HOLDER_FAMILY]

# Services shipped by the Shinhan Discount Plan+ preset.
SERVICE_TIME_PLAN: Final = "time_plan"
SERVICE_DAILY_PLAN: Final = "daily_plan"
SERVICE_MONTHLY_PLAN: Final = "monthly_plan"
SERVICE_MOVIE: Final = "movie"

# Events fired on the Home Assistant bus.
EVENT_TRANSACTION: Final = "card_benefit_transaction"
EVENT_LIMIT_REACHED: Final = "card_benefit_limit_reached"

# Recent notifications that matched no card or failed to parse are kept so the
# panel can show them and the user can register them with one tap.
UNPARSED_LOG_LIMIT: Final = 30

# Home Assistant storage.
STORAGE_VERSION: Final = 1
STORAGE_KEY: Final = f"{DOMAIN}.{{entry_id}}"
