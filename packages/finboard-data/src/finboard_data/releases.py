"""不可变研究数据发布与只读 Provider(issue #77)。

本模块把可变 ``data_cache`` 中的 Parquet 文件冻结为一个版本化发布目录:

```
data_releases/<release_id>/
  manifest.json
  bars/<symbol>_<period>_<adjust>.parquet
```

发布只在全部必需资产通过质量门后原子改名为最终目录。已存在的 ``release_id``
永不覆盖;相同规格可幂等读取,不同规格会 fail closed。模块不访问 Broker、订单、
持仓或实盘配置。
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import re
import shutil
import tempfile
from bisect import bisect_right
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
from functools import cache
from itertools import groupby
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast, runtime_checkable
from zoneinfo import ZoneInfo

from finboard_data.cache import CacheMetadata, CloseColumns, ParquetCache
from finboard_data.futures_inputs import (
    FUTURES_EXECUTION_DAILY_FIELDS,
    FUTURES_INTRADAY_FIELDS,
    FuturesExecutionDaily,
    FuturesMarketEvent,
    normalize_futures_symbol,
    validate_futures_daily_sequence,
    validate_futures_market_sequence,
)
from finboard_data.index_returns import CSI_TOTAL_RETURN_CODES, DAILY_CLOSE_TOTAL_RETURN
from finboard_data.quality import BarQualityChecker
from finboard_data.research import (
    BalanceSheet,
    CashflowStatement,
    DailySecurityMetrics,
    DividendRecord,
    FinancialIndicator,
    IncomeStatement,
    IndustryMembership,
)
from finboard_data.trading_calendar import trading_days as _trading_days
from finboard_shared.instruments import ASSET_METADATA_VERSION, DatasetManifest
from finboard_shared.models import Bar, Symbol
from finboard_shared.types import (
    AssetClass,
    BarPeriod,
    DatasetQualityStatus,
    EtfCategory,
    InstrumentType,
    ListingStatus,
    Market,
)

if TYPE_CHECKING:
    import numpy as np
    import pyarrow as pa

RELEASE_SCHEMA_VERSION = "v1"
RELEASE_MANIFEST_FILENAME = "manifest.json"
RELEASE_FIELDS = (
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
)

# issue #187:研究数据发布的数据集类型。除价格 bars 外,daily_metrics
# (每日估值/流动性截面)与 financial_indicators(财务公告修订)也支持冻结发布,
# 供因子快照从联合 release 取数(解锁 pb/市值/换手/ROE 等 signal_eligible 因子)。
# issue #265:convertible_metrics 是可转债派生指标(转股价值/转股溢价率),
# 由发布执行时从「转债 bars 缓存 x 冻结转股价元数据 x 正股 bars 缓存」计算
# 并冻结 —— 数据与 daily_metrics 一样按 available_at 时点化,但输入是缓存
# bars 而非 research_* 表。
class ReleaseDatasetKind(StrEnum):
    """一个冻结发布的数据集类型。"""

    BARS = "bars"
    DAILY_METRICS = "daily_metrics"
    FINANCIAL_INDICATORS = "financial_indicators"
    CONVERTIBLE_METRICS = "convertible_metrics"
    # issue #397:财务面扩展 —— income/balance/cashflow 三表与 dividend
    # 分红明细独立 kind 独立白名单(从 research_* 表冻结,机制同 #187)。
    INCOME_STATEMENTS = "income_statements"
    BALANCE_SHEETS = "balance_sheets"
    CASHFLOW_STATEMENTS = "cashflow_statements"
    DIVIDENDS = "dividends"
    INDUSTRY_MEMBERSHIPS = "industry_memberships"
    EQUITY_EXECUTION_DAILY = "equity_execution_daily"
    CORPORATE_ACTIONS = "corporate_actions"
    FUTURES_EXECUTION_DAILY = "futures_execution_daily"
    FUTURES_INTRADAY = "futures_intraday"


RELEASE_KINDS = frozenset(kind.value for kind in ReleaseDatasetKind)

INDUSTRY_MEMBERSHIP_FIELDS = (
    "security_name", "taxonomy",
    "level1_code", "level1_name", "level2_code", "level2_name", "level3_code", "level3_name",
    "effective_from", "effective_to", "is_current",
)

EQUITY_EXECUTION_DAILY_FIELDS = (
    "trade_date",
    "up_limit",
    "down_limit",
    "limit_status",
    "suspension_events",
    "adj_factor",
)
CORPORATE_ACTION_FIELDS = (
    "action_type",
    "announcement_date",
    "record_date",
    "ex_date",
    "pay_date",
    "listing_date",
    "cash_per_share_pre_tax",
    "bonus_per_share",
    "capitalization_per_share",
    "subscription_start",
    "subscription_end",
    "subscription_price",
    "rights_per_share",
    "evidence_status",
    "evidence_url",
)
EXECUTION_INPUT_KINDS = frozenset({
    ReleaseDatasetKind.EQUITY_EXECUTION_DAILY,
    ReleaseDatasetKind.CORPORATE_ACTIONS,
    ReleaseDatasetKind.FUTURES_EXECUTION_DAILY,
    ReleaseDatasetKind.FUTURES_INTRADAY,
})

# 各数据集类型的字段白名单(fields 只能是白名单子集)。列名与
# ``research_daily_metrics`` / ``research_financial_indicators`` 表一致,
# 数据来源是 dataset_sync(#171;#392 前称 research_data_sync)摄取的研究数据。
DAILY_METRICS_FIELDS = (
    "trade_date",
    "close",
    "turnover_rate",
    "turnover_rate_free",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dividend_yield",
    "dividend_yield_ttm",
    "total_shares",
    "float_shares",
    "free_shares",
    "total_market_cap",
    "circulating_market_cap",
    "limit_status",
)
FINANCIAL_INDICATORS_FIELDS = (
    "announcement_date",
    "report_period",
    "update_flag",
    "eps",
    "diluted_eps",
    "book_value_per_share",
    "operating_cash_flow_per_share",
    "return_on_equity",
    "weighted_return_on_equity",
    "gross_profit_margin",
    "net_profit_margin",
    "debt_to_assets",
    "revenue_yoy",
    "net_profit_yoy",
    "operating_cash_flow_yoy",
    # ---- issue #401 批次 3:fina_indicator 白名单扩展(12 → 41 字段)----
    # 增长(YoY / 单季 YoY / 单季 QoQ)
    "operating_revenue_yoy",
    "basic_eps_yoy",
    "deducted_netprofit_yoy",
    "operating_profit_yoy",
    "revenue_yoy_q",
    "revenue_qoq",
    "netprofit_yoy_q",
    "netprofit_qoq",
    # 盈利质量(ROA / ROIC / 扣非 / 单季盈利 / 期间费用率)
    "return_on_assets",
    "return_on_assets_np",
    "roe_deducted",
    "roic",
    "roe_q",
    "return_on_assets_q",
    "grossprofit_margin_q",
    "netprofit_margin_q",
    "expense_to_revenue",
    # 营运效率(周转率族)
    "inventory_turnover",
    "receivables_turnover",
    "current_assets_turnover",
    "fixed_assets_turnover",
    "total_assets_turnover",
    # 流动性 / 偿债
    "current_ratio",
    "quick_ratio",
    "debt_to_equity",
    "interest_coverage",
    "equity_multiplier",
    # 现金流质量
    "ocf_to_revenue",
    "ocf_to_debt",
)
# issue #265:可转债派生指标冻结字段白名单。conversion_premium = 转债收盘 /
# 转股价值 - 1;转股价值 = 100 / 转股价 x 正股收盘。underlying_symbol /
# underlying_close 记录派生输入,保证发布内可复算(reproducible)。
CONVERTIBLE_METRICS_FIELDS = (
    "trade_date",
    "close",
    "conversion_price",
    "conversion_value",
    "conversion_premium",
    "underlying_symbol",
    "underlying_close",
)

# issue #397:三表 + dividend 的冻结字段白名单(独立 kind 独立白名单)。
# 值列名与领域记录属性名一致(= tushare 上游列名,provider 层不改名);
# 金额单位人民币元。修订可见性字段(announcement_date/update_flag/
# report_type/comp_type/formal_announcement_date)进白名单,PIT 门控按
# available_at 列(发布元数据,自动写入)。
_ANNOUNCED_STATEMENT_IDENTITY_FIELDS = (
    "announcement_date",
    "report_period",
    "formal_announcement_date",
    "update_flag",
    "report_type",
    "comp_type",
)
INCOME_STATEMENTS_FIELDS = (
    *_ANNOUNCED_STATEMENT_IDENTITY_FIELDS,
    "basic_eps",
    "diluted_eps",
    "total_revenue",
    "revenue",
    "int_income",
    "int_exp",
    "fv_value_chg_gain",
    "invest_income",
    "total_cogs",
    "oper_cost",
    "biz_tax_surchg",
    "sell_exp",
    "admin_exp",
    "fin_exp",
    "rd_exp",
    "assets_impair_loss",
    "operate_profit",
    "non_oper_income",
    "non_oper_exp",
    "total_profit",
    "income_tax",
    "n_income",
    "n_income_attr_p",
    "minority_gain",
    "oth_compr_income",
    "t_compr_income",
    "compr_inc_attr_p",
    "ebit",
    "ebitda",
    "distable_profit",
    "continued_net_profit",
)
BALANCE_SHEETS_FIELDS = (
    *_ANNOUNCED_STATEMENT_IDENTITY_FIELDS,
    "total_share",
    "money_cap",
    "trading_fl",
    "notes_receiv",
    "accounts_receiv",
    "oth_receiv",
    "prepayment",
    "inventories",
    "total_cur_assets",
    "lt_eqt_invest",
    "fix_assets",
    "cip",
    "intan_assets",
    "goodwill",
    "defer_tax_assets",
    "total_nca",
    "total_assets",
    "st_borr",
    "notes_payable",
    "acct_payable",
    "adv_receipts",
    "contract_liab",
    "payroll_payable",
    "taxes_payable",
    "non_cur_liab_due_1y",
    "oth_cur_liab",
    "total_cur_liab",
    "lt_borr",
    "bond_payable",
    "total_ncl",
    "total_liab",
    "cap_rese",
    "surplus_rese",
    "undistr_porfit",
    "treasury_share",
    "minority_int",
    "total_hldr_eqy_exc_min_int",
    "total_hldr_eqy_inc_min_int",
)
CASHFLOW_STATEMENTS_FIELDS = (
    *_ANNOUNCED_STATEMENT_IDENTITY_FIELDS,
    "net_profit",
    "finan_exp",
    "c_fr_sale_sg",
    "recp_tax_rends",
    "c_inf_fr_operate_a",
    "c_paid_goods_s",
    "c_paid_to_for_empl",
    "c_paid_for_taxes",
    "oth_cash_pay_oper_act",
    "st_cash_out_act",
    "n_cashflow_act",
    "c_recp_return_invest",
    "n_recp_disp_fiolta",
    "stot_inflows_inv_act",
    "c_pay_acq_const_fiolta",
    "c_paid_invest",
    "stot_out_inv_act",
    "n_cashflow_inv_act",
    "c_recp_borrow",
    "proc_issue_bonds",
    "stot_cash_in_fnc_act",
    "c_prepay_amt_borr",
    "c_pay_dist_dpcp_int_exp",
    "incl_dvd_profit_paid_sc_ms",
    "stot_cashout_fnc_act",
    "n_cash_flows_fnc_act",
    "eff_fx_flu_cash",
    "n_incr_cash_cash_equ",
    "c_cash_equ_beg_period",
    "c_cash_equ_end_period",
    "free_cashflow",
    "depr_fa_coga_dpba",
    "amort_intang_assets",
    "credit_impa_loss",
    "loss_fv_chg",
    "invest_loss",
)
# dividend:上游无 update_flag,``div_proc``(预案/股东大会通过/实施/不分配…)
# 是进展口径判别符;精确股息率因子消费 ex_date/cash_div/stk_div 等列。
DIVIDENDS_FIELDS = (
    "announcement_date",
    "report_period",
    "div_proc",
    "stk_div",
    "stk_bo_rate",
    "stk_co_rate",
    "cash_div",
    "cash_div_tax",
    "record_date",
    "ex_date",
    "pay_date",
    "div_listdate",
    "imp_ann_date",
)

#: 读取端还原领域记录时,发布行 → 构造关键字的身份/元数据键(值列之外)。
_ANNOUNCED_IDENTITY_FIELDS = frozenset(
    {
        "announcement_date",
        "report_period",
        "formal_announcement_date",
        "update_flag",
        "report_type",
        "comp_type",
        "div_proc",
        "stk_div",
        "stk_bo_rate",
        "stk_co_rate",
        "cash_div",
        "cash_div_tax",
        "record_date",
        "ex_date",
        "pay_date",
        "div_listdate",
        "imp_ann_date",
    }
)
_INCOME_VALUE_FIELDS = tuple(
    name
    for name in INCOME_STATEMENTS_FIELDS
    if name not in _ANNOUNCED_IDENTITY_FIELDS
)
_BALANCE_VALUE_FIELDS = tuple(
    name
    for name in BALANCE_SHEETS_FIELDS
    if name not in _ANNOUNCED_IDENTITY_FIELDS
)
_CASHFLOW_VALUE_FIELDS = tuple(
    name
    for name in CASHFLOW_STATEMENTS_FIELDS
    if name not in _ANNOUNCED_IDENTITY_FIELDS
)

# 研究数据冻结字段白名单:symbol 单独成列,available_at/observed_at/source
# 属于时点化必需元数据,不参与用户声明的 fields。
RESEARCH_RELEASE_METADATA_FIELDS = (
    "available_at",
    "observed_at",
    "source",
)

# issue #253:研究数据发布按 kind 可派生的因子/特征名 —— 发布侧元数据的
# 唯一事实来源。命名与组合管线的 ``extract_factor_matrix`` 输出一致(由
# finboard-backtest 单测锁定漂移);multi_period 入队门控与静态预检共用。
# issue #265:convertible_metrics 提供「快照转股价 x 同日正股收盘」的带日期
# 转股溢价率观测 —— 双低策略的溢价输入,PIT 门控与 daily_metrics 同语义。
RESEARCH_RELEASE_FEATURE_NAMES: dict[ReleaseDatasetKind, frozenset[str]] = {
    ReleaseDatasetKind.DAILY_METRICS: frozenset(
        {"pb", "turnover_rate", "market_cap", "earnings_yield", "dividend_yield"}
    ),
    ReleaseDatasetKind.FINANCIAL_INDICATORS: frozenset(
        {"roe", "gross_profit_margin", "debt_to_assets", "revenue_yoy"}
    ),
    ReleaseDatasetKind.CONVERTIBLE_METRICS: frozenset(
        {"conversion_premium", "conversion_value"}
    ),
}


def _release_dataset_kind(value: object) -> ReleaseDatasetKind:
    """容忍枚举 / 字符串 / 带 ``value`` 属性对象的 kind 归一。"""
    if isinstance(value, ReleaseDatasetKind):
        return value
    return ReleaseDatasetKind(str(getattr(value, "value", value)))


def research_release_derived_features(
    kinds: Iterable[object],
) -> frozenset[str]:
    """给定发布 kind 集合 → 运行时可派生的特征名并集。"""
    names: set[str] = set()
    for kind in kinds:
        names.update(RESEARCH_RELEASE_FEATURE_NAMES.get(_release_dataset_kind(kind), ()))
    return frozenset(names)

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_SYMBOL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.]{0,31}$")
_VALID_ADJUSTMENTS = frozenset({"qfq", "hqfq", "none"})


class DatasetReleaseError(RuntimeError):
    """研究数据发布错误基类。"""


class DatasetReleaseQualityError(DatasetReleaseError):
    """发布内容没有通过质量门。"""


class _FreezeCacheGateError(DatasetReleaseQualityError):
    """bars 冻结阶段的逐标的缓存工件错误(仅内部聚合用,issue #345)。

    只覆盖 ``source_artifact_missing`` / ``source_read_failed`` 两类逐标的
    失败,供冻结循环结束后聚合报告全部缺失标的;其余冻结错误(区间无
    数据 / 来源不匹配 / 发布期间缓存变更等)不进聚合,保持首个异常原样
    上抛。对外仍是 :class:`DatasetReleaseQualityError`,行为不变。
    """


def _aggregate_cache_gate_errors(
    first_error: BaseException,
    outcomes: list[ReleasedInstrument | BaseException],
) -> BaseException:
    """聚合缓存工件门错误为一条列出全部标的的错误(issue #345)。

    仅当首个异常本身是缓存工件门错误且同类失败不止一只时,才替换为
    聚合错误(``__cause__`` 保留首个异常);单只失败 / 首个异常属其他
    冻结阶段 / 外部取消等场景原样返回首个异常,既有语义零变化。
    """
    gate_errors = [item for item in outcomes if isinstance(item, _FreezeCacheGateError)]
    if len(gate_errors) < 2 or not any(item is first_error for item in gate_errors):
        return first_error
    aggregated = DatasetReleaseQualityError(
        f"以下 {len(gate_errors)} 个标的缓存工件缺失或读取失败,禁止发布: "
        + "; ".join(str(item) for item in gate_errors)
    )
    aggregated.__cause__ = first_error
    return aggregated


class ImmutableReleaseError(DatasetReleaseError):
    """尝试以不同规格覆盖已经冻结的发布。"""


class ReleaseIntegrityError(DatasetReleaseError):
    """发布清单或文件校验和不一致。"""


class ReleaseCapabilityError(DatasetReleaseError):
    """请求的资产能力在发布中不完整。"""


class CapabilityStatus(StrEnum):
    """一个资产研究能力是否具备可用数据、元数据与事件。"""

    READY = "ready"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True, slots=True)
class ReleaseLifecycleEvent:
    """冻结到发布中的时点化公司行为/合约事件。"""

    event_type: str
    effective_date: date
    available_at: datetime
    source: str
    dataset_version: str
    details: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.event_type or not self.source or not self.dataset_version:
            raise ValueError("生命周期事件类型、来源和版本不能为空")
        if self.available_at.tzinfo is None:
            raise ValueError("生命周期事件 available_at 必须带时区")
        effective_at = datetime.combine(
            self.effective_date,
            datetime.min.time(),
            tzinfo=self.available_at.tzinfo,
        )
        if self.available_at < effective_at:
            raise ValueError("生命周期事件 available_at 不能早于 effective_date")

    def as_dict(self) -> dict[str, object]:
        return {
            "event_type": self.event_type,
            "effective_date": self.effective_date.isoformat(),
            "available_at": self.available_at.isoformat(),
            "source": self.source,
            "dataset_version": self.dataset_version,
            "details": self.details,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ReleaseLifecycleEvent:
        return cls(
            event_type=str(raw["event_type"]),
            effective_date=date.fromisoformat(str(raw["effective_date"])),
            available_at=datetime.fromisoformat(str(raw["available_at"])),
            source=str(raw["source"]),
            dataset_version=str(raw["dataset_version"]),
            details=cast(dict[str, object], raw.get("details", {})),
        )


@dataclass(frozen=True, slots=True)
class ExecutionMetadata:
    """回测消费的资产规则快照。

    这些字段只描述研究执行假设,不会写入或修改实盘 Risk Manager。
    """

    lot_size: Decimal
    price_tick: Decimal
    settlement_days: int
    multiplier: Decimal = Decimal("1")
    margin_rate: Decimal | None = None
    stamp_tax_rate: Decimal = Decimal("0")
    commission_rate: Decimal = Decimal("0.0003")
    commission_min: Decimal = Decimal("5")
    trading_calendar: str = "SSE"
    allows_short: bool = False

    def __post_init__(self) -> None:
        if self.lot_size <= 0:
            raise ValueError("lot_size 必须为正")
        if self.price_tick <= 0:
            raise ValueError("price_tick 必须为正")
        if self.settlement_days < 0:
            raise ValueError("settlement_days 不能为负")
        if self.multiplier <= 0:
            raise ValueError("multiplier 必须为正")
        if self.margin_rate is not None and not (Decimal("0") < self.margin_rate <= Decimal("1")):
            raise ValueError("margin_rate 必须落在 (0, 1]")
        if self.stamp_tax_rate < 0:
            raise ValueError("stamp_tax_rate 不能为负")
        if self.commission_rate < 0 or self.commission_min < 0:
            raise ValueError("佣金参数不能为负")
        if not self.trading_calendar:
            raise ValueError("trading_calendar 不能为空")

    def as_dict(self) -> dict[str, object]:
        return {
            "lot_size": str(self.lot_size),
            "price_tick": str(self.price_tick),
            "settlement_days": self.settlement_days,
            "multiplier": str(self.multiplier),
            "margin_rate": str(self.margin_rate) if self.margin_rate is not None else None,
            "stamp_tax_rate": str(self.stamp_tax_rate),
            "commission_rate": str(self.commission_rate),
            "commission_min": str(self.commission_min),
            "trading_calendar": self.trading_calendar,
            "allows_short": self.allows_short,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ExecutionMetadata:
        margin = raw.get("margin_rate")
        return cls(
            lot_size=Decimal(str(raw["lot_size"])),
            price_tick=Decimal(str(raw["price_tick"])),
            settlement_days=int(str(raw["settlement_days"])),
            multiplier=Decimal(str(raw.get("multiplier", "1"))),
            margin_rate=Decimal(str(margin)) if margin is not None else None,
            stamp_tax_rate=Decimal(str(raw.get("stamp_tax_rate", "0"))),
            commission_rate=Decimal(str(raw.get("commission_rate", "0.0003"))),
            commission_min=Decimal(str(raw.get("commission_min", "5"))),
            trading_calendar=str(raw.get("trading_calendar", "SSE")),
            allows_short=bool(raw.get("allows_short", False)),
        )


@dataclass(frozen=True, slots=True)
class ConvertibleReleaseMetadata:
    """冻结进发布的可转债条款快照(issue #265)。

    来源是 ``convertible_metadata`` 表(tushare cb_basic + akshare 评级兜底
    回填)。PIT 语义(诚实边界):cb_basic 是**当前时点**快照,不含转股价
    历史变动(下修史);``observed_at`` 是快照摄取时间,由 data_sync 写入。
    下游派生观测(转股溢价率)据此只能宣称「冻结快照转股价 x 同日收盘」
    语义,不得宣称全历史 PIT。
    """

    underlying_stock_code: str
    conversion_price: Decimal
    observed_at: datetime
    issue_date: date | None = None
    maturity_date: date | None = None
    rating: str | None = None

    def __post_init__(self) -> None:
        if self.conversion_price <= 0:
            raise ValueError("conversion_price 必须为正")
        if self.observed_at.tzinfo is None:
            raise ValueError("observed_at 必须带时区")

    def as_dict(self) -> dict[str, object]:
        return {
            "underlying_stock_code": self.underlying_stock_code,
            "conversion_price": str(self.conversion_price),
            "observed_at": self.observed_at.isoformat(),
            "issue_date": self.issue_date.isoformat() if self.issue_date else None,
            "maturity_date": (
                self.maturity_date.isoformat() if self.maturity_date else None
            ),
            "rating": self.rating,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ConvertibleReleaseMetadata:
        issue_raw = raw.get("issue_date")
        maturity_raw = raw.get("maturity_date")
        return cls(
            underlying_stock_code=str(raw["underlying_stock_code"]),
            conversion_price=Decimal(str(raw["conversion_price"])),
            observed_at=datetime.fromisoformat(str(raw["observed_at"])),
            issue_date=date.fromisoformat(str(issue_raw)) if issue_raw else None,
            maturity_date=(
                date.fromisoformat(str(maturity_raw)) if maturity_raw else None
            ),
            rating=str(raw["rating"]) if raw.get("rating") is not None else None,
        )


@dataclass(frozen=True, slots=True)
class ResearchEtfCatalogEntry:
    """#66 首期多资产 ETF sleeve 的保守元数据种子。"""

    code: str
    name: str
    category: EtfCategory
    asset_class: AssetClass
    list_date: date
    underlying_index: str | None = None


RESEARCH_ETF_CATALOG: tuple[ResearchEtfCatalogEntry, ...] = (
    ResearchEtfCatalogEntry(
        "510300.SH",
        "沪深300ETF",
        EtfCategory.INDEX,
        AssetClass.EQUITY,
        date(2012, 5, 28),
        "000300.SH",
    ),
    ResearchEtfCatalogEntry(
        "159915.SZ",
        "创业板ETF",
        EtfCategory.INDEX,
        AssetClass.EQUITY,
        date(2011, 9, 20),
        "399006.SZ",
    ),
    ResearchEtfCatalogEntry(
        "513100.SH",
        "纳指ETF",
        EtfCategory.CROSS_BORDER,
        AssetClass.EQUITY,
        date(2013, 5, 15),
        "NDX.US",
    ),
    ResearchEtfCatalogEntry(
        "513500.SH",
        "标普500ETF",
        EtfCategory.CROSS_BORDER,
        AssetClass.EQUITY,
        date(2013, 12, 5),
        "SPX.US",
    ),
    ResearchEtfCatalogEntry(
        "518880.SH",
        "黄金ETF",
        EtfCategory.COMMODITY,
        AssetClass.COMMODITY,
        date(2013, 7, 29),
    ),
    ResearchEtfCatalogEntry(
        "511010.SH",
        "国债ETF",
        EtfCategory.BOND,
        AssetClass.FIXED_INCOME,
        date(2013, 3, 5),
    ),
    ResearchEtfCatalogEntry(
        "511260.SH",
        "十年国债ETF",
        EtfCategory.BOND,
        AssetClass.FIXED_INCOME,
        date(2017, 8, 16),
    ),
)
_ETF_CATALOG_BY_CODE = {item.code: item for item in RESEARCH_ETF_CATALOG}


def research_etf_catalog_entry(code: str) -> ResearchEtfCatalogEntry | None:
    """返回首期研究 ETF 种子;未知代码不猜测分类。"""

    return _ETF_CATALOG_BY_CODE.get(code.upper())


def default_execution_metadata(
    *,
    market: Market,
    instrument_type: InstrumentType,
    etf_category: EtfCategory | None = None,
    multiplier: Decimal = Decimal("1"),
    margin_rate: Decimal | None = None,
) -> ExecutionMetadata:
    """根据已知资产类型生成显式研究执行元数据。

    未知市场/类型直接 raise,禁止静默套用 A 股股票规则。
    """

    if market is Market.A_SHARE and instrument_type is InstrumentType.STOCK:
        return ExecutionMetadata(
            lot_size=Decimal("100"),
            price_tick=Decimal("0.01"),
            settlement_days=1,
            stamp_tax_rate=Decimal("0.0005"),
            trading_calendar="SSE/SZSE/BSE",
        )
    if market is Market.A_SHARE and instrument_type is InstrumentType.ETF:
        if etf_category is None:
            raise ReleaseCapabilityError("ETF 缺少 etf_category,无法确定 T+N/税费/手数")
        if etf_category is EtfCategory.BOND:
            return ExecutionMetadata(
                lot_size=Decimal("10"),
                price_tick=Decimal("0.001"),
                settlement_days=1,
                stamp_tax_rate=Decimal("0"),
                commission_rate=Decimal("0.00003"),
                trading_calendar="SSE/SZSE",
            )
        if etf_category is EtfCategory.MONEY_MARKET:
            return ExecutionMetadata(
                lot_size=Decimal("100"),
                price_tick=Decimal("0.001"),
                settlement_days=0,
                stamp_tax_rate=Decimal("0"),
                commission_rate=Decimal("0"),
                commission_min=Decimal("0"),
                trading_calendar="SSE/SZSE",
            )
        settlement = 0 if etf_category in (EtfCategory.CROSS_BORDER, EtfCategory.COMMODITY) else 1
        return ExecutionMetadata(
            lot_size=Decimal("100"),
            price_tick=Decimal("0.001"),
            settlement_days=settlement,
            stamp_tax_rate=Decimal("0"),
            trading_calendar="SSE/SZSE",
        )
    if market is Market.A_SHARE and instrument_type is InstrumentType.CONVERTIBLE:
        return ExecutionMetadata(
            lot_size=Decimal("10"),
            price_tick=Decimal("0.001"),
            settlement_days=0,
            stamp_tax_rate=Decimal("0"),
            commission_rate=Decimal("0.0002"),
            commission_min=Decimal("1"),
            trading_calendar="SSE/SZSE",
        )
    if market is Market.A_SHARE and instrument_type is InstrumentType.BOND:
        return ExecutionMetadata(
            lot_size=Decimal("10"),
            price_tick=Decimal("0.001"),
            settlement_days=0,
            stamp_tax_rate=Decimal("0"),
            commission_rate=Decimal("0.00003"),
            trading_calendar="SSE/SZSE",
        )
    if market is Market.A_SHARE and instrument_type is InstrumentType.INDEX:
        # 指数基准资产(issue #184):只进数据/发布通道供基准曲线与超额收益
        # 计算,不可撮合 —— 执行元数据只是数据域占位(零费用、整手=1)。
        # 回测撮合域没有 INDEX 撮合规则,若把指数放进可交易 universe 会
        # 按默认 STOCK 规则处理,属调用方误用,不在本通道内放行。
        return ExecutionMetadata(
            lot_size=Decimal("1"),
            price_tick=Decimal("0.01"),
            settlement_days=0,
            stamp_tax_rate=Decimal("0"),
            commission_rate=Decimal("0"),
            commission_min=Decimal("0"),
            trading_calendar="SSE/SZSE",
        )
    if market is Market.FUTURE and instrument_type is InstrumentType.FUTURES:
        if margin_rate is None:
            raise ReleaseCapabilityError("期货缺少 margin_rate")
        return ExecutionMetadata(
            lot_size=Decimal("1"),
            price_tick=Decimal("0.01"),
            settlement_days=0,
            multiplier=multiplier,
            margin_rate=margin_rate,
            stamp_tax_rate=Decimal("0"),
            commission_min=Decimal("0"),
            trading_calendar="FUTURES_EXCHANGE",
            allows_short=True,
        )
    raise ReleaseCapabilityError(
        f"无研究执行元数据: market={market.value} type={instrument_type.value}"
    )


@dataclass(frozen=True, slots=True)
class ReleaseInstrumentSpec:
    """一项待冻结标的的时点化元数据。"""

    code: str
    name: str
    market: Market
    instrument_type: InstrumentType
    asset_class: AssetClass
    available_at: datetime
    execution: ExecutionMetadata
    exchange: str | None = None
    listing_board: str = "unknown"
    currency: str = "CNY"
    etf_category: EtfCategory | None = None
    convertible: ConvertibleReleaseMetadata | None = None
    list_date: date | None = None
    delist_date: date | None = None
    industry: str | None = None
    status: ListingStatus = ListingStatus.UNKNOWN
    metadata_complete: bool = True
    lifecycle_events: tuple[ReleaseLifecycleEvent, ...] = ()
    present_event_types: tuple[str, ...] = ()
    required_event_types: tuple[str, ...] = ()
    name_history: tuple[tuple[str, date, date | None], ...] = ()
    index_return_basis: str | None = None

    def __post_init__(self) -> None:
        if not _SAFE_SYMBOL.fullmatch(self.code):
            raise ValueError(f"不安全或非法标的代码: {self.code}")
        if not self.name:
            raise ValueError("name 不能为空")
        if self.available_at.tzinfo is None:
            raise ValueError("available_at 必须带时区")
        if self.instrument_type is InstrumentType.ETF and self.etf_category is None:
            raise ValueError("ETF 必须声明 etf_category")
        _validate_index_return_basis(self.instrument_type, self.index_return_basis)
        event_types = {event.event_type for event in self.lifecycle_events}
        if not event_types.issubset(self.present_event_types):
            raise ValueError("lifecycle_events 的类型必须包含在 present_event_types")

    @property
    def capability_key(self) -> str:
        if self.instrument_type is InstrumentType.ETF:
            assert self.etf_category is not None
            return f"etf:{self.etf_category.value}"
        return self.instrument_type.value


@dataclass(frozen=True, slots=True)
class DatasetReleaseSpec:
    """一次冻结发布的不可变输入规格。"""

    release_id: str
    dataset_name: str
    source: str
    version: str
    start_date: date
    end_date: date
    code_version: str
    schema_version: str = RELEASE_SCHEMA_VERSION
    period: BarPeriod = BarPeriod.D1
    adjustment: str = "qfq"
    fields: tuple[str, ...] = RELEASE_FIELDS
    dataset_kind: ReleaseDatasetKind = ReleaseDatasetKind.BARS
    required_capabilities: tuple[str, ...] = (
        InstrumentType.STOCK.value,
        f"etf:{EtfCategory.INDEX.value}",
        f"etf:{EtfCategory.CROSS_BORDER.value}",
        f"etf:{EtfCategory.COMMODITY.value}",
        f"etf:{EtfCategory.BOND.value}",
    )
    availability_rules: tuple[tuple[str, str], ...] = (
        ("daily_bars", "T 日收盘后可知;回测按事件时间逐 Bar 暴露"),
        ("instrument_metadata", "available_at <= decision_at"),
        ("lifecycle_events", "available_at <= decision_at"),
    )
    known_limitations: tuple[str, ...] = ()
    minimum_symbol_coverage: Decimal = Decimal("0.98")
    minimum_release_coverage: Decimal = Decimal("0.98")
    max_anomaly_ratio: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        for value, name in (
            (self.release_id, "release_id"),
            (self.dataset_name, "dataset_name"),
            (self.source, "source"),
            (self.version, "version"),
            (self.schema_version, "schema_version"),
        ):
            if not _SAFE_ID.fullmatch(value):
                raise ValueError(f"{name} 只能包含字母、数字、点、下划线和连字符")
        if self.start_date > self.end_date:
            raise ValueError("start_date 不能晚于 end_date")
        if self.adjustment not in _VALID_ADJUSTMENTS:
            raise ValueError(f"不支持的 adjustment: {self.adjustment}")
        if not self.fields:
            raise ValueError("fields 不能为空")
        if len(self.fields) != len(set(self.fields)):
            raise ValueError("fields 不能重复")
        unknown_fields = set(self.fields) - _fields_whitelist(self.dataset_kind)
        if unknown_fields:
            raise ValueError(
                f"{self.dataset_kind.value} 发布 fields 包含未冻结字段: "
                f"{sorted(unknown_fields)}"
            )
        if self.dataset_kind is ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS and set(self.fields) != set(
            INDUSTRY_MEMBERSHIP_FIELDS
        ):
            raise ValueError("行业成员发布须完整冻结分类、区间和成员身份")
        if not (Decimal("0") < self.minimum_symbol_coverage <= Decimal("1")):
            raise ValueError("minimum_symbol_coverage 必须落在 (0, 1]")
        if not (Decimal("0") < self.minimum_release_coverage <= Decimal("1")):
            raise ValueError("minimum_release_coverage 必须落在 (0, 1]")
        if not (Decimal("0") <= self.max_anomaly_ratio <= Decimal("1")):
            raise ValueError("max_anomaly_ratio 必须落在 [0, 1]")


def _fields_whitelist(kind: ReleaseDatasetKind) -> frozenset[str]:
    """按数据集类型返回冻结字段白名单。"""
    if kind is ReleaseDatasetKind.DAILY_METRICS:
        return frozenset(DAILY_METRICS_FIELDS)
    if kind is ReleaseDatasetKind.FINANCIAL_INDICATORS:
        return frozenset(FINANCIAL_INDICATORS_FIELDS)
    if kind is ReleaseDatasetKind.CONVERTIBLE_METRICS:
        return frozenset(CONVERTIBLE_METRICS_FIELDS)
    if kind is ReleaseDatasetKind.INCOME_STATEMENTS:
        return frozenset(INCOME_STATEMENTS_FIELDS)
    if kind is ReleaseDatasetKind.BALANCE_SHEETS:
        return frozenset(BALANCE_SHEETS_FIELDS)
    if kind is ReleaseDatasetKind.CASHFLOW_STATEMENTS:
        return frozenset(CASHFLOW_STATEMENTS_FIELDS)
    if kind is ReleaseDatasetKind.DIVIDENDS:
        return frozenset(DIVIDENDS_FIELDS)
    if kind is ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS:
        return frozenset(INDUSTRY_MEMBERSHIP_FIELDS)
    if kind is ReleaseDatasetKind.EQUITY_EXECUTION_DAILY:
        return frozenset(EQUITY_EXECUTION_DAILY_FIELDS)
    if kind is ReleaseDatasetKind.CORPORATE_ACTIONS:
        return frozenset(CORPORATE_ACTION_FIELDS)
    if kind is ReleaseDatasetKind.FUTURES_EXECUTION_DAILY:
        return frozenset(FUTURES_EXECUTION_DAILY_FIELDS)
    if kind is ReleaseDatasetKind.FUTURES_INTRADAY:
        return frozenset(FUTURES_INTRADAY_FIELDS)
    return frozenset(RELEASE_FIELDS)


@dataclass(frozen=True, slots=True)
class ReleasedInstrument:
    """冻结发布中的逐标的资产、文件和覆盖快照。"""

    code: str
    name: str
    market: Market
    instrument_type: InstrumentType
    asset_class: AssetClass
    available_at: datetime
    execution: ExecutionMetadata
    artifact_path: str
    artifact_checksum: str
    artifact_size: int
    row_count: int
    start_date: date
    end_date: date
    expected_sessions: int
    missing_sessions: int
    suspended_sessions: int
    anomaly_count: int
    coverage_pct: Decimal
    category: str
    ready: bool
    issues: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    exchange: str | None = None
    listing_board: str = "unknown"
    currency: str = "CNY"
    etf_category: EtfCategory | None = None
    convertible: ConvertibleReleaseMetadata | None = None
    list_date: date | None = None
    delist_date: date | None = None
    industry: str | None = None
    status: ListingStatus = ListingStatus.UNKNOWN
    metadata_complete: bool = True
    lifecycle_events: tuple[ReleaseLifecycleEvent, ...] = ()
    present_event_types: tuple[str, ...] = ()
    required_event_types: tuple[str, ...] = ()
    name_history: tuple[tuple[str, date, date | None], ...] = ()
    # issue #386:异常口径拆分——anomaly_count 只计 OHLCV 异常;重复与
    # lifecycle(早于 list_date / 晚于 delist_date)独立计数,可见不阻断。
    # 仅 bars 冻结路径填非零值;as_dict 对零值省略键,旧 manifest 逐字节
    # 兼容,from_dict 对缺键回退 0。
    duplicate_count: int = 0
    pre_list_bars: int = 0
    post_delist_bars: int = 0
    index_return_basis: str | None = None

    def __post_init__(self) -> None:
        _validate_index_return_basis(self.instrument_type, self.index_return_basis)

    @property
    def capability_key(self) -> str:
        if self.instrument_type is InstrumentType.ETF:
            assert self.etf_category is not None
            return f"etf:{self.etf_category.value}"
        return self.instrument_type.value

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "name": self.name,
            "market": self.market.value,
            "instrument_type": self.instrument_type.value,
            "asset_class": self.asset_class.value,
            "available_at": self.available_at.isoformat(),
            "execution": self.execution.as_dict(),
            "artifact_path": self.artifact_path,
            "artifact_checksum": self.artifact_checksum,
            "artifact_size": self.artifact_size,
            "row_count": self.row_count,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "expected_sessions": self.expected_sessions,
            "missing_sessions": self.missing_sessions,
            "suspended_sessions": self.suspended_sessions,
            "anomaly_count": self.anomaly_count,
            "coverage_pct": str(self.coverage_pct),
            "category": self.category,
            "ready": self.ready,
            "issues": list(self.issues),
            **({"sources": list(self.sources)} if self.sources else {}),
            # issue #386:零值省略键,干净标的的 manifest 与旧版本逐字节一致。
            **({"duplicate_count": self.duplicate_count} if self.duplicate_count else {}),
            **({"pre_list_bars": self.pre_list_bars} if self.pre_list_bars else {}),
            **({"post_delist_bars": self.post_delist_bars} if self.post_delist_bars else {}),
            "exchange": self.exchange,
            "listing_board": self.listing_board,
            "currency": self.currency,
            "etf_category": self.etf_category.value if self.etf_category else None,
            # issue #265:转债条款快照(含 observed_at PIT 语义)随 manifest
            # 冻结,None 时省略键 —— 非转债标的的 manifest 不变(checksum 稳定)。
            **({"convertible": self.convertible.as_dict()} if self.convertible else {}),
            "list_date": self.list_date.isoformat() if self.list_date else None,
            "delist_date": self.delist_date.isoformat() if self.delist_date else None,
            "industry": self.industry,
            "status": self.status.value,
            "metadata_complete": self.metadata_complete,
            **({"index_return_basis": self.index_return_basis} if self.index_return_basis else {}),
            "lifecycle_events": [event.as_dict() for event in self.lifecycle_events],
            "present_event_types": list(self.present_event_types),
            "required_event_types": list(self.required_event_types),
            "name_history": [
                {
                    "name": name,
                    "valid_from": valid_from.isoformat(),
                    "valid_to": valid_to.isoformat() if valid_to else None,
                }
                for name, valid_from, valid_to in self.name_history
            ],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ReleasedInstrument:
        execution = cast(dict[str, object], raw["execution"])
        history_raw = cast(list[dict[str, object]], raw.get("name_history", []))
        etf_raw = raw.get("etf_category")
        convertible_raw = raw.get("convertible")
        list_raw = raw.get("list_date")
        delist_raw = raw.get("delist_date")
        events_raw = cast(
            list[dict[str, object]],
            raw.get("lifecycle_events", []),
        )
        return cls(
            code=str(raw["code"]),
            name=str(raw["name"]),
            market=Market(str(raw["market"])),
            instrument_type=InstrumentType(str(raw["instrument_type"])),
            asset_class=AssetClass(str(raw["asset_class"])),
            available_at=datetime.fromisoformat(str(raw["available_at"])),
            execution=ExecutionMetadata.from_dict(execution),
            artifact_path=str(raw["artifact_path"]),
            artifact_checksum=str(raw["artifact_checksum"]),
            artifact_size=int(str(raw["artifact_size"])),
            row_count=int(str(raw["row_count"])),
            start_date=date.fromisoformat(str(raw["start_date"])),
            end_date=date.fromisoformat(str(raw["end_date"])),
            expected_sessions=int(str(raw["expected_sessions"])),
            missing_sessions=int(str(raw["missing_sessions"])),
            suspended_sessions=int(str(raw["suspended_sessions"])),
            anomaly_count=int(str(raw["anomaly_count"])),
            coverage_pct=Decimal(str(raw["coverage_pct"])),
            category=str(raw["category"]),
            ready=bool(raw["ready"]),
            issues=tuple(str(item) for item in cast(list[object], raw.get("issues", []))),
            sources=tuple(str(item) for item in cast(list[object], raw.get("sources", []))),
            duplicate_count=int(str(raw.get("duplicate_count", 0))),
            pre_list_bars=int(str(raw.get("pre_list_bars", 0))),
            post_delist_bars=int(str(raw.get("post_delist_bars", 0))),
            exchange=str(raw["exchange"]) if raw.get("exchange") is not None else None,
            listing_board=str(raw.get("listing_board", "unknown")),
            currency=str(raw.get("currency", "CNY")),
            etf_category=EtfCategory(str(etf_raw)) if etf_raw is not None else None,
            convertible=(
                ConvertibleReleaseMetadata.from_dict(
                    cast(dict[str, object], convertible_raw)
                )
                if convertible_raw is not None
                else None
            ),
            list_date=date.fromisoformat(str(list_raw)) if list_raw is not None else None,
            delist_date=(date.fromisoformat(str(delist_raw)) if delist_raw is not None else None),
            industry=str(raw["industry"]) if raw.get("industry") is not None else None,
            status=ListingStatus(str(raw.get("status", ListingStatus.UNKNOWN.value))),
            metadata_complete=bool(raw.get("metadata_complete", True)),
            index_return_basis=cast(str | None, raw.get("index_return_basis")),
            lifecycle_events=tuple(ReleaseLifecycleEvent.from_dict(item) for item in events_raw),
            present_event_types=tuple(
                str(item) for item in cast(list[object], raw.get("present_event_types", []))
            ),
            required_event_types=tuple(
                str(item) for item in cast(list[object], raw.get("required_event_types", []))
            ),
            name_history=tuple(
                (
                    str(item["name"]),
                    date.fromisoformat(str(item["valid_from"])),
                    (
                        date.fromisoformat(str(item["valid_to"]))
                        if item.get("valid_to") is not None
                        else None
                    ),
                )
                for item in history_raw
            ),
        )


@dataclass(frozen=True, slots=True)
class AssetCapability:
    """发布对某类资产研究的就绪报告。"""

    key: str
    status: CapabilityStatus
    symbol_count: int
    ready_count: int
    missing_requirements: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return self.status is CapabilityStatus.READY

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "status": self.status.value,
            "symbol_count": self.symbol_count,
            "ready_count": self.ready_count,
            "missing_requirements": list(self.missing_requirements),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> AssetCapability:
        return cls(
            key=str(raw["key"]),
            status=CapabilityStatus(str(raw["status"])),
            symbol_count=int(str(raw["symbol_count"])),
            ready_count=int(str(raw["ready_count"])),
            missing_requirements=tuple(
                str(item) for item in cast(list[object], raw.get("missing_requirements", []))
            ),
        )


@dataclass(frozen=True, slots=True)
class ResearchDatasetRelease:
    """可持久化、可复现的冻结数据发布。"""

    release_id: str
    dataset_name: str
    source: str
    version: str
    schema_version: str
    start_date: date
    end_date: date
    period: BarPeriod
    adjustment: str
    fields: tuple[str, ...]
    availability_rules: tuple[tuple[str, str], ...]
    code_version: str
    published_at: datetime
    instruments: tuple[ReleasedInstrument, ...]
    capabilities: tuple[AssetCapability, ...]
    quality_status: DatasetQualityStatus
    quality_report: dict[str, object]
    dataset_kind: ReleaseDatasetKind = ReleaseDatasetKind.BARS
    known_limitations: tuple[str, ...] = ()
    storage_uri: str = ""
    metadata_version: str = ASSET_METADATA_VERSION
    release_checksum: str = ""
    # issue #253:发布时可派生的特征名(按 kind 从 RESEARCH_RELEASE_FEATURE_NAMES
    # 推导冻结)。bars 发布为空元组。
    derived_features: tuple[str, ...] = ()
    _instruments_by_code: dict[str, ReleasedInstrument] = field(
        init=False, repr=False, compare=False,
    )

    def __post_init__(self) -> None:
        by_code: dict[str, ReleasedInstrument] = {}
        for item in self.instruments:
            by_code.setdefault(item.code, item)
        object.__setattr__(self, "_instruments_by_code", by_code)

    @property
    def symbol_count(self) -> int:
        return len(self.instruments)

    @property
    def row_count(self) -> int:
        return sum(item.row_count for item in self.instruments)

    @property
    def coverage_pct(self) -> Decimal:
        if not self.instruments:
            return Decimal("0")
        return sum(
            (item.coverage_pct for item in self.instruments),
            start=Decimal("0"),
        ) / Decimal(len(self.instruments))

    @property
    def is_usable(self) -> bool:
        return self.quality_status in (
            DatasetQualityStatus.PASSED,
            DatasetQualityStatus.WARNINGS,
        )

    @property
    def derived_feature_names(self) -> frozenset[str]:
        """本发布可派生的特征名(issue #253)。

        优先取发布时冻结的 ``derived_features`` 元数据;旧发布(字段为空)
        回退按 ``dataset_kind`` 从映射推导,保证已存在发布的入队校验不误拒。
        """
        if self.derived_features:
            return frozenset(self.derived_features)
        return research_release_derived_features((self.dataset_kind,))

    @property
    def manifest(self) -> DatasetManifest:
        """兼容 #58 的基础 manifest 契约。"""

        return DatasetManifest(
            dataset_name=self.dataset_name,
            source=self.source,
            version=self.version,
            start_date=self.start_date,
            end_date=self.end_date,
            row_count=self.row_count,
            symbol_count=self.symbol_count,
            coverage_pct=self.coverage_pct,
            checksum=self.release_checksum,
            quality_status=self.quality_status,
            quality_report=self.quality_report,
            published_at=self.published_at,
            code_version=self.code_version,
        )

    def instrument(self, code: str, *, require_ready: bool = True) -> ReleasedInstrument:
        item = self._instruments_by_code.get(code)
        if item is None:
            raise ReleaseCapabilityError(
                f"标的 {code} 不在发布 {self.release_id} 中,禁止回退到外部数据源"
            )
        if require_ready and not item.ready:
            raise ReleaseCapabilityError(
                f"标的 {code} 在发布 {self.release_id} 中未就绪: {item.issues}"
            )
        return item

    def require_capability(self, key: str) -> AssetCapability:
        for capability in self.capabilities:
            if capability.key == key:
                if not capability.ready:
                    raise ReleaseCapabilityError(
                        f"发布 {self.release_id} 的 {key} 能力不完整: "
                        f"{capability.missing_requirements}"
                    )
                return capability
        raise ReleaseCapabilityError(f"发布 {self.release_id} 未声明 {key} 能力")

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "release_id": self.release_id,
            "dataset_name": self.dataset_name,
            "source": self.source,
            "version": self.version,
            "schema_version": self.schema_version,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "period": self.period.value,
            "adjustment": self.adjustment,
            "fields": list(self.fields),
            "dataset_kind": self.dataset_kind.value,
            "availability_rules": [
                {"dataset": dataset, "rule": rule} for dataset, rule in self.availability_rules
            ],
            "code_version": self.code_version,
            "published_at": self.published_at.isoformat(),
            "instruments": [item.as_dict() for item in self.instruments],
            "capabilities": [item.as_dict() for item in self.capabilities],
            "quality_status": self.quality_status.value,
            "quality_report": self.quality_report,
            "known_limitations": list(self.known_limitations),
            "storage_uri": self.storage_uri,
            "metadata_version": self.metadata_version,
            "release_checksum": self.release_checksum,
        }
        if self.derived_features:
            # issue #253:仅研究发布携带该键。空值不序列化使旧 manifest
            # (bars 与既有研究发布)的重算 checksum 保持稳定。
            payload["derived_features"] = list(self.derived_features)
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ResearchDatasetRelease:
        availability_raw = cast(list[dict[str, object]], raw.get("availability_rules", []))
        instruments_raw = cast(list[dict[str, object]], raw.get("instruments", []))
        capabilities_raw = cast(list[dict[str, object]], raw.get("capabilities", []))
        quality_report = cast(dict[str, object], raw.get("quality_report", {}))
        return cls(
            release_id=str(raw["release_id"]),
            dataset_name=str(raw["dataset_name"]),
            source=str(raw["source"]),
            version=str(raw["version"]),
            schema_version=str(raw["schema_version"]),
            start_date=date.fromisoformat(str(raw["start_date"])),
            end_date=date.fromisoformat(str(raw["end_date"])),
            period=BarPeriod(str(raw["period"])),
            adjustment=str(raw["adjustment"]),
            fields=tuple(str(item) for item in cast(list[object], raw["fields"])),
            dataset_kind=ReleaseDatasetKind(
                str(raw.get("dataset_kind", ReleaseDatasetKind.BARS.value))
            ),
            availability_rules=tuple(
                (str(item["dataset"]), str(item["rule"])) for item in availability_raw
            ),
            code_version=str(raw.get("code_version", "")),
            published_at=datetime.fromisoformat(str(raw["published_at"])),
            instruments=tuple(ReleasedInstrument.from_dict(item) for item in instruments_raw),
            capabilities=tuple(AssetCapability.from_dict(item) for item in capabilities_raw),
            quality_status=DatasetQualityStatus(str(raw["quality_status"])),
            quality_report=quality_report,
            known_limitations=tuple(
                str(item) for item in cast(list[object], raw.get("known_limitations", []))
            ),
            storage_uri=str(raw.get("storage_uri", "")),
            metadata_version=str(raw.get("metadata_version", ASSET_METADATA_VERSION)),
            release_checksum=str(raw.get("release_checksum", "")),
            derived_features=tuple(
                str(item)
                for item in cast(list[object], raw.get("derived_features", ()) or ())
            ),
        )

    def symbol_codes(self) -> frozenset[str]:
        """发布标的代码集合(一致性校验 / diff 用)。"""
        return frozenset(item.code for item in self.instruments)


def symbol_set_diff(
    release_a: ResearchDatasetRelease,
    release_b: ResearchDatasetRelease,
    *,
    preview_limit: int = 200,
) -> dict[str, object]:
    """两份发布的标的集 diff(issue #252):计数 + 具名清单(有界预览)。

    供发布后自检(如 financial_indicators vs bars 主发布的并集一致性):
    ``only_in_release`` / ``only_in_other`` 是差集的字典序预览(截断由
    ``truncated`` 标注),计数始终是全量精确值,与 #206 返回瘦身精神一致。
    """
    codes_a = release_a.symbol_codes()
    codes_b = release_b.symbol_codes()
    only_a = sorted(codes_a - codes_b)
    only_b = sorted(codes_b - codes_a)
    return {
        "release_id": release_a.release_id,
        "other_release_id": release_b.release_id,
        "symbol_count_a": len(codes_a),
        "symbol_count_b": len(codes_b),
        "common_count": len(codes_a & codes_b),
        "only_in_release_count": len(only_a),
        "only_in_other_count": len(only_b),
        "only_in_release": only_a[:preview_limit],
        "only_in_other": only_b[:preview_limit],
        "preview_limit": preview_limit,
        "truncated": len(only_a) > preview_limit or len(only_b) > preview_limit,
        "consistent": not only_a and not only_b,
    }


@dataclass(frozen=True, slots=True)
class _BarAudit:
    start_date: date
    end_date: date
    expected_sessions: int
    missing_sessions: int
    suspended_sessions: int
    anomaly_count: int
    duplicate_count: int
    pre_list_bars: int
    post_delist_bars: int
    coverage_pct: Decimal
    category: str
    issues: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class _ResearchAudit:
    """研究数据(非 bars)逐标的冻结审计。"""

    start_date: date
    end_date: date
    expected_sessions: int
    missing_sessions: int
    record_count: int
    field_null_counts: dict[str, int]
    coverage_pct: Decimal
    category: str
    issues: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class PointInTimeBar:
    """带机器可判定 ``available_at`` 的冻结 Bar 视图。"""

    bar: Bar
    available_at: datetime


@dataclass(frozen=True, slots=True)
class PointInTimePrice:
    """价格特征计算所需的轻量 PIT 收盘价视图。"""

    timestamp: datetime
    close: Decimal
    available_at: datetime


@dataclass(frozen=True, slots=True)
class CloseHistoryColumns:
    """列式 PIT close 历史(issue #300):四条按 bar 顺序平行的序列。

    ``available_at`` 是 ``dates`` 的确定性函数(D1 = 业务日期 + 市场收盘规则),
    随日期单调非递减,因此 PIT 门控(``available_at <= decision_at``)是严格
    前缀,切片由 :func:`_pit_close_history` 二分完成,与逐行过滤逐值等价。
    ``closes`` 为 float64 直出(不经 ``Decimal`` 往返);``last_timestamp`` 为
    末根 bar 的归一化 timestamp(D1 恒为当日 00:00 UTC,非 D1 为原始
    timestamp),供特征观测 ``observed_at`` 使用;空序列为 ``None``。
    """

    dates: tuple[date, ...]
    available_at: tuple[datetime, ...]
    closes: np.ndarray
    last_timestamp: datetime | None
    #: 可选携带的 open 平行序列(issue #336,next_open 执行价基用);仅请求时
    #: 读取,None 表示未携带(open 缺失的标的由消费方回退对象路径读取)。
    opens: np.ndarray | None = None

    def __len__(self) -> int:
        return len(self.dates)


@cache
def d1_available_at(market: Market, business_date: date) -> datetime:
    """D1 available_at 的按(市场, 业务日期)记忆化派生(#300)。

    与 :func:`_timestamp_available_at` 的 D1 分支逐值等价——timestamp 归一化
    只保留业务日期后,available_at 仅由(市场, 日期)决定,逐行重算
    ZoneInfo 时区换算纯属重复;调用方须以归一化后的业务日期传入。
    """

    return _timestamp_available_at(
        datetime.combine(business_date, time.min, tzinfo=UTC),
        BarPeriod.D1,
        market,
    )


def close_history_from_columns(
    columns: CloseColumns,
    *,
    market: Market,
    decision_at: datetime,
) -> CloseHistoryColumns:
    """``CloseColumns`` + 市场规则 → PIT 门控列式 close 历史(#300)。

    provider 异步路径(:meth:`FrozenReleaseProvider.fetch_close_history`)与
    独立进程 worker(#288 池,issue #300 同步化)共用的派生逻辑:
    available_at 按业务日期记忆化派生,``decision_at`` 前缀切片;D1 的归一化
    timestamp 恒为当日 00:00 UTC,末根 timestamp 由切片后末位业务日期还原
    (等价对象路径 ``points[-1].timestamp``,不随全区间末端漂移)。
    """

    available_at = tuple(d1_available_at(market, day) for day in columns.dates)
    return _pit_close_history(
        columns,
        available_at,
        decision_at=decision_at,
        timestamps=None,
    )


def _pit_close_history(
    columns: CloseColumns,
    available_at: tuple[datetime, ...],
    *,
    decision_at: datetime,
    timestamps: tuple[datetime, ...] | None,
) -> CloseHistoryColumns:
    """按 ``available_at <= decision_at`` 前缀切片列式 close 历史(#300)。

    available_at 随 bar 顺序单调非递减(D1 派生自业务日期,非 D1 即排序后的
    timestamp),``bisect_right`` 与逐行过滤保留的集合逐值一致。``timestamps``
    为逐行归一化 timestamp(非 D1 传入;D1 传 None,按切片后末位业务日期还原
    当日 00:00 UTC)。切片后末根 timestamp 必须跟随前缀截断,否则决策时点在
    区间中途时 ``observed_at`` 会指向未来 bar。
    """

    cut = bisect_right(available_at, decision_at)
    if cut == 0:
        last_timestamp: datetime | None = None
    elif timestamps is not None:
        last_timestamp = timestamps[cut - 1]
    else:
        last_timestamp = datetime.combine(
            columns.dates[cut - 1], time.min, tzinfo=UTC
        )
    return CloseHistoryColumns(
        dates=columns.dates[:cut],
        available_at=available_at[:cut],
        closes=columns.closes[:cut],
        last_timestamp=last_timestamp,
        opens=None if columns.opens is None else columns.opens[:cut],
    )


@runtime_checkable
class ResearchDataReleaseSource(Protocol):
    """按数据集类型批量读取研究数据记录的注入点(发布冻结输入)。"""

    async def daily_metrics(
        self,
        *,
        symbols: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> dict[str, list[DailySecurityMetrics]]:
        """返回 {symbol: [PIT 时点化的每日指标记录]},按 available_at 升序。"""
        ...

    async def financial_indicators(
        self,
        *,
        symbols: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> dict[str, list[FinancialIndicator]]:
        """返回 {symbol: [PIT 时点化的财务公告修订]},按 available_at 升序。"""
        ...

    async def income_statements(
        self,
        *,
        symbols: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> dict[str, list[IncomeStatement]]:
        """返回 {symbol: [PIT 时点化的利润表修订]}(#397),按 available_at 升序。"""
        ...

    async def balance_sheets(
        self,
        *,
        symbols: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> dict[str, list[BalanceSheet]]:
        """返回 {symbol: [PIT 时点化的资产负债表修订]}(#397),按 available_at 升序。"""
        ...

    async def cashflow_statements(
        self,
        *,
        symbols: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> dict[str, list[CashflowStatement]]:
        """返回 {symbol: [PIT 时点化的现金流量表修订]}(#397),按 available_at 升序。"""
        ...

    async def dividends(
        self,
        *,
        symbols: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> dict[str, list[DividendRecord]]:
        """返回 {symbol: [PIT 时点化的分红送股进展]}(#397),按 available_at 升序。"""
        ...


@runtime_checkable
class IndustryMembershipReleaseSource(Protocol):
    async def industry_memberships(
        self, *, symbols: Sequence[str], start_date: date, end_date: date,
    ) -> dict[str, list[IndustryMembership]]:
        """返回与冻结窗相交的原始行业有效区间并保留来源可见时间。"""
        ...


class FrozenDatasetReleaseBuilder:
    """把可变 Parquet 缓存原子冻结为不可变研究发布。"""

    def __init__(
        self,
        *,
        cache_dir: str | Path,
        release_root: str | Path,
        max_concurrency: int = 8,
        research_source: ResearchDataReleaseSource | None = None,
        bars_compression: Literal["snappy", "zstd"] = "snappy",
    ) -> None:
        self._cache_dir = Path(cache_dir).resolve()
        self._release_root = Path(release_root).resolve()
        self._release_root.mkdir(parents=True, exist_ok=True)
        if max_concurrency < 1:
            raise ValueError("max_concurrency 必须 >= 1")
        self._max_concurrency = max_concurrency
        self._research_source = research_source
        self._bars_compression = bars_compression

    @property
    def research_source(self) -> ResearchDataReleaseSource | None:
        """研究数据发布注入点(bars 发布为 None)。"""

        return self._research_source

    async def publish(
        self,
        spec: DatasetReleaseSpec,
        instruments: list[ReleaseInstrumentSpec],
        *,
        previous_release: ResearchDatasetRelease | None = None,
    ) -> ResearchDatasetRelease:
        """冻结并发布;失败不会覆盖已有发布或留下可读的半成品。"""

        # issue #396:发布覆盖率审计消费交易日历,DB 优先(缺失回源 akshare
        # 并回写 trade_cal);预热失败不阻断 —— 审计内的同步读取回退原路径。
        from finboard_data.trading_calendar import ensure_calendar_loaded

        await ensure_calendar_loaded()
        _validate_schema_compatibility(previous_release, spec)
        if not instruments:
            raise DatasetReleaseQualityError("发布标的不能为空")
        if spec.dataset_kind in EXECUTION_INPUT_KINDS:
            raise DatasetReleaseQualityError("执行数据集请使用经过校验的冻结发布包导入")
        codes = [item.code for item in instruments]
        if len(codes) != len(set(codes)):
            raise DatasetReleaseQualityError("发布标的代码重复")
        if spec.dataset_kind is ReleaseDatasetKind.CONVERTIBLE_METRICS:
            # issue #265:转债派生指标从日线缓存派生,必须日线口径;
            # adjustment 作为缓存读取键与发布声明保持一致。
            if spec.period is not BarPeriod.D1:
                raise DatasetReleaseQualityError(
                    "convertible_metrics 发布仅支持日线 period"
                )
        elif spec.dataset_kind is not ReleaseDatasetKind.BARS:
            if self._research_source is None:
                raise DatasetReleaseQualityError(
                    f"{spec.dataset_kind.value} 发布缺少研究数据源注入"
                )
            if spec.adjustment != "none" and spec.period is not BarPeriod.D1:
                raise DatasetReleaseQualityError(
                    "研究数据发布不支持 period/adjustment(非行情数据集)"
                )

        final_dir = self._release_root / spec.release_id
        if final_dir.exists():
            existing = await asyncio.to_thread(verify_dataset_release, final_dir)
            _assert_same_release_identity(existing, spec, instruments)
            return existing

        staging = Path(
            tempfile.mkdtemp(
                prefix=f".{spec.release_id}-",
                dir=self._release_root,
            )
        )
        try:
            target_cache = ParquetCache(
                staging / "bars",
                max_io_concurrency=self._max_concurrency,
                write_compression=self._bars_compression,
            )
            source_cache = ParquetCache(
                self._cache_dir,
                max_io_concurrency=self._max_concurrency,
            )
            semaphore = asyncio.Semaphore(self._max_concurrency)

            async def _freeze_one(instrument: ReleaseInstrumentSpec) -> ReleasedInstrument:
                async with semaphore:
                    if spec.dataset_kind is ReleaseDatasetKind.BARS:
                        return await self._freeze_bars_instrument(
                            spec=spec,
                            instrument=instrument,
                            staging=staging,
                            target_cache=target_cache,
                            source_cache=source_cache,
                        )
                    if spec.dataset_kind is ReleaseDatasetKind.CONVERTIBLE_METRICS:
                        return await self._freeze_convertible_metrics_instrument(
                            spec=spec,
                            instrument=instrument,
                            staging=staging,
                            source_cache=source_cache,
                        )
                    return await self._freeze_research_instrument(
                        spec=spec,
                        instrument=instrument,
                        staging=staging,
                    )

            # 按代码排序保证输入顺序确定;并行执行后再次排序保证 manifest 稳定。
            sorted_instruments = sorted(instruments, key=lambda item: item.code)
            freeze_tasks = [
                asyncio.ensure_future(_freeze_one(item)) for item in sorted_instruments
            ]
            try:
                released_unordered = await asyncio.gather(*freeze_tasks)
            except BaseException as first_error:
                # gather 传播首个异常即返回但不取消兄弟任务:仍有一位冻结任务
                # 在写暂存区。失败清理(rmtree)必须等它们落地,否则与 writer
                # 赛跑会在 release_root 留下残缺 staging 目录(Linux CI 上
                # test_failed_release_preserves_previous_and_cleans_staging 的
                # 间歇失败根因)。
                outcomes = await asyncio.gather(*freeze_tasks, return_exceptions=True)
                # issue #345:缓存工件门(source_artifact_missing /
                # source_read_failed)聚合报告全部缺失标的,不再「修一个换
                # 一个」;其余冻结错误保持首个异常原样上抛。
                to_raise = _aggregate_cache_gate_errors(first_error, outcomes)
                if to_raise is first_error:
                    raise
                raise to_raise from first_error
            released = sorted(released_unordered, key=lambda item: item.code)

            capabilities = _build_capabilities(released, spec.required_capabilities)
            missing_required = [
                capability
                for capability in capabilities
                if capability.key in spec.required_capabilities and not capability.ready
            ]
            release_coverage = sum(
                (item.coverage_pct for item in released),
                start=Decimal("0"),
            ) / Decimal(len(released))
            not_ready = [item for item in released if not item.ready]
            release_sources = sorted({source for item in released for source in item.sources})
            if spec.source == "mixed" and len(release_sources) < 2:
                raise DatasetReleaseQualityError(
                    "mixed_source_requires_multiple_sources:"
                    f"actual={','.join(release_sources) or 'unknown'}"
                )
            if missing_required or not_ready or release_coverage < spec.minimum_release_coverage:
                reasons = [
                    *(
                        f"capability:{item.key}:{','.join(item.missing_requirements)}"
                        for item in missing_required
                    ),
                    *(f"instrument:{item.code}:{','.join(item.issues)}" for item in not_ready),
                ]
                if release_coverage < spec.minimum_release_coverage:
                    reasons.append(
                        f"release_coverage:{release_coverage}<{spec.minimum_release_coverage}"
                    )
                raise DatasetReleaseQualityError("; ".join(reasons))

            warnings = [f"{item.code}:{','.join(item.issues)}" for item in released if item.issues]
            quality_status = (
                DatasetQualityStatus.WARNINGS if warnings else DatasetQualityStatus.PASSED
            )
            published_at = datetime.now(UTC)
            release = ResearchDatasetRelease(
                release_id=spec.release_id,
                dataset_name=spec.dataset_name,
                source=spec.source,
                version=spec.version,
                schema_version=spec.schema_version,
                start_date=spec.start_date,
                end_date=spec.end_date,
                period=spec.period,
                adjustment=spec.adjustment,
                fields=spec.fields,
                availability_rules=spec.availability_rules,
                dataset_kind=spec.dataset_kind,
                code_version=spec.code_version,
                published_at=published_at,
                instruments=tuple(released),
                capabilities=tuple(capabilities),
                quality_status=quality_status,
                quality_report={
                    "source": spec.source,
                    "dataset_kind": spec.dataset_kind.value,
                    "period": spec.period.value,
                    "adjustment": spec.adjustment,
                    "fields": list(spec.fields),
                    "required_capabilities": list(spec.required_capabilities),
                    "minimum_symbol_coverage": str(spec.minimum_symbol_coverage),
                    "minimum_release_coverage": str(spec.minimum_release_coverage),
                    "release_coverage": str(release_coverage),
                    "coverage": _coverage_summary(released),
                    "source_policy": "mixed" if spec.source == "mixed" else "single",
                    "sources": release_sources,
                    "source_symbol_counts": dict(
                        sorted(
                            Counter(source for item in released for source in item.sources).items()
                        )
                    ),
                    "source_by_instrument": {item.code: list(item.sources) for item in released},
                    "instrument_metadata": {
                        "total": len(released),
                        # 缺失字段统计(issue #185):让 list_date/industry 缺失可见。
                        "missing_list_date": sum(
                            1 for item in released if item.list_date is None
                        ),
                        "missing_industry": sum(
                            1 for item in released if item.industry is None
                        ),
                        # #251:delist_date 缺失与名称历史覆盖同样可见。
                        "missing_delist_date": sum(
                            1 for item in released if item.delist_date is None
                        ),
                        "with_name_history": sum(
                            1 for item in released if item.name_history
                        ),
                        "name_history_coverage": (
                            f"{sum(1 for item in released if item.name_history) / len(released):.4f}"
                            if released
                            else "0.0000"
                        ),
                    },
                    # issue #265:转债标的与关键字段完整度(条款快照/评级/事件)。
                    # 含转债标的时才出现该块;缺失可见而非静默(#251 风格)。
                    **(
                        {
                            "convertible_instruments": {
                                "total": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.CONVERTIBLE
                                ),
                                "with_metadata": sum(
                                    1
                                    for item in released
                                    if item.convertible is not None
                                ),
                                "missing_maturity_date": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.CONVERTIBLE
                                    and (
                                        item.convertible is None
                                        or item.convertible.maturity_date is None
                                    )
                                ),
                                "missing_rating": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.CONVERTIBLE
                                    and (
                                        item.convertible is None
                                        or item.convertible.rating is None
                                    )
                                ),
                                "with_lifecycle_events": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.CONVERTIBLE
                                    and item.lifecycle_events
                                ),
                            }
                        }
                        if any(
                            item.instrument_type is InstrumentType.CONVERTIBLE
                            for item in released
                        )
                        else {}
                    ),
                    # issue #267:期货主连标的可见性块。主连无 list_date /
                    # 换月事件的正式上游(新浪主连是连续序列),缺失按
                    # 「可见而非静默」落统计,不设硬门(事件硬门降级,
                    # dataset_release_repo._futures_main_candidate)。
                    **(
                        {
                            "futures_instruments": {
                                "total": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.FUTURES
                                ),
                                # v1 唯一入缓存的期货形态是主连(continuous),
                                # 值恒等于 total;显式落键是为了 manifest
                                # 语义自描述(主连 ≠ 可成交合约)。
                                "continuous": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.FUTURES
                                ),
                                "missing_list_date": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.FUTURES
                                    and item.list_date is None
                                ),
                                "with_lifecycle_events": sum(
                                    1
                                    for item in released
                                    if item.instrument_type is InstrumentType.FUTURES
                                    and item.lifecycle_events
                                ),
                            }
                        }
                        if any(item.instrument_type is InstrumentType.FUTURES for item in released)
                        else {}
                    ),
                    "warnings": warnings,
                },
                known_limitations=spec.known_limitations,
                storage_uri=spec.release_id,
                # issue #253:按 kind 冻结本发布可派生的特征名进 manifest
                # (bars 为空,序列化时省略,checksum 不变)。
                derived_features=tuple(
                    sorted(research_release_derived_features((spec.dataset_kind,)))
                ),
            )
            checksum = _release_checksum(release)
            release = replace(release, release_checksum=checksum)
            await asyncio.to_thread(_write_manifest, staging, release)

            winner = await self._atomically_publish(spec, instruments, staging, final_dir)
            return release if winner is None else winner
        except Exception:
            await asyncio.to_thread(shutil.rmtree, staging, True)
            raise

    async def _atomically_publish(
        self,
        spec: DatasetReleaseSpec,
        instruments: Sequence[ReleaseInstrumentSpec],
        staging: Path,
        final_dir: Path,
    ) -> ResearchDatasetRelease | None:
        """发布本次 staging, 或复用并发发布成功的磁盘结果。

        Windows 上杀软 / 目录同步可能瞬时锁定刚写入的目录树,导致
        ``os.replace`` 抛 PermissionError(WinError 5,与 POSIX rename 语义
        不同);做有界退避重试,仍失败则原样抛出。最终目录若在等待期间出现
        (并发发布完成),按「已存在」语义校验并返回实际发布。
        """
        for attempt in range(4):
            if await asyncio.to_thread(final_dir.exists):
                break
            try:
                # 最终目录不存在时 rename 在同一文件系统内为原子操作。
                await asyncio.to_thread(staging.replace, final_dir)
                return None
            except OSError as exc:
                can_be_existing = isinstance(exc, PermissionError) or exc.errno in {
                    errno.EEXIST,
                    errno.ENOTEMPTY,
                }
                if can_be_existing and await asyncio.to_thread(final_dir.exists):
                    break
                if not isinstance(exc, PermissionError) or attempt == 3:
                    raise
                await asyncio.sleep(0.05 * (attempt + 1))
        existing = await asyncio.to_thread(verify_dataset_release, final_dir)
        _assert_same_release_identity(existing, spec, instruments)
        for attempt in range(4):
            try:
                await asyncio.to_thread(shutil.rmtree, staging)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                await asyncio.sleep(0.05 * (attempt + 1))
        return existing

    async def _freeze_research_instrument(
        self,
        *,
        spec: DatasetReleaseSpec,
        instrument: ReleaseInstrumentSpec,
        staging: Path,
    ) -> ReleasedInstrument:
        """从注入的研究数据源冻结非 bars 数据集(daily_metrics / financial_indicators)。"""

        kinds_dir = staging / spec.dataset_kind.value
        kinds_dir.mkdir(parents=True, exist_ok=True)
        records = await self._load_research_records(spec, instrument)
        if not records:
            raise DatasetReleaseQualityError(
                f"{instrument.code}:no_{spec.dataset_kind.value}_records_in_release_range"
            )
        audit = _audit_research_records(
            records,
            instrument=instrument,
            spec=spec,
        )
        artifact_path = f"{spec.dataset_kind.value}/{instrument.code}.parquet"
        artifact = kinds_dir / f"{instrument.code}.parquet"
        await asyncio.to_thread(
            _write_research_records,
            artifact,
            records,
            fields=spec.fields,
            dataset_kind=spec.dataset_kind,
        )
        checksum = await asyncio.to_thread(_sha256_file, artifact)
        # 研究数据 quality:`all_null_fields` 与逐标的 coverage 缺口都只是可见
        # warning——财务指标字段稀疏是常态;issue #212 全市场实测 5534 只中
        # 1421 只跨度口径 coverage<0.98(停牌日 daily_basic 无截面是 A 股常态,
        # 研究数据无停复牌事件表可查,不像 bars 路径有停牌感知),逐标的硬门
        # 会让任何真实全市场研究发布不可发布。ready 只由元数据完整决定;
        # 发布级平均覆盖率 minimum_release_coverage 仍是硬门。与 bars 的
        # quality_status=WARNINGS 语义一致——缺失可见而非静默。
        ready = instrument.metadata_complete
        issues = list(audit.issues)
        if audit.coverage_pct < spec.minimum_symbol_coverage:
            issues.append(
                f"coverage:{audit.coverage_pct}<{spec.minimum_symbol_coverage}"
            )
        if not instrument.metadata_complete:
            issues.append("metadata_incomplete")
        return ReleasedInstrument(
            code=instrument.code,
            name=instrument.name,
            market=instrument.market,
            instrument_type=instrument.instrument_type,
            asset_class=instrument.asset_class,
            available_at=instrument.available_at,
            execution=instrument.execution,
            artifact_path=artifact_path,
            artifact_checksum=checksum,
            artifact_size=artifact.stat().st_size,
            row_count=audit.record_count,
            start_date=audit.start_date,
            end_date=audit.end_date,
            expected_sessions=audit.expected_sessions,
            missing_sessions=audit.missing_sessions,
            suspended_sessions=0,
            anomaly_count=0,
            coverage_pct=audit.coverage_pct,
            category=audit.category,
            ready=ready,
            issues=tuple(issues),
            sources=tuple(
                sorted({str(_research_record_value(record, "source")) for record in records})
            ),
            exchange=instrument.exchange,
            listing_board=instrument.listing_board,
            currency=instrument.currency,
            etf_category=instrument.etf_category,
            convertible=instrument.convertible,
            list_date=instrument.list_date,
            delist_date=instrument.delist_date,
            industry=instrument.industry,
            status=instrument.status,
            metadata_complete=instrument.metadata_complete,
            lifecycle_events=instrument.lifecycle_events,
            present_event_types=instrument.present_event_types,
            required_event_types=instrument.required_event_types,
            name_history=instrument.name_history,
        )

    async def _load_research_records(
        self,
        spec: DatasetReleaseSpec,
        instrument: ReleaseInstrumentSpec,
    ) -> list[object]:
        """按 dataset_kind 从注入源加载一条标的的全部研究记录。"""
        assert self._research_source is not None
        if spec.dataset_kind is ReleaseDatasetKind.DAILY_METRICS:
            daily_records = await self._research_source.daily_metrics(
                symbols=[instrument.code],
                start_date=spec.start_date,
                end_date=spec.end_date,
            )
            return sorted(daily_records[instrument.code], key=_research_record_available_at)
        if spec.dataset_kind is ReleaseDatasetKind.FINANCIAL_INDICATORS:
            indicator_records = await self._research_source.financial_indicators(
                symbols=[instrument.code],
                start_date=spec.start_date,
                end_date=spec.end_date,
            )
            return sorted(
                indicator_records[instrument.code],
                key=_research_record_available_at,
            )
        if spec.dataset_kind is ReleaseDatasetKind.INCOME_STATEMENTS:
            income_records = await self._research_source.income_statements(
                symbols=[instrument.code],
                start_date=spec.start_date,
                end_date=spec.end_date,
            )
            return sorted(
                income_records[instrument.code], key=_research_record_available_at
            )
        if spec.dataset_kind is ReleaseDatasetKind.BALANCE_SHEETS:
            balance_records = await self._research_source.balance_sheets(
                symbols=[instrument.code],
                start_date=spec.start_date,
                end_date=spec.end_date,
            )
            return sorted(
                balance_records[instrument.code], key=_research_record_available_at
            )
        if spec.dataset_kind is ReleaseDatasetKind.CASHFLOW_STATEMENTS:
            cashflow_records = await self._research_source.cashflow_statements(
                symbols=[instrument.code],
                start_date=spec.start_date,
                end_date=spec.end_date,
            )
            return sorted(
                cashflow_records[instrument.code], key=_research_record_available_at
            )
        if spec.dataset_kind is ReleaseDatasetKind.DIVIDENDS:
            dividend_records = await self._research_source.dividends(
                symbols=[instrument.code],
                start_date=spec.start_date,
                end_date=spec.end_date,
            )
            return sorted(
                dividend_records[instrument.code], key=_research_record_available_at
            )
        if spec.dataset_kind is ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS:
            if not isinstance(self._research_source, IndustryMembershipReleaseSource):
                raise DatasetReleaseQualityError("industry_membership_source_unavailable")
            industry_records = await self._research_source.industry_memberships(
                symbols=[instrument.code], start_date=spec.start_date, end_date=spec.end_date,
            )
            return sorted(industry_records.get(instrument.code, ()), key=lambda row: (
                row.available_at, row.effective_from, row.taxonomy, row.level3_code,
                row.effective_to or date.max, row.observed_at,
            ))
        raise DatasetReleaseQualityError(f"不支持的发布数据集类型: {spec.dataset_kind}")

    async def _freeze_convertible_metrics_instrument(
        self,
        *,
        spec: DatasetReleaseSpec,
        instrument: ReleaseInstrumentSpec,
        staging: Path,
        source_cache: ParquetCache,
    ) -> ReleasedInstrument:
        """转债派生指标冻结:转债 bars x 冻结转股价 x 正股 bars → 带日期观测(#265)。

        与 research 类发布不同,输入是**本地缓存 bars**(与 bars 主发布同源
        同缓存)而不是 research_* 表;转股价来自随 manifest 冻结的
        :class:`ConvertibleReleaseMetadata`(cb_basic 快照,下修史不在覆盖
        范围,语义见类注释)。整期无正股收盘时 fail-visible 拒绝发布。
        """
        if instrument.instrument_type is not InstrumentType.CONVERTIBLE:
            raise DatasetReleaseQualityError(
                f"{instrument.code}:convertible_metrics 只接受可转债标的"
            )
        if instrument.market is not Market.A_SHARE:
            raise DatasetReleaseQualityError(
                f"{instrument.code}:convertible_metrics 仅支持 A 股转债(日线 available_at 规则)"
            )
        meta = instrument.convertible
        if meta is None:
            raise DatasetReleaseQualityError(
                f"{instrument.code}:convertible_metadata_missing(先执行 dataset_sync "
                "convertible_profiles 回填条款元数据)"
            )

        async def _read_close_by_date(code: str) -> dict[date, tuple[Decimal, str]]:
            symbol = Symbol(code=code, market=instrument.market)
            bars = await source_cache.read(symbol, spec.period, spec.adjustment)
            return {
                bar.timestamp.date(): (bar.close, bar.source or spec.source)
                for bar in bars
                if spec.start_date <= bar.timestamp.date() <= spec.end_date
            }

        bond_closes = await _read_close_by_date(instrument.code)
        if not bond_closes:
            raise DatasetReleaseQualityError(f"{instrument.code}:no_bars_in_release_range")
        known_sources = {source for _, source in bond_closes.values() if source}
        if not known_sources:
            raise DatasetReleaseQualityError(f"{instrument.code}:source_metadata_missing")
        if spec.source != "mixed" and known_sources != {spec.source}:
            raise DatasetReleaseQualityError(
                f"{instrument.code}:source_mismatch:"
                f"cache={','.join(sorted(known_sources))},release={spec.source}"
            )
        underlying_closes = await _read_close_by_date(meta.underlying_stock_code)

        kinds_dir = staging / spec.dataset_kind.value
        kinds_dir.mkdir(parents=True, exist_ok=True)
        records: list[ConvertibleDailyMetric] = []
        premium_missing_days = 0
        for day in sorted(bond_closes):
            close, bond_source = bond_closes[day]
            underlying_close = underlying_closes.get(day)
            value: Decimal | None = None
            premium: Decimal | None = None
            if underlying_close is not None:
                value = conversion_value(meta.conversion_price, underlying_close[0])
                premium = conversion_premium_rate(close, value)
            else:
                premium_missing_days += 1
            records.append(
                ConvertibleDailyMetric(
                    symbol=instrument.code,
                    trade_date=day,
                    close=close,
                    conversion_price=meta.conversion_price,
                    conversion_value=value,
                    conversion_premium=premium,
                    underlying_symbol=meta.underlying_stock_code,
                    underlying_close=underlying_close[0] if underlying_close else None,
                    source=bond_source,
                    observed_at=meta.observed_at,
                    available_at=datetime.combine(
                        day, time(15, 30), tzinfo=ZoneInfo("Asia/Shanghai")
                    ).astimezone(UTC),
                )
            )
        if premium_missing_days == len(records):
            raise DatasetReleaseQualityError(
                f"{instrument.code}:no_underlying_close_for_premium"
                f"(正股 {meta.underlying_stock_code} 在发布区间无同日收盘,拒绝空观测发布)"
            )

        audit = _audit_research_records(
            records,
            instrument=instrument,
            spec=spec,
        )
        artifact_path = f"{spec.dataset_kind.value}/{instrument.code}.parquet"
        artifact = kinds_dir / f"{instrument.code}.parquet"
        await asyncio.to_thread(
            _write_research_records,
            artifact,
            records,
            fields=spec.fields,
            dataset_kind=spec.dataset_kind,
        )
        checksum = await asyncio.to_thread(_sha256_file, artifact)
        ready = instrument.metadata_complete
        issues = list(audit.issues)
        if premium_missing_days:
            # 缺正股同日收盘(停牌/未上市)的天数逐日可见,不静默。
            issues.append(f"premium_missing_days:{premium_missing_days}")
        if audit.coverage_pct < spec.minimum_symbol_coverage:
            issues.append(
                f"coverage:{audit.coverage_pct}<{spec.minimum_symbol_coverage}"
            )
        if not instrument.metadata_complete:
            issues.append("metadata_incomplete")
        return ReleasedInstrument(
            code=instrument.code,
            name=instrument.name,
            market=instrument.market,
            instrument_type=instrument.instrument_type,
            asset_class=instrument.asset_class,
            available_at=instrument.available_at,
            execution=instrument.execution,
            artifact_path=artifact_path,
            artifact_checksum=checksum,
            artifact_size=artifact.stat().st_size,
            row_count=audit.record_count,
            start_date=audit.start_date,
            end_date=audit.end_date,
            expected_sessions=audit.expected_sessions,
            missing_sessions=audit.missing_sessions,
            suspended_sessions=0,
            anomaly_count=0,
            coverage_pct=audit.coverage_pct,
            category=audit.category,
            ready=ready,
            issues=tuple(issues),
            sources=tuple(sorted(known_sources)),
            exchange=instrument.exchange,
            listing_board=instrument.listing_board,
            currency=instrument.currency,
            etf_category=instrument.etf_category,
            convertible=meta,
            list_date=instrument.list_date,
            delist_date=instrument.delist_date,
            industry=instrument.industry,
            status=instrument.status,
            metadata_complete=instrument.metadata_complete,
            lifecycle_events=instrument.lifecycle_events,
            present_event_types=instrument.present_event_types,
            required_event_types=instrument.required_event_types,
            name_history=instrument.name_history,
        )

    async def _freeze_bars_instrument(
            self,
            *,
            spec: DatasetReleaseSpec,
            instrument: ReleaseInstrumentSpec,
            staging: Path,
            target_cache: ParquetCache,
            source_cache: ParquetCache,
        ) -> ReleasedInstrument:
            source_path = _cache_path(
                self._cache_dir,
                instrument.code,
                spec.period,
                spec.adjustment,
            )
            if not source_path.exists() or source_path.is_symlink():
                raise _FreezeCacheGateError(f"{instrument.code}:source_artifact_missing")
            before = source_path.stat()
            try:
                bars = await source_cache.read(
                    Symbol(code=instrument.code, market=instrument.market),
                    spec.period,
                    spec.adjustment,
                )
            except Exception as exc:
                raise _FreezeCacheGateError(
                    f"{instrument.code}:source_read_failed:{type(exc).__name__}"
                ) from exc
            # 读取缓存元数据(包含已查询过的合法无 Bar 区间,如停牌/上市前)。
            # 与批量拉取的日期命中逻辑一致(issue #99):只要某交易日落在
            # covered_ranges 或 Bar 首尾区间内,就算"已成功查询过",不重复
            # 请求也不在发布审计中计为 missing。
            try:
                metadata = await source_cache.metadata_for(
                    Symbol(code=instrument.code, market=instrument.market),
                    spec.period,
                    spec.adjustment,
                )
            except Exception as exc:
                raise DatasetReleaseQualityError(
                    f"{instrument.code}:source_metadata_failed:{type(exc).__name__}"
                ) from exc
            after = source_path.stat()
            if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                raise DatasetReleaseQualityError(f"{instrument.code}:source_changed_during_release")
            frozen_bars = [
                bar for bar in bars if spec.start_date <= bar.timestamp.date() <= spec.end_date
            ]
            if not frozen_bars:
                raise DatasetReleaseQualityError(f"{instrument.code}:no_bars_in_release_range")
            known_sources = {bar.source for bar in frozen_bars if bar.source}
            if not known_sources:
                raise DatasetReleaseQualityError(f"{instrument.code}:source_metadata_missing")
            if spec.source != "mixed" and known_sources != {spec.source}:
                raise DatasetReleaseQualityError(
                    f"{instrument.code}:source_mismatch:"
                    f"cache={','.join(sorted(known_sources))},release={spec.source}"
                )
            audit = _audit_bars(
                frozen_bars,
                instrument=instrument,
                spec=spec,
                metadata=metadata,
            )
            total_bars = len(frozen_bars)
            anomaly_ratio = (
                Decimal(audit.anomaly_count) / Decimal(total_bars) if total_bars > 0 else Decimal("1")
            )
            # issue #386:ready 门 = OHLCV 异常率 + 重复(与
            # BarQualityChecker.passed 同语义)+ 覆盖率 + 元数据 + 事件;
            # pre_list/post_delist bars 是主数据与代码迁移史的口径冲突,
            # 只进 issues/quality_report 可见,不再阻断。
            ready = (
                anomaly_ratio <= spec.max_anomaly_ratio
                and audit.duplicate_count == 0
                and audit.coverage_pct >= spec.minimum_symbol_coverage
                and instrument.metadata_complete
                and set(instrument.required_event_types).issubset(instrument.present_event_types)
            )
            issues = list(audit.issues)
            if anomaly_ratio > spec.max_anomaly_ratio:
                issues.append(f"anomaly_ratio:{anomaly_ratio:.4f}>{spec.max_anomaly_ratio}")
            if audit.duplicate_count:
                issues.append(f"duplicate_bars:{audit.duplicate_count}")
            if not instrument.metadata_complete:
                issues.append("metadata_incomplete")
            missing_events = sorted(
                set(instrument.required_event_types) - set(instrument.present_event_types)
            )
            if missing_events:
                issues.append(f"missing_events:{','.join(missing_events)}")
            if audit.coverage_pct < spec.minimum_symbol_coverage:
                issues.append(f"coverage:{audit.coverage_pct}<{spec.minimum_symbol_coverage}")

            await target_cache.write(
                Symbol(code=instrument.code, market=instrument.market),
                spec.period,
                spec.adjustment,
                frozen_bars,
            )
            artifact = _cache_path(
                staging / "bars",
                instrument.code,
                spec.period,
                spec.adjustment,
            )
            checksum = await asyncio.to_thread(_sha256_file, artifact)
            relative = artifact.relative_to(staging).as_posix()
            return ReleasedInstrument(
                code=instrument.code,
                name=instrument.name,
                market=instrument.market,
                instrument_type=instrument.instrument_type,
                asset_class=instrument.asset_class,
                available_at=instrument.available_at,
                execution=instrument.execution,
                artifact_path=relative,
                artifact_checksum=checksum,
                artifact_size=artifact.stat().st_size,
                row_count=len(frozen_bars),
                start_date=audit.start_date,
                end_date=audit.end_date,
                expected_sessions=audit.expected_sessions,
                missing_sessions=audit.missing_sessions,
                suspended_sessions=audit.suspended_sessions,
                anomaly_count=audit.anomaly_count,
                duplicate_count=audit.duplicate_count,
                pre_list_bars=audit.pre_list_bars,
                post_delist_bars=audit.post_delist_bars,
                coverage_pct=audit.coverage_pct,
                category=audit.category,
                ready=ready,
                issues=tuple(issues),
                sources=tuple(sorted(known_sources)),
                exchange=instrument.exchange,
                listing_board=instrument.listing_board,
                currency=instrument.currency,
                etf_category=instrument.etf_category,
                convertible=instrument.convertible,
                list_date=instrument.list_date,
                delist_date=instrument.delist_date,
                industry=instrument.industry,
                status=instrument.status,
                metadata_complete=instrument.metadata_complete,
                lifecycle_events=instrument.lifecycle_events,
                present_event_types=instrument.present_event_types,
                required_event_types=instrument.required_event_types,
                name_history=instrument.name_history,
                index_return_basis=_index_return_basis(instrument),
            )


@dataclass(frozen=True, slots=True)
class ConvertibleDailyMetric:
    """单只可转债某日的派生指标观测(issue #265)。

    观测语义(诚实边界):``conversion_price`` 是 cb_basic **快照**转股价
    (下修史不在覆盖范围),``underlying_close`` 是同日正股收盘,
    ``conversion_premium`` = close / conversion_value - 1。
    ``available_at`` 与日线一致(T 日 15:30 上海);``observed_at`` 沿用
    转债条款快照的摄取时间。这是「带日期冻结观测」,不是全历史 PIT。
    """

    symbol: str
    trade_date: date
    close: Decimal | None
    conversion_price: Decimal | None
    conversion_value: Decimal | None
    conversion_premium: Decimal | None
    underlying_symbol: str | None
    underlying_close: Decimal | None
    source: str
    observed_at: datetime
    available_at: datetime


def conversion_value(conversion_price: Decimal, underlying_close: Decimal) -> Decimal:
    """转股价值 = 100 / 转股价 x 正股收盘(每张转债转股后的市值)。"""
    if conversion_price <= 0:
        raise ValueError("conversion_price 必须为正")
    return Decimal("100") / conversion_price * underlying_close


def conversion_premium_rate(
    close: Decimal,
    value: Decimal,
) -> Decimal:
    """转股溢价率 = 转债收盘 / 转股价值 - 1(小数;2.5% 表示为 0.025)。"""
    if value <= 0:
        raise ValueError("conversion_value 必须为正")
    return close / value - Decimal("1")


def _audit_research_records(
    records: Sequence[object],
    *,
    instrument: ReleaseInstrumentSpec,
    spec: DatasetReleaseSpec,
) -> _ResearchAudit:
    """对研究数据记录做覆盖审计与缺失字段统计。"""
    available_at_values = [
        _research_record_value(item, "available_at") for item in records
    ]
    dates = [
        (
            value.date()
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value)).date()
        )
        for value in available_at_values
    ]
    start_date = min(dates)
    end_date = max(dates)
    effective_list = instrument.list_date or start_date
    effective_delist = instrument.delist_date or end_date

    ambiguous = 0
    if spec.dataset_kind is ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS:
        expected_dates = _trading_days(
            max(spec.start_date, instrument.list_date or spec.start_date),
            min(spec.end_date, instrument.delist_date or spec.end_date),
        )
        memberships = [cast(IndustryMembership, item) for item in records]
        mapped_dates = []
        for day in expected_dates:
            deadline = d1_available_at(instrument.market, day)
            assignments: dict[str, set[str]] = defaultdict(set)
            for item in _industry_memberships_as_of(memberships, day, deadline):
                assignments[item.taxonomy].add(item.level1_code)
            conflict = any(len(groups) > 1 for groups in assignments.values())
            if assignments and not conflict:
                mapped_dates.append(day)
            ambiguous += conflict
        if mapped_dates:
            start_date, end_date = min(mapped_dates), max(mapped_dates)
        expected_sessions = len(expected_dates)
        missing_sessions = expected_sessions - len(mapped_dates)
        coverage = Decimal(len(mapped_dates)) / Decimal(expected_sessions) if expected_sessions else Decimal("0")
        category = "full" if not missing_sessions else "gaps"
    elif spec.dataset_kind is ReleaseDatasetKind.DAILY_METRICS:
        expected_dates = _trading_days(
            max(spec.start_date, effective_list),
            min(spec.end_date, effective_delist),
        )
        covered_dates = {
            _research_record_date(item, "trade_date") for item in records
        }
        expected_sessions = len(expected_dates)
        missing_sessions = len(expected_dates - covered_dates)
        coverage = (
            Decimal(len(expected_dates & covered_dates)) / Decimal(expected_sessions)
            if expected_sessions > 0
            else Decimal("1")
        )
        if instrument.delist_date is not None and instrument.delist_date <= spec.end_date:
            category = "delisted"
        elif instrument.list_date is not None and instrument.list_date > spec.start_date:
            category = "short_history"
        elif missing_sessions:
            category = "gaps"
        else:
            category = "full"
    elif spec.dataset_kind is ReleaseDatasetKind.CONVERTIBLE_METRICS:
        # 与 daily_metrics 同为逐交易日口径(#265);转股溢价率缺失(正股
        # 无同日 bar / 转股价缺失)由字段 null 计数可见,不计缺口。
        expected_dates = _trading_days(
            max(spec.start_date, effective_list),
            min(spec.end_date, effective_delist),
        )
        covered_dates = {
            _research_record_date(item, "trade_date") for item in records
        }
        expected_sessions = len(expected_dates)
        missing_sessions = len(expected_dates - covered_dates)
        coverage = (
            Decimal(len(expected_dates & covered_dates)) / Decimal(expected_sessions)
            if expected_sessions > 0
            else Decimal("1")
        )
        if instrument.delist_date is not None and instrument.delist_date <= spec.end_date:
            category = "delisted"
        elif instrument.list_date is not None and instrument.list_date > spec.start_date:
            category = "short_history"
        elif missing_sessions:
            category = "gaps"
        else:
            category = "full"
    else:
        # financial_indicators:按报告期(quarter)覆盖,不按交易日。
        expected_dates = _quarter_end_dates(
            max(spec.start_date, effective_list),
            min(spec.end_date, effective_delist),
        )
        covered_dates = {
            _research_record_date(item, "report_period") for item in records
        }
        expected_sessions = len(expected_dates)
        missing_sessions = len(expected_dates - covered_dates)
        coverage = (
            Decimal(len(expected_dates & covered_dates)) / Decimal(expected_sessions)
            if expected_sessions > 0
            else Decimal("1")
        )
        category = "full" if not missing_sessions else "gaps"

    field_names = set(spec.fields) - set(RESEARCH_RELEASE_METADATA_FIELDS)
    field_null_counts: dict[str, int] = {}
    for field_name in sorted(field_names):
        field_null_counts[field_name] = sum(
            1
            for item in records
            if _research_record_value(item, field_name) is None
        )
    issues: list[str] = []
    if missing_sessions:
        issues.append(f"missing_sessions:{missing_sessions}")
    if ambiguous:
        issues.append(f"ambiguous_industry_sessions:{ambiguous}")
    stale_fields = [
        field_name
        for field_name, null_count in field_null_counts.items()
        if null_count == len(records)
    ]
    if stale_fields:
        issues.append(f"all_null_fields:{','.join(stale_fields)}")
    return _ResearchAudit(
        start_date=start_date,
        end_date=end_date,
        expected_sessions=expected_sessions,
        missing_sessions=missing_sessions,
        record_count=len(records),
        field_null_counts=field_null_counts,
        coverage_pct=coverage,
        category=category,
        issues=tuple(issues),
    )


