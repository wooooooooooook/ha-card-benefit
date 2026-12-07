"""Config flow for the Card Benefit integration."""

from __future__ import annotations

import json
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util

from . import parser, presets
from .const import (
    CARD_KINDS,
    CONF_ADVANCED,
    CONF_BILLING_DAY,
    CONF_BRAND,
    CONF_CARD_KIND,
    CONF_CARD_REF,
    CONF_DETAILED_SENSORS,
    CONF_DETECT_KEYWORDS,
    CONF_EXCLUDE_KEYWORDS,
    CONF_GROUP,
    CONF_HOLDER,
    CONF_KEEP_DAYS,
    CONF_MAX_TRANSACTIONS,
    CONF_NAME,
    CONF_PACKAGE_ALLOWLIST,
    CONF_PLAN_DAY,
    CONF_PRODUCT,
    CONF_REGISTERED_MONTH,
    CONF_RESET_BASIS,
    CONF_SAMPLE,
    CONF_SLUG,
    CONF_SOURCE_ENTITY,
    CONF_TEMPLATE,
    CONF_TEMPLATE_ID,
    CONF_TRANSIT_TYPE,
    DEFAULT_KEEP_DAYS,
    DEFAULT_MAX_TRANSACTIONS,
    DOMAIN,
    HOLDERS,
    RESET_BASES,
    TRANSIT_TYPES,
)

SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
DEFAULT_EXCLUDE = ["http", "https", "국제발신", "국외발신"]


def _entry_schema(data: dict[str, Any] | None = None) -> vol.Schema:
    """Return the config entry schema."""
    data = data or {}
    return vol.Schema(
        {
            vol.Required(
                CONF_SOURCE_ENTITY, default=data.get(CONF_SOURCE_ENTITY)
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_PACKAGE_ALLOWLIST,
                default=data.get(CONF_PACKAGE_ALLOWLIST, ""),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_DETAILED_SENSORS,
                default=data.get(CONF_DETAILED_SENSORS, False),
            ): selector.BooleanSelector(),
        }
    )


def _keywords_to_text(value: Any) -> str:
    """Render a keyword list as comma separated text."""
    if not value:
        return ""
    if isinstance(value, str):
        return value
    return ", ".join(str(item) for item in value)