def _quarter_end_dates(start: date, end: date) -> set[date]:
    """返回 ``[start, end]`` 内的 A 股季度报告期末日期(3/31 6/30 9/30 12/31)。"""
    result: set[date] = set()
    year, month = start.year, 3
    while True:
        cursor = date(year, month, _QUARTER_END_DAY[month])
        if cursor > end:
            break
        if cursor >= start:
            result.add(cursor)
        month += 3
        if month > 12:
            month = 3
            year += 1
    return result


_QUARTER_END_DAY: dict[int, int] = {3: 31, 6: 30, 9: 30, 12: 31}


def _research_record_date(item: object, field_name: str) -> date:
    """把研究记录中的日期字段规范化为 ``date``。"""
    value = _research_record_value(item, field_name)
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(str(value))


def _research_record_value(item: object, field_name: str) -> object:
    """从研究数据记录读取字段(DailySecurityMetrics/FinancialIndicator 或字典)。"""
    if isinstance(item, dict):
        return item.get(field_name)
    return getattr(item, field_name)


def _research_record_available_at(item: object) -> datetime:
    value = _research_record_value(item, "available_at")
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _research_value_to_scalar(value: object) -> object:
    """把研究字段值转换为 parquet 可写标量(Decimal→float,datetime→iso)。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _write_research_records(
    path: Path,
    records: Sequence[object],
    *,
    fields: tuple[str, ...],
    dataset_kind: ReleaseDatasetKind,
) -> None:
    """把研究数据记录冻结为 parquet(每标的一文件,列=fields 白名单字段)。"""
    import pyarrow as pa
    import pyarrow.parquet as pq

    if dataset_kind is ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS:
        key_field = "effective_from"
    elif dataset_kind in (ReleaseDatasetKind.DAILY_METRICS, ReleaseDatasetKind.CONVERTIBLE_METRICS):
        key_field = "trade_date"
    else:
        key_field = "report_period"
    columns: dict[str, object] = {
        key_field: [_research_record_date(item, key_field) for item in records],
        "available_at": [
            _research_value_to_scalar(_research_record_value(item, "available_at"))
            for item in records
        ],
        "observed_at": [
            _research_value_to_scalar(_research_record_value(item, "observed_at"))
            for item in records
        ],
        "source": [str(_research_record_value(item, "source")) for item in records],
    }
    for field_name in fields:
        if field_name in columns or field_name in RESEARCH_RELEASE_METADATA_FIELDS:
            continue
        columns[field_name] = [
            _research_value_to_scalar(_research_record_value(item, field_name))
            for item in records
        ]
    table = pa.table(columns)
    pq.write_table(table, path)


def _read_research_records(
    path: Path,
    *,
    kind: ReleaseDatasetKind,
) -> list[dict[str, object]]:
    """读回研究数据发布 parquet,还原为记录字典(字段值已规范化)。"""
    import pyarrow.parquet as pq

    table = pq.read_table(path, use_threads=False, pre_buffer=False)
    rows: list[dict[str, object]] = []
    for row in table.to_pylist():
        normalized: dict[str, object] = {}
        for key, value in row.items():
            if value is None:
                normalized[key] = None
            elif isinstance(value, (datetime, date)):
                normalized[key] = value
            else:
                normalized[key] = value
        rows.append(normalized)
    return rows


def _read_financial_table(path: Path, *, expected_checksum: str | None = None) -> pa.Table:
    import pyarrow as pa
    import pyarrow.parquet as pq

    source: Path | pa.BufferReader = path
    if expected_checksum is not None:
        payload = path.read_bytes()
        actual = hashlib.sha256(payload).hexdigest()
        if actual != expected_checksum:
            raise ReleaseIntegrityError(f"发布文件校验和不一致: {path.name}")
        source = pa.BufferReader(payload)
    with pq.ParquetFile(source, pre_buffer=False) as parquet:
        return parquet.read(use_threads=False)


type _FinancialRowKey = tuple[int, datetime, date]


def _financial_row_keys(
    table: pa.Table, *, last_decision_at: datetime | None = None,
) -> list[_FinancialRowKey]:
    keys = [key for key in ("report_period", "announcement_date", "available_at")
            if key in table.column_names]
    rows: list[_FinancialRowKey] = []
    for index, row in enumerate(table.select(keys).to_pylist()):
        available_at = _research_record_available_at(row)
        if last_decision_at is not None and available_at > last_decision_at:
            continue
        period = _coerce_date(row.get("report_period"))
        if period is None or _coerce_date(row.get("announcement_date")) is None:
            raise DatasetReleaseQualityError("研究数据记录缺少公告日或报告期")
        rows.append((index, available_at, period))
    return rows


@dataclass(frozen=True, slots=True)
class _FinancialTimeline:
    instants: tuple[datetime, ...]
    row_indices: tuple[int, ...]

    @property
    def estimated_bytes(self) -> int:
        # 每项含 datetime、固定时区与偏移、行号以及两个元组槽位。
        return 192 * len(self.instants) + 256

    def index_at(self, decision_at: datetime) -> int | None:
        index = bisect_right(self.instants, decision_at) - 1
        return self.row_indices[index] if index >= 0 else None


def _build_financial_timeline(table: pa.Table) -> _FinancialTimeline | None:
    try:
        keys = _financial_row_keys(table)
    except (TypeError, ValueError, DatasetReleaseQualityError):
        # 旧数据只有在可见时才校验报告期、公告日。异常数据保留按查询时点的选择路径。
        return None
    if any(not isinstance(available_at.tzinfo, timezone) for _, available_at, _ in keys):
        return None

    instants: list[datetime] = []
    row_indices: list[int] = []
    first_visible: dict[date, int] = {}
    ordered = sorted(keys, key=lambda row: row[1])
    for instant, rows in groupby(ordered, key=lambda row: row[1]):
        current: dict[date, int] = {}
        for row_index, _, period in rows:
            first_visible[period] = min(row_index, first_visible.get(period, row_index))
            current.setdefault(period, row_index)
        # 同一可见时点跨报告期并列时,旧路径比较报告期在物理文件中的首次可见位置。
        winner = min(current, key=first_visible.__getitem__)
        instants.append(instant)
        row_indices.append(current[winner])
    return _FinancialTimeline(tuple(instants), tuple(row_indices))


type _FinancialTableKey = tuple[Path, str, str, int, int, int]


class _FinancialTableCache:
    """复用已验证的不可变 Arrow 缓冲区。时点选择仍在每次读取时执行。"""

    def __init__(self, *, max_bytes: int, max_entries: int) -> None:
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._size = 0
        self._entries: OrderedDict[_FinancialTableKey, tuple[pa.Table, _FinancialTimeline | None, int]] = OrderedDict()
        self._lock = Lock()
        self._read_locks = tuple(Lock() for _ in range(64))

    def read(
        self, path: Path, *, release_checksum: str, artifact_checksum: str,
    ) -> tuple[pa.Table, _FinancialTimeline | None]:
        stat = path.stat()
        key = (path, release_checksum, artifact_checksum, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        with self._read_locks[hash(key) % len(self._read_locks)]:
            with self._lock:
                cached = self._entries.get(key)
                if cached is not None:
                    self._entries.move_to_end(key)
                    return cached[0], cached[1]
            # SHA 校验与 Parquet 解码消费同一份字节,防止文件在两次读取之间被替换。
            table = _read_financial_table(path, expected_checksum=artifact_checksum)
            timeline = _build_financial_timeline(table)
            size = table.get_total_buffer_size() + (timeline.estimated_bytes if timeline is not None else 0)
            if self._max_entries < 1 or size > self._max_bytes:
                return table, timeline
            with self._lock:
                while len(self._entries) >= self._max_entries or self._size + size > self._max_bytes:
                    _, (_, _, evicted_size) = self._entries.popitem(last=False)
                    self._size -= evicted_size
                self._entries[key] = (table, timeline, size)
                self._size += size
            return table, timeline


# 约可容纳一份全市场财报发布。按 Arrow 缓冲区、时点索引和文件数限制容量。
_FINANCIAL_TABLES = _FinancialTableCache(max_bytes=320 * 1024**2, max_entries=8192)


def _read_latest_financial_indicators(
    path: Path, symbol: str, decision_ats: Sequence[datetime],
    *,
    release_checksum: str | None = None,
    artifact_checksum: str | None = None,
) -> tuple[FinancialIndicator | None, ...]:
    """精确复用同一冻结文件,逐时点保留旧版同日修订选择顺序。"""
    table, timeline = (
        _FINANCIAL_TABLES.read(path, release_checksum=release_checksum, artifact_checksum=artifact_checksum)
        if release_checksum is not None and artifact_checksum is not None
        else (_read_financial_table(path), None)
    )
    last_decision_at = max(decision_ats)
    if timeline is not None:
        indices = [timeline.index_at(decision_at) for decision_at in decision_ats]
    else:
        keys_rows = _financial_row_keys(table, last_decision_at=last_decision_at)
        indices = []
        for decision_at in decision_ats:
            by_period: dict[date, tuple[datetime, int]] = {}
            for index, available_at, period in keys_rows:
                if available_at > decision_at:
                    continue
                previous = by_period.get(period)
                if previous is None or available_at > previous[0]:
                    by_period[period] = (available_at, index)
            latest = max(by_period.values(), key=lambda item: item[0], default=None)
            indices.append(latest[1] if latest is not None else None)
    selected = list(dict.fromkeys(row_index for row_index in indices if row_index is not None))
    if len(selected) > 1:
        rows = table.take(selected).to_pylist()
    elif selected:
        rows = table.slice(selected[0], 1).to_pylist()
    else:
        rows = []
    decoded = {
        row_index: _financial_indicator_from_release_row(row, symbol=symbol)
        for row_index, row in zip(selected, rows, strict=True)
    }
    return tuple(decoded[row_index] if row_index is not None else None for row_index in indices)


#: daily_metrics 发布行中 :func:`_daily_metrics_from_release_row` 消费的
#: float payload 列(逐字段对应;#438 预计算矩阵按此抽取 float64)。
_DAILY_METRICS_FLOAT_PAYLOAD_FIELDS: tuple[str, ...] = (
    "close",
    "turnover_rate",
    "turnover_rate_free",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dividend_yield",
    "dividend_yield_ttm",
    "total_shares",
    "float_shares",
    "free_shares",
    "total_market_cap",
    "circulating_market_cap",
)

#: daily_metrics 发布行中经 ``_coerce_int`` 消费的 int payload 列——
#: ``int(str(value))`` 对 float 输入会变义,预计算须独立 int64 存储(#438)。
_DAILY_METRICS_INT_PAYLOAD_FIELDS: tuple[str, ...] = ("limit_status",)

#: available_at ISO 串是否携带时区偏移(尾缀 Z / ±HH:MM / ±HHMM)。
_AVAILABLE_AT_TZ_SUFFIX = re.compile(r"(?:[Zz]|[+-]\d{2}:?\d{2})$")


def _epoch_micros(value: datetime) -> int:
    """aware/naive datetime → epoch 微秒(整数精确,不经 float timestamp)。"""
    epoch = datetime(1970, 1, 1, tzinfo=UTC) if value.tzinfo else datetime(1970, 1, 1)
    delta = value - epoch
    return delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds


def _available_at_timestamp_column(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """available_at 列整列一次转换为 ``timestamp[us]``(#438 门控原生化)。

    兼容 string(ISO 8601,与对象路径逐行 ``fromisoformat`` 同一解析语义)与
    timestamp 两种物理类型:带时区偏移的值统一 cast 到 UTC——aware datetime
    比较即瞬时比较,逐值等价;naive 列 cast 为 naive timestamp(对 aware
    decision_at 的比较语义由调用方保持)。空值在对象路径是
    ``fromisoformat(str(None))`` 的 ValueError,这里保持 ValueError。
    """
    import pyarrow as pa
    import pyarrow.compute as pc

    if pa.types.is_timestamp(column.type):
        if column.type.unit == "us":
            return column
        return pc.cast(column, pa.timestamp("us", tz=column.type.tz))
    if not (pa.types.is_string(column.type) or pa.types.is_large_string(column.type)):
        raise ValueError(f"available_at 列物理类型不可解析: {column.type}")
    if column.null_count:
        raise ValueError("available_at 列含空值(等价旧路径 fromisoformat(None) 失败)")
    sample = column.drop_null()[0].as_py()
    target = (
        pa.timestamp("us", tz="UTC")
        if _AVAILABLE_AT_TZ_SUFFIX.search(sample)
        else pa.timestamp("us")
    )
    return pc.cast(column, target)


def _trade_date_day_column(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """trade_date 列整列一次转换为 ``date32``(#438;兼容 date/timestamp/string)。"""
    import pyarrow as pa
    import pyarrow.compute as pc

    if pa.types.is_date(column.type) or pa.types.is_timestamp(column.type):
        return pc.cast(column, pa.date32())
    if pa.types.is_string(column.type) or pa.types.is_large_string(column.type):
        return pc.cast(column, pa.date32())
    raise ValueError(f"trade_date 列物理类型不可解析: {column.type}")


def _read_daily_metrics_columns(
    path: Path,
    *,
    release_id: str,
    start: date,
    end: date,
    decision_at: datetime,
) -> pa.Table:
    """:func:`_read_research_records` + ``_fetch_research_records`` 门控的
    列式合并版(issue #371;门控 Arrow 原生化 #438):Arrow 读 + 门控过滤,
    不产生整行 Python 对象。

    门控语义逐值一致:``available_at`` > decision_at 的行跳过(available_at
    整列一次 timestamp cast 后比较,C 内核——此前逐行 ``fromisoformat`` 持
    GIL,每文件 ~2800 行 x 全市场 x 每期在多线程下仍串行,是加载期单核瓶颈);
    PIT 可见行缺 ``trade_date`` 具名 :class:`ReleaseIntegrityError`(对可见
    子集做 null 检查,不可见行照旧跳过);其余按 ``start <= trade_date <= end``
    保留。payload 列全程 Arrow,函数体内无逐行 Python 循环。
    """
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    table = pq.read_table(path, use_threads=False, pre_buffer=False)
    if table.num_rows == 0:
        return table
    available = _available_at_timestamp_column(table.column("available_at"))
    if (available.type.tz is None) != (decision_at.tzinfo is None):
        # naive/aware 混比:对象路径在比较处抛 TypeError,这里前置保持。
        raise TypeError("can't compare offset-naive and offset-aware datetimes")
    visible = pc.less_equal(available, pa.scalar(decision_at, type=available.type))
    trade = table.column("trade_date")
    # PIT 可见行缺 trade_date 具名拒绝(对可见子集;不可见行不检查,照旧跳过)。
    if pc.any(pc.and_(visible, pc.is_null(trade))).as_py():
        raise ReleaseIntegrityError(f"{release_id} 研究记录缺少日期字段")
    trade_days = _trade_date_day_column(trade)
    keep = pc.and_(
        visible,
        pc.and_(
            pc.greater_equal(trade_days, pa.scalar(start, type=pa.date32())),
            pc.less_equal(trade_days, pa.scalar(end, type=pa.date32())),
        ),
    )
    return table.filter(keep)


#: D1 ``available_at`` 的固定 UTC 偏移(微秒):业务日零点(UTC)+ 偏移。
#: 沪/期货 15:30 上海 = 07:30 UTC;港股 16:30 香港 = 08:30 UTC。其余市场
#: (美东等夏令时市场)走 :func:`_read_bars_columns` 内的唯一业务日小表
#: 精确派生回退。
_D1_AVAILABLE_AT_FIXED_OFFSET_US = {
    Market.A_SHARE: (7 * 60 + 30) * 60_000_000,
    Market.FUTURE: (7 * 60 + 30) * 60_000_000,
    Market.HK: (8 * 60 + 30) * 60_000_000,
}


def _read_bars_columns(
    path: Path,
    *,
    code: str,
    market: Market,
    period: BarPeriod,
    start: date,
    end: date,
    decision_at: datetime,
) -> pa.Table:
    """:func:`fetch_bars_columns` 的同步读取体:Arrow 读 + 门控过滤,
    不产生逐行 Python 对象。

    门控语义与对象路径逐值一致:``date`` = timestamp 的 UTC 墙钟日期
    (与 aware UTC datetime 的 ``.date()`` 相同);``available_at`` 按市场
    收盘规则派生(D1 固定偏移市场整列算术;其余市场按唯一业务日小表走
    :func:`_timestamp_available_at`;非日线 = timestamp 本体,naive 列
    具名拒绝与对象路径同口径),``> decision_at`` 的行不可见;
    ``start <= date <= end`` 保留。输出列序 = 挂载 bars schema。
    """
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    table = pq.read_table(path, use_threads=False, pre_buffer=False)
    timestamps = table.column("timestamp")
    if period is not BarPeriod.D1 and timestamps.type.tz is None:
        raise ReleaseIntegrityError("冻结 Bar timestamp 必须带时区")
    if (timestamps.type.tz is None) != (decision_at.tzinfo is None):
        # naive/aware 混比:对象路径在比较处抛 TypeError,这里前置保持。
        raise TypeError("can't compare offset-naive and offset-aware datetimes")
    days = timestamps.cast(pa.date32())
    if period is BarPeriod.D1:
        offset_us = _D1_AVAILABLE_AT_FIXED_OFFSET_US.get(market)
        if offset_us is not None:
            day_start_us = pc.cast(
                pc.cast(days, pa.timestamp("us", tz="UTC")), pa.int64()
            )
            available = pc.add(
                day_start_us, pa.scalar(offset_us, type=pa.int64())
            ).cast(pa.timestamp("us", tz="UTC"))
        else:
            unique_days = pc.unique(days)
            per_day = pa.array(
                [
                    _timestamp_available_at(
                        datetime(item.year, item.month, item.day, tzinfo=UTC),
                        period,
                        market,
                    )
                    for item in unique_days.to_pylist()
                ],
                type=pa.timestamp("us", tz="UTC"),
            )
            available = per_day.take(pc.index_in(days, unique_days))
    else:
        available = timestamps
    visible = pc.less_equal(available, pa.scalar(decision_at, type=available.type))
    keep = pc.and_(
        visible,
        pc.and_(
            pc.greater_equal(days, pa.scalar(start, type=pa.date32())),
            pc.less_equal(days, pa.scalar(end, type=pa.date32())),
        ),
    )
    filtered = table.filter(keep)
    return pa.table(
        {
            "symbol": pa.array([code] * filtered.num_rows, type=pa.string()),
            "date": days.filter(keep),
            "open": filtered.column("open"),
            "high": filtered.column("high"),
            "low": filtered.column("low"),
            "close": filtered.column("close"),
            "volume": filtered.column("volume"),
            "amount": filtered.column("amount"),
            "available_at": available.filter(keep),
        }
    )


def _daily_metrics_latest_visible_indices(
    table: pa.Table,
    *,
    decision_at_micros: np.ndarray,
    decision_day_ends: np.ndarray,
    range_start_day: int,
    release_id: str,
) -> np.ndarray:
    """对已门控(全区间可见)表一次性定位各决策期「最新可见行」(#438)。

    输入 ``decision_at_micros`` 为全部冻结决策时的 epoch 微秒(int64)、
    ``decision_day_ends`` 为对应决策日 epoch 天数(int32),``range_start_day``
    为发布区间起点天数。输出 int64 数组(每期选中行下标,-1 = 无可见行),
    选择语义与逐期 :func:`_read_daily_metrics_columns` + ``sorted()[-1]``
    逐值等值:可见 = ``available_at <= decision_at`` 且
    ``start <= trade_date <= decision_at 日``;并列取原顺序最后一条(稳定
    排序)。全程 numpy 向量化,零逐行 Python;PIT 可见行缺 ``trade_date``
    按最大决策期可见子集具名拒绝(可见集随决策期单调扩大,任一期可见即
    迟早具名失败,与逐期路径同一 fail-closed 结论)。
    """
    import numpy as np
    import pyarrow as pa

    n_periods = int(decision_at_micros.shape[0])
    if table.num_rows == 0 or n_periods == 0:
        return np.full(n_periods, -1, dtype=np.int64)
    available = _available_at_timestamp_column(table.column("available_at"))
    if available.type.tz is None:
        # 逐期路径对 naive available_at x aware decision_at 同样抛 TypeError。
        raise TypeError("can't compare offset-naive and offset-aware datetimes")
    avail_us = available.cast(pa.int64()).to_numpy(zero_copy_only=False)
    trade_days = _trade_date_day_column(table.column("trade_date")).cast(pa.int32())
    trade_raw = trade_days.to_numpy(zero_copy_only=False).astype(np.float64)
    trade_null = np.isnan(trade_raw)
    if trade_null.any() and bool((avail_us[trade_null] <= int(decision_at_micros.max())).any()):
        raise ReleaseIntegrityError(f"{release_id} 研究记录缺少日期字段")
    # 不可见的 null trade_date 行永不入选:哨兵天数 > 一切决策日上界。
    day_numbers = np.where(trade_null, np.int32(np.iinfo(np.int32).max), trade_raw).astype(np.int32)
    keep = (
        (avail_us[None, :] <= decision_at_micros[:, None])
        & (day_numbers[None, :] >= np.int32(range_start_day))
        & (day_numbers[None, :] <= decision_day_ends[:, None])
    )
    has_any = keep.any(axis=1)
    masked = np.where(keep, avail_us[None, :], np.iinfo(np.int64).min)
    best = masked.max(axis=1)
    # available_at 并列取原顺序最后一条(与旧稳定排序语义逐值一致)。
    candidates = keep & (avail_us[None, :] == best[:, None])
    selected = candidates.shape[1] - 1 - np.argmax(candidates[:, ::-1], axis=1)
    return np.where(has_any, selected, -1).astype(np.int64)


def _daily_metrics_from_release_row(
    row: dict[str, object],
    *,
    symbol: str,
) -> DailySecurityMetrics:
    """把 daily_metrics 发布行还原为领域记录(未冻结字段为 None)。"""
    value = row.get("available_at") or row.get("observed_at")
    available_at = _coerce_datetime(value)
    trade_date = _coerce_date(row.get("trade_date"))
    if trade_date is None:
        raise DatasetReleaseQualityError("研究数据记录缺少 trade_date")
    return DailySecurityMetrics(
        symbol=symbol,
        trade_date=trade_date,
        close=_coerce_decimal(row.get("close")),
        turnover_rate=_coerce_decimal(row.get("turnover_rate")),
        turnover_rate_free=_coerce_decimal(row.get("turnover_rate_free")),
        volume_ratio=_coerce_decimal(row.get("volume_ratio")),
        pe=_coerce_decimal(row.get("pe")),
        pe_ttm=_coerce_decimal(row.get("pe_ttm")),
        pb=_coerce_decimal(row.get("pb")),
        ps=_coerce_decimal(row.get("ps")),
        ps_ttm=_coerce_decimal(row.get("ps_ttm")),
        dividend_yield=_coerce_decimal(row.get("dividend_yield")),
        dividend_yield_ttm=_coerce_decimal(row.get("dividend_yield_ttm")),
        total_shares=_coerce_decimal(row.get("total_shares")),
        float_shares=_coerce_decimal(row.get("float_shares")),
        free_shares=_coerce_decimal(row.get("free_shares")),
        total_market_cap=_coerce_decimal(row.get("total_market_cap")),
        circulating_market_cap=_coerce_decimal(row.get("circulating_market_cap")),
        limit_status=_coerce_int(row.get("limit_status")),
        source=str(row.get("source") or ""),
        observed_at=available_at,
        available_at=available_at,
    )


def _financial_indicator_from_release_row(
    row: dict[str, object],
    *,
    symbol: str,
) -> FinancialIndicator:
    """把 financial_indicators 发布行还原为领域记录(未冻结字段为 None)。

    issue #401:白名单扩展后的新字段在旧发布(冻结于扩列前)中无该键,
    ``row.get`` 自然回退 None —— 旧发布产物只读兼容,checksum 不受影响。
    """
    value = row.get("available_at") or row.get("observed_at")
    available_at = _coerce_datetime(value)
    announcement_date = _coerce_date(row.get("announcement_date"))
    report_period = _coerce_date(row.get("report_period"))
    if announcement_date is None or report_period is None:
        raise DatasetReleaseQualityError("研究数据记录缺少公告日或报告期")
    return FinancialIndicator(
        symbol=symbol,
        announcement_date=announcement_date,
        report_period=report_period,
        update_flag=str(row.get("update_flag") or "") or None,
        eps=_coerce_decimal(row.get("eps")),
        diluted_eps=_coerce_decimal(row.get("diluted_eps")),
        book_value_per_share=_coerce_decimal(row.get("book_value_per_share")),
        operating_cash_flow_per_share=_coerce_decimal(
            row.get("operating_cash_flow_per_share")
        ),
        return_on_equity=_coerce_decimal(row.get("return_on_equity")),
        weighted_return_on_equity=_coerce_decimal(
            row.get("weighted_return_on_equity")
        ),
        gross_profit_margin=_coerce_decimal(row.get("gross_profit_margin")),
        net_profit_margin=_coerce_decimal(row.get("net_profit_margin")),
        debt_to_assets=_coerce_decimal(row.get("debt_to_assets")),
        revenue_yoy=_coerce_decimal(row.get("revenue_yoy")),
        net_profit_yoy=_coerce_decimal(row.get("net_profit_yoy")),
        operating_cash_flow_yoy=_coerce_decimal(row.get("operating_cash_flow_yoy")),
        # issue #401 批次 3 扩展字段(旧发布无键 → None)
        operating_revenue_yoy=_coerce_decimal(row.get("operating_revenue_yoy")),
        basic_eps_yoy=_coerce_decimal(row.get("basic_eps_yoy")),
        deducted_netprofit_yoy=_coerce_decimal(row.get("deducted_netprofit_yoy")),
        operating_profit_yoy=_coerce_decimal(row.get("operating_profit_yoy")),
        revenue_yoy_q=_coerce_decimal(row.get("revenue_yoy_q")),
        revenue_qoq=_coerce_decimal(row.get("revenue_qoq")),
        netprofit_yoy_q=_coerce_decimal(row.get("netprofit_yoy_q")),
        netprofit_qoq=_coerce_decimal(row.get("netprofit_qoq")),
        return_on_assets=_coerce_decimal(row.get("return_on_assets")),
        return_on_assets_np=_coerce_decimal(row.get("return_on_assets_np")),
        roe_deducted=_coerce_decimal(row.get("roe_deducted")),
        roic=_coerce_decimal(row.get("roic")),
        roe_q=_coerce_decimal(row.get("roe_q")),
        return_on_assets_q=_coerce_decimal(row.get("return_on_assets_q")),
        grossprofit_margin_q=_coerce_decimal(row.get("grossprofit_margin_q")),
        netprofit_margin_q=_coerce_decimal(row.get("netprofit_margin_q")),
        expense_to_revenue=_coerce_decimal(row.get("expense_to_revenue")),
        inventory_turnover=_coerce_decimal(row.get("inventory_turnover")),
        receivables_turnover=_coerce_decimal(row.get("receivables_turnover")),
        current_assets_turnover=_coerce_decimal(row.get("current_assets_turnover")),
        fixed_assets_turnover=_coerce_decimal(row.get("fixed_assets_turnover")),
        total_assets_turnover=_coerce_decimal(row.get("total_assets_turnover")),
        current_ratio=_coerce_decimal(row.get("current_ratio")),
        quick_ratio=_coerce_decimal(row.get("quick_ratio")),
        debt_to_equity=_coerce_decimal(row.get("debt_to_equity")),
        interest_coverage=_coerce_decimal(row.get("interest_coverage")),
        equity_multiplier=_coerce_decimal(row.get("equity_multiplier")),
        ocf_to_revenue=_coerce_decimal(row.get("ocf_to_revenue")),
        ocf_to_debt=_coerce_decimal(row.get("ocf_to_debt")),
        source=str(row.get("source") or ""),
        observed_at=available_at,
        available_at=available_at,
    )


def _announced_statement_identity(
    row: dict[str, object],
    *,
    symbol: str,
) -> dict[str, Any]:
    """三表发布行 → 领域记录共用的身份/元数据关键字段(#397)。"""
    value = row.get("available_at") or row.get("observed_at")
    available_at = _coerce_datetime(value)
    announcement_date = _coerce_date(row.get("announcement_date"))
    report_period = _coerce_date(row.get("report_period"))
    if announcement_date is None or report_period is None:
        raise DatasetReleaseQualityError("研究数据记录缺少公告日或报告期")
    return {
        "symbol": symbol,
        "announcement_date": announcement_date,
        "report_period": report_period,
        "formal_announcement_date": _coerce_date(
            row.get("formal_announcement_date")
        ),
        "report_type": str(row.get("report_type") or "") or None,
        "comp_type": str(row.get("comp_type") or "") or None,
        "update_flag": str(row.get("update_flag") or "") or None,
        "source": str(row.get("source") or ""),
        "observed_at": available_at,
        "available_at": available_at,
    }


def _income_statement_from_release_row(
    row: dict[str, object],
    *,
    symbol: str,
) -> IncomeStatement:
    """把 income_statements 发布行还原为领域记录(未冻结字段为 None,#397)。"""
    kwargs = _announced_statement_identity(row, symbol=symbol)
    kwargs.update(
        {name: _coerce_decimal(row.get(name)) for name in _INCOME_VALUE_FIELDS}
    )
    return IncomeStatement(**kwargs)


def _industry_memberships_as_of(
    memberships: Iterable[IndustryMembership], business_date: date, decision_at: datetime,
) -> list[IndustryMembership]:
    latest: dict[tuple[str, str, str, date], IndustryMembership] = {}
    for item in memberships:
        if item.available_at > decision_at or item.effective_from > business_date:
            continue
        key = (item.source, item.taxonomy, item.level3_code, item.effective_from)
        previous = latest.get(key)
        if previous is None or previous.available_at < item.available_at:
            latest[key] = item
        elif (previous.available_at == item.available_at
              and replace(item, observed_at=previous.observed_at) != previous):
            raise ReleaseIntegrityError(f"{item.symbol}: industry_membership_conflicting_revision")
    return [item for item in latest.values()
            if item.effective_to is None or business_date < item.effective_to]


def _industry_membership_from_release_row(row: dict[str, object], *, symbol: str) -> IndustryMembership:
    effective = _coerce_date(row.get("effective_from"))
    end = _coerce_date(row.get("effective_to"))
    if effective is None or (end is not None and end <= effective):
        raise ReleaseIntegrityError(f"{symbol}: invalid_industry_effective_interval")
    required = (
        "security_name", "taxonomy", "level1_code", "level1_name", "level2_code", "level2_name",
        "level3_code", "level3_name", "source",
    )
    if any(not isinstance(row.get(key), str) or not row[key] for key in required):
        raise ReleaseIntegrityError(f"{symbol}: incomplete_industry_membership")
    if not isinstance((current := row.get("is_current")), bool):
        raise ReleaseIntegrityError(f"{symbol}: invalid_industry_current_flag")
    return IndustryMembership(
        symbol=symbol, security_name=str(row["security_name"]), taxonomy=str(row["taxonomy"]),
        level1_code=str(row["level1_code"]), level1_name=str(row["level1_name"]),
        level2_code=str(row["level2_code"]), level2_name=str(row["level2_name"]),
        level3_code=str(row["level3_code"]), level3_name=str(row["level3_name"]),
        effective_from=effective, effective_to=end, is_current=current, source=str(row["source"]),
        observed_at=_coerce_datetime(row.get("observed_at")),
        available_at=_research_record_available_at(row),
    )


def _balance_sheet_from_release_row(
    row: dict[str, object],
    *,
    symbol: str,
) -> BalanceSheet:
    """把 balance_sheets 发布行还原为领域记录(未冻结字段为 None,#397)。"""
    kwargs = _announced_statement_identity(row, symbol=symbol)
    kwargs.update(
        {name: _coerce_decimal(row.get(name)) for name in _BALANCE_VALUE_FIELDS}
    )
    return BalanceSheet(**kwargs)


def _cashflow_statement_from_release_row(
    row: dict[str, object],
    *,
    symbol: str,
) -> CashflowStatement:
    """把 cashflow_statements 发布行还原为领域记录(未冻结字段为 None,#397)。"""
    kwargs = _announced_statement_identity(row, symbol=symbol)
    kwargs.update(
        {name: _coerce_decimal(row.get(name)) for name in _CASHFLOW_VALUE_FIELDS}
    )
    return CashflowStatement(**kwargs)


def _dividend_from_release_row(
    row: dict[str, object],
    *,
    symbol: str,
) -> DividendRecord:
    """把 dividends 发布行还原为领域记录(未冻结字段为 None,#397)。"""
    kwargs = _announced_statement_identity(row, symbol=symbol)
    kwargs.pop("formal_announcement_date")
    kwargs.pop("report_type")
    kwargs.pop("comp_type")
    kwargs.pop("update_flag")
    kwargs["div_proc"] = str(row.get("div_proc") or "")
    kwargs["stk_div"] = _coerce_decimal(row.get("stk_div"))
    kwargs["stk_bo_rate"] = _coerce_decimal(row.get("stk_bo_rate"))
    kwargs["stk_co_rate"] = _coerce_decimal(row.get("stk_co_rate"))
    kwargs["cash_div"] = _coerce_decimal(row.get("cash_div"))
    kwargs["cash_div_tax"] = _coerce_decimal(row.get("cash_div_tax"))
    kwargs["record_date"] = _coerce_date(row.get("record_date"))
    kwargs["ex_date"] = _coerce_date(row.get("ex_date"))
    kwargs["pay_date"] = _coerce_date(row.get("pay_date"))
    kwargs["div_listdate"] = _coerce_date(row.get("div_listdate"))
    kwargs["imp_ann_date"] = _coerce_date(row.get("imp_ann_date"))
    return DividendRecord(**kwargs)


def _coerce_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if value is None:
        raise DatasetReleaseQualityError("研究数据记录缺少 available_at")
    return datetime.fromisoformat(str(value))


def _convertible_metric_from_release_row(
    row: dict[str, object],
    *,
    symbol: str,
) -> ConvertibleDailyMetric:
    """把 convertible_metrics 发布行还原为领域记录(未冻结字段为 None,#265)。"""
    value = row.get("available_at") or row.get("observed_at")
    available_at = _coerce_datetime(value)
    trade_date = _coerce_date(row.get("trade_date"))
    if trade_date is None:
        raise DatasetReleaseQualityError("可转债派生指标记录缺少 trade_date")
    return ConvertibleDailyMetric(
        symbol=symbol,
        trade_date=trade_date,
        close=_coerce_decimal(row.get("close")),
        conversion_price=_coerce_decimal(row.get("conversion_price")),
        conversion_value=_coerce_decimal(row.get("conversion_value")),
        conversion_premium=_coerce_decimal(row.get("conversion_premium")),
        underlying_symbol=(
            str(row["underlying_symbol"]) if row.get("underlying_symbol") else None
        ),
        underlying_close=_coerce_decimal(row.get("underlying_close")),
        source=str(row.get("source") or ""),
        observed_at=available_at,
        available_at=available_at,
    )


def _coerce_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _coerce_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _coerce_int(value: object) -> int | None:
    if value is None:
        return None
    return int(str(value))


class FrozenReleaseProvider:
    """只读取一个指定冻结发布的历史数据 Provider。"""

    def __init__(
        self,
        *,
        release_root: str | Path,
        release_id: str,
        verify_files: bool = True,
        max_concurrency: int = 8,
        expected_checksum: str | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency 必须 >= 1")
        self._release_dir = Path(release_root).resolve() / release_id
        self._release = load_dataset_release(
            self._release_dir,
            expected_checksum=expected_checksum,
        )
        if self._release.release_id != release_id:
            raise ReleaseIntegrityError("目录 release_id 与 manifest 不一致")
        if not self._release.is_usable:
            raise DatasetReleaseQualityError(
                f"发布 {release_id} quality={self._release.quality_status.value}"
            )
        self._verified: set[str] = set()
        self._verify_files = verify_files
        self._cache = ParquetCache(
            self._release_dir / "bars",
            max_io_concurrency=max_concurrency,
        )

    @property
    def release(self) -> ResearchDatasetRelease:
        return self._release

    @property
    def release_dir(self) -> Path:
        """返回已通过 manifest 校验的冻结发布目录。"""

        return self._release_dir

    @property
    def verify_files(self) -> bool:
        """是否要求读取前校验逐文件 checksum。"""

        return self._verify_files

    async def fetch_bars(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        *,
        adjust: str = "qfq",
    ) -> list[Bar]:
        item = self._validate_fetch_request(symbol, period, start, end, adjust)
        await self._verified_artifact(item)
        bars = await self._cache.read(symbol, period, adjust)
        return ParquetCache.filter_by_date(bars, start, end)

    def _validate_fetch_request(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        adjust: str,
        *,
        require_ready: bool = True,
    ) -> ReleasedInstrument:
        if period is not self._release.period:
            raise ReleaseCapabilityError(
                f"发布周期为 {self._release.period.value},请求 {period.value}"
            )
        if adjust != self._release.adjustment:
            raise ReleaseCapabilityError(f"发布复权为 {self._release.adjustment},请求 {adjust}")
        if start < self._release.start_date or end > self._release.end_date:
            raise ReleaseCapabilityError(
                f"请求 {start}~{end} 超出发布范围 "
                f"{self._release.start_date}~{self._release.end_date}"
            )
        item = self._release.instrument(symbol.code, require_ready=require_ready)
        if item.market is not symbol.market:
            raise ReleaseCapabilityError(
                f"{symbol.code} 市场应为 {item.market.value},请求 {symbol.market.value}"
            )
        return item

    async def _verified_artifact(self, item: ReleasedInstrument) -> Path:
        if self._verify_files and item.code not in self._verified:
            return await asyncio.to_thread(self.verified_artifact_path, item)
        return _safe_release_artifact(self._release_dir, item.artifact_path)

    def verified_artifact_path(self, item: ReleasedInstrument) -> Path:
        """Resolve a frozen artifact for synchronous research workers."""
        artifact = _safe_release_artifact(self._release_dir, item.artifact_path)
        if self._verify_files and item.code not in self._verified:
            actual = _sha256_file(artifact)
            if actual != item.artifact_checksum:
                raise ReleaseIntegrityError(
                    f"{item.code} 文件校验和不一致: expected="
                    f"{item.artifact_checksum} actual={actual}"
                )
            self._verified.add(item.code)
        return artifact

    async def fetch_point_in_time_bars(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        *,
        decision_at: datetime,
        adjust: str = "qfq",
    ) -> list[PointInTimeBar]:
        """只暴露 ``available_at <= decision_at`` 的 Bar。

        日线按对应市场收盘后时点暴露;分钟线沿用其带时区 timestamp。调用方若要
        做历史逐日决策,应使用本接口或等价的事件回放门,不能提前读取未来 Bar。
        """

        if decision_at.tzinfo is None:
            raise ValueError("decision_at 必须带时区")
        item = self._release.instrument(symbol.code)
        bars = await self.fetch_bars(
            symbol,
            period,
            start,
            end,
            adjust=adjust,
        )
        result = [
            PointInTimeBar(
                bar=bar,
                available_at=_bar_available_at(bar, item),
            )
            for bar in bars
        ]
        return [item for item in result if item.available_at <= decision_at]

    async def fetch_point_in_time_prices(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        *,
        decision_at: datetime,
        adjust: str = "qfq",
    ) -> list[PointInTimePrice]:
        """读取价格特征所需的轻量 PIT 视图。

        日线只解码 Parquet 的 ``timestamp``/``close`` 两列;其它周期回退到
        通用 Bar 读取,保持原有 PIT 语义。
        """

        if decision_at.tzinfo is None:
            raise ValueError("decision_at 必须带时区")
        item = self._validate_fetch_request(symbol, period, start, end, adjust)
        if period is BarPeriod.D1:
            await self._verified_artifact(item)
            points = await self._cache.read_close_points(
                symbol,
                period,
                adjust,
                start=start,
                end=end,
            )
            result = [
                PointInTimePrice(
                    timestamp=timestamp,
                    close=close,
                    available_at=_timestamp_available_at(
                        timestamp,
                        period,
                        item,
                    ),
                )
                for timestamp, close in points
            ]
            return [point for point in result if point.available_at <= decision_at]

        bars = await self.fetch_point_in_time_bars(
            symbol,
            period,
            start,
            end,
            decision_at=decision_at,
            adjust=adjust,
        )
        return [
            PointInTimePrice(
                timestamp=point.bar.timestamp,
                close=point.bar.close,
                available_at=point.available_at,
            )
            for point in bars
        ]

    async def fetch_bars_columns(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        *,
        decision_at: datetime,
        adjust: str = "qfq",
    ) -> pa.Table:
        """:meth:`fetch_point_in_time_bars` 的列式版本(挂载 bars 直通)。

        语义逐值一致(PIT 门控 ``available_at <= decision_at`` + 日期区间
        过滤),但跳过整行 ``Bar`` / ``PointInTimeBar`` / dict 的对象税,
        直接返回 Arrow 表——列序与挂载 bars schema 一致(symbol/date/
        OHLCV/amount/available_at)。``available_at`` 按业务日 + 市场收盘
        规则整列 Arrow 派生(沪/期 15:30、港 16:30 收盘 = 固定 UTC 偏移;
        其余市场按唯一业务日小表回退 :func:`_timestamp_available_at` 精确
        派生),与对象路径逐值相等。校验错误与对象路径同口径
        (:meth:`_validate_fetch_request`)。
        """

        if decision_at.tzinfo is None:
            raise ValueError("decision_at 必须带时区")
        item = self._validate_fetch_request(symbol, period, start, end, adjust)
        artifact = await self._verified_artifact(item)
        return await asyncio.to_thread(
            _read_bars_columns,
            artifact,
            code=item.code,
            market=item.market,
            period=period,
            start=start,
            end=end,
            decision_at=decision_at,
        )

    async def fetch_close_history(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        *,
        decision_at: datetime,
        adjust: str = "qfq",
        include_open: bool = False,
    ) -> CloseHistoryColumns:
        """列式读取 PIT 门控的 close 历史(issue #300)。

        D1:timestamp/close 两列直出(:meth:`ParquetCache.read_close_columns`),
        ``available_at`` 按业务日期与市场收盘规则记忆化派生,PIT 门控为前缀
        切片;与 :meth:`fetch_point_in_time_prices` 的对象路径逐值等价
        (close float64 直出与 ``float(Decimal(str(f)))`` 逐值相等)。其它周期
        回退 :meth:`fetch_point_in_time_bars` 对象路径后转列式容器,保持既有
        PIT 语义(非 D1 的 timestamp 即 available_at,不归一化为零点)。

        issue #336:``include_open=True`` 时附带 open 平行序列(D1 走三列直出,
        对象路径取 ``bar.open``),next_open 执行价基消费;默认 False,
        close-only 消费方零变化。
        """

        if decision_at.tzinfo is None:
            raise ValueError("decision_at 必须带时区")
        item = self._validate_fetch_request(symbol, period, start, end, adjust)
        if include_open and item.index_return_basis == DAILY_CLOSE_TOTAL_RETURN:
            raise ReleaseCapabilityError(f"{item.code}: total_return_open_unavailable")
        if period is BarPeriod.D1:
            await self._verified_artifact(item)
            columns = await self._cache.read_close_columns(
                symbol,
                period,
                adjust,
                start=start,
                end=end,
                include_open=include_open,
            )
            return close_history_from_columns(
                columns,
                market=item.market,
                decision_at=decision_at,
            )

        bars = await self.fetch_point_in_time_bars(
            symbol,
            period,
            start,
            end,
            decision_at=decision_at,
            adjust=adjust,
        )
        import numpy as np

        columns = CloseColumns(
            dates=tuple(bar.bar.timestamp.date() for bar in bars),
            closes=np.array(
                [float(bar.bar.close) for bar in bars], dtype=np.float64
            ),
            opens=np.array([float(bar.bar.open) for bar in bars], dtype=np.float64)
            if include_open
            else None,
        )
        available_at = tuple(bar.available_at for bar in bars)
        last_timestamp = bars[-1].bar.timestamp if bars else None
        return CloseHistoryColumns(
            dates=columns.dates,
            available_at=available_at,
            closes=columns.closes,
            last_timestamp=last_timestamp,
            opens=columns.opens,
        )

    async def fetch_daily_metrics(
        self,
        symbol: Symbol,
        *,
        start: date,
        end: date,
        decision_at: datetime,
    ) -> list[DailySecurityMetrics]:
        """读取 ``daily_metrics`` 发布的时点化每日指标记录(PIT 门控)。"""
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.DAILY_METRICS,
            symbol,
            start=start,
            end=end,
            decision_at=decision_at,
        )
        return [
            _daily_metrics_from_release_row(row, symbol=symbol.code)
            for row in rows
        ]

    async def fetch_daily_metrics_columns(
        self,
        symbol: Symbol,
        *,
        start: date,
        end: date,
        decision_at: datetime,
    ) -> pa.Table:
        """:meth:`fetch_daily_metrics` 的列式版本(issue #371,挂载流式消费)。

        语义逐值一致(PIT 门控 ``available_at <= decision_at`` + 日期区间
        过滤 + 缺日期具名拒绝),但跳过整行 ``to_pylist`` / 领域对象 / dict
        的对象税,直接返回过滤后的 Arrow 表(逐标的文件原列:string 日期、
        float64 数值;不含 symbol 列)。``start``/``end`` 必填(调用方传
        发布区间)。非 daily_metrics 发布 fail-closed,与对象路径同口径。
        """
        if decision_at.tzinfo is None:
            raise ValueError("decision_at 必须带时区")
        if self._release.dataset_kind is not ReleaseDatasetKind.DAILY_METRICS:
            raise ReleaseCapabilityError(
                f"发布 {self._release.release_id} 是 "
                f"{self._release.dataset_kind.value} 数据集,不能按 "
                f"daily_metrics 列式读取"
            )
        item = self._release.instrument(symbol.code)
        artifact = await self._verified_artifact(item)
        return await asyncio.to_thread(
            _read_daily_metrics_columns,
            artifact,
            release_id=self._release.release_id,
            start=start,
            end=end,
            decision_at=decision_at,
        )

    async def fetch_financial_indicators(
        self,
        symbol: Symbol,
        *,
        decision_at: datetime,
    ) -> list[FinancialIndicator]:
        """读取 ``financial_indicators`` 发布在决策时点可见的全部公告修订。"""
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.FINANCIAL_INDICATORS,
            symbol,
            start=None,
            end=None,
            decision_at=decision_at,
        )
        return [
            _financial_indicator_from_release_row(row, symbol=symbol.code)
            for row in rows
        ]

    async def fetch_latest_financial_indicator(
        self, symbol: Symbol, *, decision_at: datetime,
    ) -> FinancialIndicator | None:
        """加载决策时点的最新财务截面观测,保留旧版同日修订选取顺序。"""
        return (await self.fetch_latest_financial_indicators(symbol, decision_ats=(decision_at,)))[0]

    async def fetch_latest_financial_indicators(
        self, symbol: Symbol, *, decision_ats: Sequence[datetime],
    ) -> tuple[FinancialIndicator | None, ...]:
        if not decision_ats:
            return ()
        if any(at.utcoffset() is None for at in decision_ats):
            raise ValueError("decision_at 必须带时区")
        artifact = await self._research_artifact(
            ReleaseDatasetKind.FINANCIAL_INDICATORS, symbol, decision_ats[0],
        )
        return await asyncio.to_thread(
            _read_latest_financial_indicators,
            artifact,
            symbol.code,
            decision_ats,
            release_checksum=self._release.release_checksum if self._verify_files else None,
            artifact_checksum=(
                self._release.instrument(symbol.code).artifact_checksum if self._verify_files else None
            ),
        )

    async def fetch_income_statements(
        self,
        symbol: Symbol,
        *,
        decision_at: datetime,
    ) -> list[IncomeStatement]:
        """读取 ``income_statements`` 发布在决策时点可见的全部公告修订(#397)。"""
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.INCOME_STATEMENTS,
            symbol,
            start=None,
            end=None,
            decision_at=decision_at,
        )
        return [
            _income_statement_from_release_row(row, symbol=symbol.code)
            for row in rows
        ]

    async def fetch_industry_memberships(
        self, symbol: Symbol, *, business_date: date, decision_at: datetime,
    ) -> list[IndustryMembership]:
        """按半开有效区间和冻结可见时间回放行业归属。"""
        if decision_at.utcoffset() is None or business_date > decision_at.astimezone(
            ZoneInfo("Asia/Shanghai")
        ).date():
            raise ValueError("industry_business_date_after_decision")
        if not self.release.start_date <= business_date <= self.release.end_date:
            raise ReleaseCapabilityError(f"industry_business_date_outside_release: {business_date}")
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS, symbol,
            start=None, end=None, decision_at=decision_at,
        )
        return _industry_memberships_as_of(
            (_industry_membership_from_release_row(row, symbol=symbol.code) for row in rows),
            business_date, decision_at,
        )

    async def fetch_balance_sheets(
        self,
        symbol: Symbol,
        *,
        decision_at: datetime,
    ) -> list[BalanceSheet]:
        """读取 ``balance_sheets`` 发布在决策时点可见的全部公告修订(#397)。"""
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.BALANCE_SHEETS,
            symbol,
            start=None,
            end=None,
            decision_at=decision_at,
        )
        return [
            _balance_sheet_from_release_row(row, symbol=symbol.code)
            for row in rows
        ]

    async def fetch_cashflow_statements(
        self,
        symbol: Symbol,
        *,
        decision_at: datetime,
    ) -> list[CashflowStatement]:
        """读取 ``cashflow_statements`` 发布在决策时点可见的全部公告修订(#397)。"""
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.CASHFLOW_STATEMENTS,
            symbol,
            start=None,
            end=None,
            decision_at=decision_at,
        )
        return [
            _cashflow_statement_from_release_row(row, symbol=symbol.code)
            for row in rows
        ]

    async def fetch_dividends(
        self,
        symbol: Symbol,
        *,
        decision_at: datetime,
    ) -> list[DividendRecord]:
        """读取 ``dividends`` 发布在决策时点可见的全部分红进展(#397)。"""
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.DIVIDENDS,
            symbol,
            start=None,
            end=None,
            decision_at=decision_at,
        )
        return [
            _dividend_from_release_row(row, symbol=symbol.code)
            for row in rows
        ]

    async def fetch_convertible_metrics(
        self,
        symbol: Symbol,
        *,
        start: date,
        end: date,
        decision_at: datetime,
    ) -> list[ConvertibleDailyMetric]:
        """读取 ``convertible_metrics`` 发布的时点化派生指标(PIT 门控,#265)。"""
        rows = await self._fetch_research_records(
            ReleaseDatasetKind.CONVERTIBLE_METRICS,
            symbol,
            start=start,
            end=end,
            decision_at=decision_at,
        )
        return [
            _convertible_metric_from_release_row(row, symbol=symbol.code)
            for row in rows
        ]

    async def fetch_futures_execution_daily(
        self, symbol: str, start: date, end: date, *, decision_at: datetime | None = None,
    ) -> list[FuturesExecutionDaily]:
        """读取合约结算和规则。传入决策时点只暴露当时已完成的记录。"""
        code = normalize_futures_symbol(symbol)
        self._validate_futures_lookup(ReleaseDatasetKind.FUTURES_EXECUTION_DAILY, decision_at)
        raw = await self._fetch_futures_rows(code, start, end)
        records = [FuturesExecutionDaily.from_dict(row) for row in raw]
        validate_futures_daily_sequence(records, symbol=code, source=self._release.source)
        if decision_at is not None:
            return [record for record in records if record.available_at <= decision_at]
        return records

    async def fetch_futures_intraday(
        self, symbol: str, start: date, end: date, *, decision_at: datetime | None = None,
        allow_unverified_samples: bool = False,
    ) -> list[FuturesMarketEvent]:
        """按交易日读取期货盘中样本。调用方可显式接受完整性待核的样本。"""
        code = normalize_futures_symbol(symbol)
        self._validate_futures_lookup(ReleaseDatasetKind.FUTURES_INTRADAY, decision_at)
        raw = await self._fetch_futures_rows(code, start, end, allow_unverified_samples=allow_unverified_samples)
        records = [FuturesMarketEvent.from_dict(row) for row in raw]
        validate_futures_market_sequence(records, symbol=code, source=self._release.source)
        if decision_at is not None:
            return [record for record in records if record.available_at <= decision_at]
        return records

    def _validate_futures_lookup(self, kind: ReleaseDatasetKind, at: datetime | None) -> None:
        if self._release.dataset_kind is not kind:
            raise ReleaseCapabilityError(f"期货数据必须绑定 {kind.value} 发布")
        if at is not None and at.utcoffset() is None:
            raise ValueError("decision_at 必须带时区")

    async def _fetch_futures_rows(
        self, code: str, start: date, end: date, *, allow_unverified_samples: bool = False,
    ) -> list[dict[str, object]]:
        if start > end:
            raise ValueError("期货数据窗口 start 必须 <= end")
        item = self._validate_fetch_request(
            Symbol(code, Market.FUTURE), BarPeriod.D1, start, end, "none",
            require_ready=not allow_unverified_samples,
        )
        if (
            item.instrument_type is not InstrumentType.FUTURES
            or item.exchange != code.rsplit(".", 1)[1]
        ):
            raise ReleaseIntegrityError(f"期货合约属性与代码不一致: {code}")
        if not item.ready and item.issues != ("sample_completeness_unverified",):
            raise ReleaseCapabilityError(f"期货盘中样本不可用: {code} {item.issues}")
        path = await self._verified_artifact(item)
        return await asyncio.to_thread(_read_futures_rows, path, start, end)

    async def _research_artifact(
        self, kind: ReleaseDatasetKind, symbol: Symbol, decision_at: datetime,
    ) -> Path:
        if decision_at.tzinfo is None:
            raise ValueError("decision_at 必须带时区")
        if self._release.dataset_kind is not kind:
            raise ReleaseCapabilityError(
                f"发布 {self._release.release_id} 是 {self._release.dataset_kind.value} "
                f"数据集,不能按 {kind.value} 读取"
            )
        return await self._verified_artifact(self._release.instrument(symbol.code))

    async def _fetch_research_records(
        self,
        kind: ReleaseDatasetKind,
        symbol: Symbol,
        *,
        start: date | None,
        end: date | None,
        decision_at: datetime,
    ) -> list[dict[str, object]]:
        """按 kind 读取研究数据发布记录;非对应 kind 的发布 fail-closed。"""
        artifact = await self._research_artifact(kind, symbol, decision_at)
        rows = await asyncio.to_thread(
            _read_research_records,
            artifact,
            kind=kind,
        )
        result: list[dict[str, object]] = []
        for row in rows:
            available_at = _research_record_available_at(row)
            if available_at > decision_at:
                continue
            if start is not None and end is not None:
                if kind in (
                    ReleaseDatasetKind.DAILY_METRICS,
                    ReleaseDatasetKind.CONVERTIBLE_METRICS,
                ):
                    record_date = _coerce_date(row.get("trade_date"))
                else:
                    record_date = _coerce_date(row.get("report_period"))
                if record_date is None:
                    raise ReleaseIntegrityError(f"{self._release.release_id} 研究记录缺少日期字段")
                if start <= record_date <= end:
                    result.append(row)
            else:
                result.append(row)
        return result