def _text_to_keywords(value: Any) -> list[str]:
    """Parse comma separated keywords."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in str(value).replace(";", ",").split(",") if item.strip()]


def _card_schema(data: dict[str, Any] | None = None) -> vol.Schema:
    """Return the card subentry schema."""
    data = data or {}
    template_options = [
        selector.SelectOptionDict(
            value=key, label=presets.template_name(key)
        )
        for key in presets.TEMPLATES
    ]

    return vol.Schema(
        {
            vol.Required(
                CONF_NAME, default=data.get(CONF_NAME, "신한카드 Discount Plan+")
            ): selector.TextSelector(),
            vol.Required(
                CONF_SLUG,
                default=data.get(CONF_SLUG, "shinhan_0000"),
                description="entity_id 접두사로 쓰이는 ASCII 슬러그 (예: shinhan_0330)",
            ): selector.TextSelector(),
            vol.Required(
                CONF_BRAND, default=data.get(CONF_BRAND, "신한카드")
            ): selector.TextSelector(),
            vol.Required(
                CONF_PRODUCT, default=data.get(CONF_PRODUCT, "Discount Plan+")
            ): selector.TextSelector(),
            vol.Required(
                CONF_CARD_REF, default=data.get(CONF_CARD_REF, "0330")
            ): selector.TextSelector(),
            vol.Required(
                CONF_CARD_KIND, default=data.get(CONF_CARD_KIND, "신용")
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=CARD_KINDS,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_HOLDER, default=data.get(CONF_HOLDER, "본인")
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=HOLDERS,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_GROUP,
                default=data.get(CONF_GROUP, ""),
                description="가족카드처럼 한도·실적을 함께 쓰려면 같은 그룹 이름을 입력",
            ): selector.TextSelector(),
            vol.Required(
                CONF_TEMPLATE_ID,
                default=data.get(
                    CONF_TEMPLATE_ID, presets.TEMPLATE_SHINHAN
                ),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=template_options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_TEMPLATE,
                default=data.get(CONF_TEMPLATE, ""),
                description="고급: 명명그룹 정규식. 비우면 선택한 프리셋을 사용",
            ): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            ),
                            vol.Optional(
                    CONF_DETECT_KEYWORDS,
                    default=_keywords_to_text(
                        data.get(CONF_DETECT_KEYWORDS, ["신한"])
                    ),
                    description="탐지 문구: 모두 포함해야 카드 사용내역으로 인식 (쉼표 구분)",
                ): selector.TextSelector(),
                            vol.Optional(
                    CONF_EXCLUDE_KEYWORDS,
                    default=_keywords_to_text(
                        data.get(CONF_EXCLUDE_KEYWORDS, DEFAULT_EXCLUDE)
                    ),
                    description="제외 문구: 포함되면 무시 (스미싱 URL 차단)",
                ): selector.TextSelector(),
            vol.Required(
                CONF_BILLING_DAY, default=data.get(CONF_BILLING_DAY, 25)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1,
                    max=31,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_RESET_BASIS,
                default=data.get(CONF_RESET_BASIS, "calendar"),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=RESET_BASES,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key="reset_basis",
                )
            ),
            vol.Required(
                CONF_TRANSIT_TYPE,
                default=data.get(CONF_TRANSIT_TYPE, "mobile"),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=TRANSIT_TYPES,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key="transit_type",
                )
            ),
            vol.Optional(
                CONF_REGISTERED_MONTH,
                default=data.get(CONF_REGISTERED_MONTH, ""),
                description="최초 발급월 (YYYY-MM). 입력하면 첫 달 한도 유예를 적용",
            ): selector.TextSelector(),
            vol.Required(
                CONF_PLAN_DAY, default=data.get(CONF_PLAN_DAY, True)
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_SAMPLE,
                default=data.get(CONF_SAMPLE, ""),
                description="템플릿 검증용 샘플 SMS (저장하지 않음)",
            ): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            ),
        }
    )


def _advanced_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Return the editable advanced data of a subentry."""
    return {
        "tiers": data.get("tiers", presets.TIERS),
        "services": presets.migrate_services(
            data.get("services", presets.SERVICES)
        ),
        "exclusions": data.get("exclusions", presets.EXCLUSIONS),
        "category_overrides": data.get("category_overrides", {}),
    }


def _advanced_text(data: dict[str, Any]) -> str:
    """Render the advanced data as pretty JSON."""
    return json.dumps(_advanced_payload(data), ensure_ascii=False, indent=2)


def _card_data(
    user_input: dict[str, Any], advanced: dict[str, Any]
) -> dict[str, Any]:
    """Combine the base card fields with the advanced data."""
    return {
        CONF_NAME: str(user_input[CONF_NAME]).strip(),
        CONF_SLUG: str(user_input[CONF_SLUG]).strip().lower(),
        CONF_BRAND: str(user_input[CONF_BRAND]).strip(),
        CONF_PRODUCT: str(user_input[CONF_PRODUCT]).strip(),
        CONF_CARD_REF: str(user_input[CONF_CARD_REF]).strip(),
        CONF_CARD_KIND: user_input.get(CONF_CARD_KIND, "신용"),
        CONF_HOLDER: user_input.get(CONF_HOLDER, "본인"),
        CONF_GROUP: str(user_input.get(CONF_GROUP) or "").strip(),
        CONF_TEMPLATE_ID: user_input[CONF_TEMPLATE_ID],
        CONF_TEMPLATE: str(user_input.get(CONF_TEMPLATE) or "").strip(),
        CONF_DETECT_KEYWORDS: _text_to_keywords(
            user_input.get(CONF_DETECT_KEYWORDS)
        )
        or presets.detect_keywords(str(user_input.get(CONF_BRAND))),
        CONF_EXCLUDE_KEYWORDS: _text_to_keywords(
            user_input.get(CONF_EXCLUDE_KEYWORDS)
        ),
        CONF_BILLING_DAY: int(user_input.get(CONF_BILLING_DAY, 1)),
        CONF_RESET_BASIS: user_input.get(CONF_RESET_BASIS, "calendar"),
        CONF_TRANSIT_TYPE: user_input.get(CONF_TRANSIT_TYPE, "mobile"),
        CONF_REGISTERED_MONTH: str(
            user_input.get(CONF_REGISTERED_MONTH) or ""
        ).strip()[:7],
        CONF_PLAN_DAY: bool(user_input.get(CONF_PLAN_DAY, True)),
        **advanced,
    }


class CardBenefitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the integration config flow."""

    VERSION = 1

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentry types supported by this integration."""
        return {"card": CardSubentryFlowHandler}

    @classmethod
    @callback
    def async_get_options_flow(cls, config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return CardBenefitOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure the notification source."""
        errors: dict[str, str] = {}

        if user_input is not None:
            source = user_input.get(CONF_SOURCE_ENTITY)
            if not source or self.hass.states.get(source) is None:
                errors[CONF_SOURCE_ENTITY] = "entity_not_found"
            else:
                await self.async_set_unique_id(source)
                self._abort_if_unique_id_configured()

            if not errors:
                return self.async_create_entry(
                    title="Card Benefit",
                    data={
                        CONF_SOURCE_ENTITY: source,
                        CONF_PACKAGE_ALLOWLIST: _text_to_keywords(
                            user_input.get(CONF_PACKAGE_ALLOWLIST)
                        ),
                        CONF_DETAILED_SENSORS: bool(
                            user_input.get(CONF_DETAILED_SENSORS, False)
                        ),
                    },
                )

        return self.async_show_form(
            step_id="user", data_schema=_entry_schema(user_input), errors=errors
        )


class CardSubentryFlowHandler(ConfigSubentryFlow):
    """Add and edit one card."""

    def __init__(self) -> None:
        self._base: dict[str, Any] = {}

    def _slug_exists(self, slug: str, skip: str | None = None) -> bool:
        """Return True when another card already uses the slug."""
        for subentry in self._get_entry().subentries.values():
            if subentry.subentry_id == skip:
                continue
            if subentry.data.get(CONF_SLUG) == slug:
                return True
        return False

    def _validate(
        self,
        user_input: dict[str, Any],
        *,
        skip_slug: bool = False,
        current_slug: str | None = None,
        check_sample: bool = True,
    ) -> dict[str, str]:
        """Validate the card fields and return the flow errors."""
        errors: dict[str, str] = {}

        if not skip_slug:
            slug = str(user_input.get(CONF_SLUG) or "").strip().lower()
            if not SLUG_PATTERN.match(slug):
                errors[CONF_SLUG] = "invalid_slug"
            elif self._slug_exists(slug, current_slug):
                errors[CONF_SLUG] = "duplicate_slug"

        if not str(user_input.get(CONF_DETECT_KEYWORDS) or "").strip():
            errors[CONF_DETECT_KEYWORDS] = "missing_keywords"

        template = str(user_input.get(CONF_TEMPLATE) or "").strip()
        if template:
            validation = parser.validate_template(template)
            if not validation["valid"]:
                errors[CONF_TEMPLATE] = "invalid_template"

        if check_sample:
            sample = str(user_input.get(CONF_SAMPLE) or "").strip()
            if sample and not errors:
                parsed = parser.parse_message(
                    sample,
                    template=template or None,
                    template_id=user_input.get(CONF_TEMPLATE_ID),
                    posted_at=dt_util.utcnow(),
                    tz=dt_util.DEFAULT_TIME_ZONE,
                )
                if not parsed.matched or parsed.error:
                    errors[CONF_SAMPLE] = "invalid_sample"

        return errors

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a new card."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = self._validate(user_input)
            if not errors:
                self._base = dict(user_input)
                return await self.async_step_advanced()

        return self.async_show_form(
            step_id="user", data_schema=_card_schema(user_input), errors=errors
        )

    async def async_step_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit the limits, areas and exclusions as JSON."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                advanced = json.loads(str(user_input[CONF_ADVANCED]))
            except (json.JSONDecodeError, KeyError, TypeError):
                errors[CONF_ADVANCED] = "invalid_json"
            else:
                if not isinstance(advanced, dict):
                    errors[CONF_ADVANCED] = "invalid_json"
                else:
                    data = _card_data(
                        self._base, presets.merge_advanced(advanced)
                    )
                    return self.async_create_entry(
                        title=data[CONF_NAME], data=data
                    )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ADVANCED,
                    default=json.dumps(
                        presets.advanced_defaults(),
                        ensure_ascii=False,
                        indent=2,
                    ),
                ): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                )
            }
        )
        return self.async_show_form(
            step_id="advanced", data_schema=schema, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change an existing card."""
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = self._validate(
                user_input,
                skip_slug=True,
                current_slug=subentry.subentry_id,
                check_sample=False,
            )
            if not errors:
                raw = user_input.get(CONF_ADVANCED, "{}")
                try:
                    advanced = json.loads(str(raw))
                except json.JSONDecodeError:
                    errors[CONF_ADVANCED] = "invalid_json"
                else:
                    if not isinstance(advanced, dict):
                        errors[CONF_ADVANCED] = "invalid_json"
                    else:
                        merged = presets.merge_advanced(advanced)
                        base = dict(self._base) if self._base else dict(subentry.data)
                        base.update(
                            {
                                key: value
                                for key, value in user_input.items()
                                if key != CONF_ADVANCED
                            }
                        )
                        base[CONF_SLUG] = subentry.data.get(CONF_SLUG)
                        data = _card_data(base, merged)
                        return self.async_update_and_abort(
                            entry,
                            subentry,
                            title=data[CONF_NAME],
                            data_updates=data,
                        )

        defaults = dict(subentry.data)
        defaults[CONF_ADVANCED] = _advanced_text(subentry.data)
        defaults[CONF_DETECT_KEYWORDS] = _keywords_to_text(
            subentry.data.get(CONF_DETECT_KEYWORDS)
        )
        defaults[CONF_EXCLUDE_KEYWORDS] = _keywords_to_text(
            subentry.data.get(CONF_EXCLUDE_KEYWORDS)
        )
        defaults.pop(CONF_SAMPLE, None)

        schema = _card_schema(defaults).extend(
            {
                vol.Required(
                    CONF_ADVANCED, default=defaults[CONF_ADVANCED]
                ): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                )
            }
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors
        )