def _read_futures_rows(path: Path, start: date, end: date) -> list[dict[str, object]]:
    import pyarrow.parquet as pq

    table = pq.read_table(
        path, filters=[("trade_date", ">=", start), ("trade_date", "<=", end)], use_threads=False,
    )
    return cast("list[dict[str, object]]", table.to_pylist())


def load_dataset_release(
    release_dir: str | Path,
    *,
    expected_checksum: str | None = None,
) -> ResearchDatasetRelease:
    """从磁盘加载并验证 manifest 自身校验和。

    ``expected_checksum``(DB 锚定,取 ``research_dataset_releases.release_checksum``)
    提供时与 manifest 内嵌 ``release_checksum`` 直接比对,**不做**依赖当前代码
    ``as_dict()`` 输出的整清单重算——发布端与读取端代码版本漂移(字段增删、
    git SHA 漂移、工作区 dirty)不会让刚发布的冻结数据被拒读。未提供时保留
    重算路径(纯磁盘独立场景与向后兼容);文件级完整性两种路径下均由逐文件
    ``artifact_checksum`` sha256 保证。
    """

    root = Path(release_dir).resolve()
    manifest_path = root / RELEASE_MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise ReleaseIntegrityError(f"发布清单不存在: {manifest_path}")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseIntegrityError(f"发布清单无法读取: {manifest_path}") from exc
    if not isinstance(raw, dict):
        raise ReleaseIntegrityError("发布清单必须是 JSON object")
    release = ResearchDatasetRelease.from_dict(cast(dict[str, object], raw))
    if expected_checksum is not None:
        if release.release_checksum != expected_checksum:
            raise ReleaseIntegrityError(
                "manifest checksum 与 DB 锚定不一致: "
                f"expected={expected_checksum} actual={release.release_checksum}"
            )
        return release
    expected = _release_checksum(release)
    if release.release_checksum != expected:
        raise ReleaseIntegrityError(
            f"manifest checksum 不一致: expected={release.release_checksum} actual={expected}"
        )
    return release


def verify_dataset_release(
    release_dir: str | Path,
) -> ResearchDatasetRelease:
    """验证 manifest 和全部文件校验和,成功时返回发布。"""

    root = Path(release_dir).resolve()
    release = load_dataset_release(root)
    for item in release.instruments:
        artifact = _safe_release_artifact(root, item.artifact_path)
        actual = _sha256_file(artifact)
        if actual != item.artifact_checksum:
            raise ReleaseIntegrityError(
                f"{item.code} 文件校验和不一致: expected={item.artifact_checksum} actual={actual}"
            )
    return release


def _audit_bars(
    bars: list[Bar],
    *,
    instrument: ReleaseInstrumentSpec,
    spec: DatasetReleaseSpec,
    metadata: CacheMetadata | None = None,
) -> _BarAudit:
    checker = BarQualityChecker()
    qr = checker.check(bars, symbol=instrument.code)

    unique_dates = {bar.timestamp.date() for bar in bars}
    suspended_bar_dates: set[date] = set()
    for bar in bars:
        if bar.volume == 0 and bar.open == bar.high == bar.low == bar.close:
            suspended_bar_dates.add(bar.timestamp.date())

    # issue #386:lifecycle 与 bar 序列的口径冲突独立计数,不再混入
    # anomaly_count。北交所 2024-2025 代码切换(老 8xx/43x → 920 新代码)
    # 后,数据源在新代码下返回含新三板/精选层时代的全量历史,而
    # list_date 是北交所/精选层挂牌日——list_date 之前的 bar 是真实历史
    # 交易而非坏数据;把这类合法历史计入 anomaly 会让整批 920 系标的
    # 被质量门拦截(a-share-full-20260908-v4 事故)。计数保留并进 issues
    # / quality_report,可见不静默,但不阻断 ready。
    pre_list_bars = 0
    post_delist_bars = 0
    for bar in bars:
        bar_date = bar.timestamp.date()
        if instrument.list_date is not None and bar_date < instrument.list_date:
            pre_list_bars += 1
        if instrument.delist_date is not None and bar_date > instrument.delist_date:
            post_delist_bars += 1

    # anomaly_count 与 BarQualityChecker(data_quality_check 同源)同义:
    # 只计 OHLCV 数值异常;重复日期单独计数(ready 仍要求为 0,语义与
    # BarQualityChecker.passed 一致)。
    anomaly_count = qr.anomaly_count

    first_bar_date = min(unique_dates)
    last_bar_date = max(unique_dates)
    effective_list = instrument.list_date or first_bar_date
    effective_delist = instrument.delist_date or last_bar_date
    expected_start = max(spec.start_date, effective_list)
    expected_end = min(spec.end_date, effective_delist)
    lifecycle_dates = _known_suspension_dates(
        instrument,
        start=expected_start,
        end=expected_end,
    )
    expected_dates = _trading_days(expected_start, expected_end)
    required_dates = expected_dates - lifecycle_dates
    expected_sessions = len(required_dates)

    # 与批量拉取的日期命中逻辑(issue #99)对齐:CacheMetadata.covered_ranges
    # 记录的是"已成功向远端查询过"的合法无 Bar 区间(停牌、上市前、节假日
    # 等),与 Bar 首尾区间共同决定是否需要重新请求。覆盖率审计沿用同一口径:
    # 这些区间内落在 expected_window 的交易日视为已覆盖,不计为 missing,
    # 否则会把所有数据源省略的停牌 Bar 误判为数据缺口。
    queried_dates = _covered_trading_dates(
        metadata,
        expected_start,
        expected_end,
    )
    covered_dates = unique_dates | queried_dates
    missing_sessions = len(required_dates - covered_dates)
    covered_sessions = len(required_dates & covered_dates)
    coverage = (
        Decimal(covered_sessions) / Decimal(expected_sessions)
        if expected_sessions > 0
        else Decimal("1")
    )
    suspended_dates = lifecycle_dates | (suspended_bar_dates & expected_dates)
    issues: list[str] = []
    if anomaly_count:
        issues.append(f"anomalies:{anomaly_count}")
        # issue #386:异常类型构成(OHLCV reasons 分布,计数全量、种类有界
        # ——reasons 种类是有限集合),错误信息可定位,不必读源码猜口径。
        reason_counts = Counter(
            reason for anomaly in qr.anomalies for reason in anomaly.reasons
        )
        issues.append(
            "anomaly_reasons:"
            + ",".join(f"{name}={count}" for name, count in sorted(reason_counts.items()))
        )
    if qr.duplicate_count:
        issues.append(f"duplicate_bars:{qr.duplicate_count}")
    if pre_list_bars:
        issues.append(f"pre_list_bars:{pre_list_bars}")
    if post_delist_bars:
        issues.append(f"post_delist_bars:{post_delist_bars}")
    # 使用真实 A 股交易日历后,missing_sessions 只反映真正的数据缺口。
    if missing_sessions:
        issues.append(f"missing_sessions:{missing_sessions}")
    if suspended_dates:
        issues.append(f"suspended_sessions:{len(suspended_dates)}")

    actual_start = first_bar_date
    actual_end = last_bar_date
    if instrument.delist_date is not None and instrument.delist_date <= spec.end_date:
        category = "delisted"
    elif instrument.list_date is not None and instrument.list_date > spec.start_date:
        category = "short_history"
    elif missing_sessions:
        category = "gaps"
    else:
        category = "full"
    return _BarAudit(
        start_date=actual_start,
        end_date=actual_end,
        expected_sessions=expected_sessions,
        missing_sessions=missing_sessions,
        suspended_sessions=len(suspended_dates),
        anomaly_count=anomaly_count,
        duplicate_count=qr.duplicate_count,
        pre_list_bars=pre_list_bars,
        post_delist_bars=post_delist_bars,
        coverage_pct=coverage,
        category=category,
        issues=tuple(issues),
    )