class CardBenefitOptionsFlow(OptionsFlow):
    """Change the integration wide options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure retention and sensors."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_KEEP_DAYS: int(
                        user_input.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS)
                    ),
                    CONF_MAX_TRANSACTIONS: int(
                        user_input.get(
                            CONF_MAX_TRANSACTIONS, DEFAULT_MAX_TRANSACTIONS
                        )
                    ),
                    CONF_DETAILED_SENSORS: bool(
                        user_input.get(CONF_DETAILED_SENSORS, False)
                    ),
                    CONF_PACKAGE_ALLOWLIST: _text_to_keywords(
                        user_input.get(CONF_PACKAGE_ALLOWLIST)
                    ),
                }
            )

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_KEEP_DAYS,
                    default=options.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=7,
                        max=400,
                        step=1,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_MAX_TRANSACTIONS,
                    default=options.get(
                        CONF_MAX_TRANSACTIONS, DEFAULT_MAX_TRANSACTIONS
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=50,
                        max=5000,
                        step=50,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_DETAILED_SENSORS,
                    default=options.get(CONF_DETAILED_SENSORS, False),
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_PACKAGE_ALLOWLIST,
                    default=", ".join(
                        options.get(
                            CONF_PACKAGE_ALLOWLIST,
                            self.config_entry.data.get(
                                CONF_PACKAGE_ALLOWLIST, []
                            ),
                        )
                    ),
                ): selector.TextSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)


__all__ = [
    "CardBenefitConfigFlow",
    "CardBenefitOptionsFlow",
    "CardSubentryFlowHandler",
]