def _known_suspension_dates(
    instrument: ReleaseInstrumentSpec,
    *,
    start: date,
    end: date,
) -> set[date]:
    """从权威生命周期事件提取停牌窗口;复牌日恢复为必需交易日。"""

    events = sorted(
        instrument.lifecycle_events,
        key=lambda item: (item.effective_date, item.available_at),
    )
    suspended_from: date | None = None
    result: set[date] = set()
    for event in events:
        if event.event_type == "suspension_day":
            if start <= event.effective_date <= end:
                result.add(event.effective_date)
        elif event.event_type == "suspension":
            suspended_from = event.effective_date
        elif event.event_type == "resumption" and suspended_from is not None:
            result.update(
                _trading_days(
                    max(start, suspended_from),
                    min(end, event.effective_date - timedelta(days=1)),
                )
            )
            suspended_from = None
    if suspended_from is not None and instrument.status in (
        ListingStatus.SUSPENDED,
        ListingStatus.DELISTED,
    ):
        result.update(_trading_days(max(start, suspended_from), end))
    return result


def _covered_trading_dates(
    metadata: CacheMetadata | None,
    start: date,
    end: date,
) -> set[date]:
    """从缓存元数据提取落在 ``[start, end]`` 内的"已成功查询过"交易日。

    与 :meth:`finboard_data.cache.CacheMetadata.covers` / 批量拉取的
    ``_cache_fetch_ranges`` 共用同一口径:``covered_ranges`` 加上 Bar 首尾
    天然区间都属于"已成功查询过"的日期,数据源在这些区间内合法地不返回
    Bar(停牌、上市前、退市后等)不会在覆盖率审计中被误判为缺口。
    """

    if metadata is None or start > end:
        return set()
    ranges = list(metadata.covered_ranges)
    if metadata.first_date is not None and metadata.last_date is not None:
        ranges.append((metadata.first_date, metadata.last_date))
    if not ranges:
        return set()
    covered: set[date] = set()
    for range_start, range_end in ranges:
        lo = max(start, range_start)
        hi = min(end, range_end)
        if lo > hi:
            continue
        try:
            covered.update(_trading_days(lo, hi))
        except Exception:
            # 日历不可用时退化为朴素日期枚举(包含周末),覆盖率会偏宽松;
            # 与 trading_days 抛 TradingCalendarError 不同,这里是审计侧
            # best-effort,不阻断发布流程。
            cursor = lo
            while cursor <= hi:
                covered.add(cursor)
                cursor += timedelta(days=1)
    return covered


def _bar_available_at(bar: Bar, instrument: ReleasedInstrument) -> datetime:
    return _timestamp_available_at(bar.timestamp, bar.period, instrument)


def _timestamp_available_at(
    timestamp: datetime,
    period: BarPeriod,
    instrument: ReleasedInstrument | Market,
) -> datetime:
    market = instrument.market if isinstance(instrument, ReleasedInstrument) else instrument
    if period is not BarPeriod.D1:
        if timestamp.tzinfo is None:
            raise ReleaseIntegrityError("冻结 Bar timestamp 必须带时区")
        return timestamp
    if market in (Market.A_SHARE, Market.FUTURE):
        local_time = time(15, 30)
        timezone = ZoneInfo("Asia/Shanghai")
    elif market is Market.HK:
        local_time = time(16, 30)
        timezone = ZoneInfo("Asia/Hong_Kong")
    elif market is Market.US:
        local_time = time(16, 30)
        timezone = ZoneInfo("America/New_York")
    else:  # pragma: no cover - Market 是封闭枚举
        raise ReleaseCapabilityError(f"没有 {market.value} 的日线 available_at 规则")
    return datetime.combine(timestamp.date(), local_time, tzinfo=timezone).astimezone(UTC)


def _weekdays(start: date, end: date) -> set[date]:
    if start > end:
        return set()
    result: set[date] = set()
    current = start
    while current <= end:
        if current.weekday() < 5:
            result.add(current)
        current += timedelta(days=1)
    return result


def _build_capabilities(
    instruments: list[ReleasedInstrument],
    required: tuple[str, ...],
) -> list[AssetCapability]:
    keys = {
        InstrumentType.STOCK.value,
        InstrumentType.CONVERTIBLE.value,
        InstrumentType.FUTURES.value,
        *(f"etf:{category.value}" for category in EtfCategory),
        *(item.capability_key for item in instruments),
        *required,
    }
    result: list[AssetCapability] = []
    for key in sorted(keys):
        members = [item for item in instruments if item.capability_key == key]
        ready_count = sum(item.ready for item in members)
        missing: list[str] = []
        if not members:
            missing.append("no_instruments")
        for item in members:
            if not item.ready:
                missing.append(f"{item.code}:{','.join(item.issues)}")
        status = (
            CapabilityStatus.READY
            if members and ready_count == len(members)
            else CapabilityStatus.INCOMPLETE
        )
        result.append(
            AssetCapability(
                key=key,
                status=status,
                symbol_count=len(members),
                ready_count=ready_count,
                missing_requirements=tuple(missing),
            )
        )
    return result


def _coverage_summary(instruments: list[ReleasedInstrument]) -> dict[str, object]:
    categories: dict[str, int] = {}
    asset_classes: dict[str, int] = {}
    markets: dict[str, int] = {}
    listing_boards: dict[str, int] = {}
    for item in instruments:
        categories[item.category] = categories.get(item.category, 0) + 1
        asset_classes[item.asset_class.value] = asset_classes.get(item.asset_class.value, 0) + 1
        markets[item.market.value] = markets.get(item.market.value, 0) + 1
        listing_boards[item.listing_board] = listing_boards.get(item.listing_board, 0) + 1
    return {
        "categories": categories,
        "asset_classes": asset_classes,
        "markets": markets,
        "listing_boards": listing_boards,
        "missing_sessions": sum(item.missing_sessions for item in instruments),
        "suspended_sessions": sum(item.suspended_sessions for item in instruments),
        # issue #386:anomaly_count 只含 OHLCV 异常;重复与 lifecycle 独立
        # 聚合可见。
        "anomaly_count": sum(item.anomaly_count for item in instruments),
        "duplicate_count": sum(item.duplicate_count for item in instruments),
        "pre_list_bars": sum(item.pre_list_bars for item in instruments),
        "post_delist_bars": sum(item.post_delist_bars for item in instruments),
        "name_history_records": sum(len(item.name_history) for item in instruments),
        "lifecycle_event_records": sum(len(item.lifecycle_events) for item in instruments),
    }


def _validate_schema_compatibility(
    previous: ResearchDatasetRelease | None,
    spec: DatasetReleaseSpec,
) -> None:
    if previous is None:
        return
    if (
        previous.dataset_name == spec.dataset_name
        and previous.source == spec.source
        and previous.schema_version == spec.schema_version
        and previous.fields != spec.fields
    ):
        raise DatasetReleaseQualityError("字段集合发生变化但 schema_version 未递增")


def _assert_same_release_identity(
    release: ResearchDatasetRelease,
    spec: DatasetReleaseSpec,
    instruments: Sequence[ReleaseInstrumentSpec],
) -> None:
    actual = (
        release.release_id,
        release.dataset_name,
        release.source,
        release.version,
        release.schema_version,
        release.start_date,
        release.end_date,
        release.period,
        release.adjustment,
        release.fields,
        release.dataset_kind.value,
        release.availability_rules,
        release.code_version,
        release.known_limitations,
        tuple(cast(list[str], release.quality_report.get("required_capabilities", []))),
        str(release.quality_report.get("minimum_symbol_coverage", "")),
        str(release.quality_report.get("minimum_release_coverage", "")),
    )
    expected = (
        spec.release_id,
        spec.dataset_name,
        spec.source,
        spec.version,
        spec.schema_version,
        spec.start_date,
        spec.end_date,
        spec.period,
        spec.adjustment,
        spec.fields,
        spec.dataset_kind.value,
        spec.availability_rules,
        spec.code_version,
        spec.known_limitations,
        spec.required_capabilities,
        str(spec.minimum_symbol_coverage),
        str(spec.minimum_release_coverage),
    )
    if actual != expected:
        raise ImmutableReleaseError(f"release_id={spec.release_id} 已存在且规格不同,禁止覆盖")
    if {(item.code, item.market, item.index_return_basis) for item in release.instruments} != {
        (item.code, item.market, _index_return_basis(item) if spec.dataset_kind is ReleaseDatasetKind.BARS else None)
        for item in instruments
    }:
        raise ImmutableReleaseError(f"release_id={spec.release_id} 已存在且标的范围不同,禁止覆盖")


def _validate_index_return_basis(instrument_type: InstrumentType, basis: str | None) -> None:
    if basis is not None and (instrument_type is not InstrumentType.INDEX or basis != DAILY_CLOSE_TOTAL_RETURN):
        raise ValueError("invalid_index_return_basis")


def _index_return_basis(instrument: ReleaseInstrumentSpec) -> str | None:
    if instrument.instrument_type is InstrumentType.INDEX and instrument.code in CSI_TOTAL_RETURN_CODES:
        return DAILY_CLOSE_TOTAL_RETURN
    return instrument.index_return_basis

def _release_checksum(release: ResearchDatasetRelease) -> str:
    payload = release.as_dict()
    payload["release_checksum"] = ""
    # 向后兼容(issue #187):旧 manifest 没有 dataset_kind 字段;bars 发布
    # 保持不含该字段的 checksum,使既有冻结发布仍可通过完整性校验。
    if release.dataset_kind is ReleaseDatasetKind.BARS:
        payload.pop("dataset_kind", None)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_manifest(staging: Path, release: ResearchDatasetRelease) -> None:
    path = staging / RELEASE_MANIFEST_FILENAME
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(
            release.as_dict(),
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _cache_path(
    root: Path,
    code: str,
    period: BarPeriod,
    adjustment: str,
) -> Path:
    if not _SAFE_SYMBOL.fullmatch(code):
        raise DatasetReleaseError(f"非法标的代码: {code}")
    if adjustment not in _VALID_ADJUSTMENTS:
        raise DatasetReleaseError(f"非法复权方式: {adjustment}")
    path = (root / f"{code}_{period.value}_{adjustment}.parquet").resolve()
    if not path.is_relative_to(root.resolve()):
        raise DatasetReleaseError("缓存路径越界")
    return path


@cache
def _safe_release_artifact_cached(
    root_str: str, relative_path: str
) -> tuple[str, bool]:
    """resolve + 越界 + 存在检查的缓存体(#450 追续)。

    ``(root, relative)`` 的 resolve/realpath/is_file 在 Windows 上每次
    ~1ms 且全在事件循环线程,逐标的 x 逐期访问下是几十万次系统调用风暴;
    发布工件不可变,首查后缓存即安全。
    """
    root = Path(root_str)
    path = (root / relative_path).resolve()
    ok = path.is_relative_to(root.resolve()) and path.is_file()
    return str(path), ok


def _safe_release_artifact(root: Path, relative_path: str) -> Path:
    path_str, ok = _safe_release_artifact_cached(str(root), relative_path)
    if not ok:
        raise ReleaseIntegrityError(f"发布文件不存在或路径越界: {relative_path}")
    return Path(path_str)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "DAILY_METRICS_FIELDS",
    "FINANCIAL_INDICATORS_FIELDS",
    "RELEASE_FIELDS",
    "RELEASE_KINDS",
    "RELEASE_MANIFEST_FILENAME",
    "RELEASE_SCHEMA_VERSION",
    "RESEARCH_ETF_CATALOG",
    "AssetCapability",
    "CapabilityStatus",
    "DatasetQualityStatus",
    "DatasetReleaseError",
    "DatasetReleaseQualityError",
    "DatasetReleaseSpec",
    "ExecutionMetadata",
    "FrozenDatasetReleaseBuilder",
    "FrozenReleaseProvider",
    "ImmutableReleaseError",
    "PointInTimeBar",
    "PointInTimePrice",
    "ReleaseCapabilityError",
    "ReleaseDatasetKind",
    "ReleaseInstrumentSpec",
    "ReleaseIntegrityError",
    "ReleaseLifecycleEvent",
    "ReleasedInstrument",
    "ResearchDataReleaseSource",
    "ResearchDatasetRelease",
    "ResearchEtfCatalogEntry",
    "default_execution_metadata",
    "load_dataset_release",
    "research_etf_catalog_entry",
    "verify_dataset_release",
]
