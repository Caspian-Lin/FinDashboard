"""冻结列的中文释义。字段集合来自数据目录和实际 Parquet,不维护第二份名单。"""

from __future__ import annotations

from finboard_data.releases import FINANCIAL_INDICATORS_FIELDS

_LABELS = {
    "symbol": "标的代码", "name": "名称", "exchange": "交易所", "market": "市场",
    "list_status": "上市状态", "list_date": "上市日", "delist_date": "退市日",
    "industry": "所属行业", "suspend_type": "停复牌类型", "suspend_timing": "停牌时段",
    "suspend_kind": "停牌类别",
    "timestamp": "行情日期", "available_at": "可见时间", "observed_at": "采集时间",
    "source": "来源", "trade_date": "交易日", "open": "开盘", "high": "最高", "low": "最低",
    "close": "收盘", "volume": "成交量", "amount": "成交额", "turnover_rate": "换手率",
    "turnover_rate_free": "自由流通换手率", "volume_ratio": "量比", "pe": "市盈率",
    "pe_ttm": "滚动市盈率", "pb": "市净率", "ps": "市销率", "ps_ttm": "滚动市销率",
    "dividend_yield": "股息率", "dividend_yield_ttm": "滚动股息率", "total_shares": "总股本",
    "float_shares": "流通股本", "free_shares": "自由流通股本", "total_market_cap": "总市值",
    "circulating_market_cap": "流通市值", "limit_status": "涨跌停状态",
    "announcement_date": "公告日", "report_period": "报告期", "update_flag": "修订标记",
    "formal_announcement_date": "正式公告日", "report_type": "报表类型", "comp_type": "公司类型",
    "eps": "每股收益", "basic_eps": "基本每股收益", "diluted_eps": "稀释每股收益",
    "book_value_per_share": "每股净资产", "operating_cash_flow_per_share": "每股经营现金流",
    "return_on_equity": "净资产收益率", "weighted_return_on_equity": "加权净资产收益率",
    "gross_profit_margin": "毛利率", "net_profit_margin": "净利率", "debt_to_assets": "资产负债率",
    "revenue_yoy": "营收同比", "net_profit_yoy": "净利润同比", "operating_cash_flow_yoy": "经营现金流同比",
    "operating_revenue_yoy": "营业收入同比", "basic_eps_yoy": "每股收益同比",
    "deducted_netprofit_yoy": "扣非净利同比", "operating_profit_yoy": "营业利润同比",
    "revenue_yoy_q": "单季营收同比", "revenue_qoq": "单季营收环比",
    "netprofit_yoy_q": "单季净利润同比", "netprofit_qoq": "单季净利润环比",
    "return_on_assets": "总资产收益率", "return_on_assets_np": "总资产净利率",
    "roe_deducted": "扣非净资产收益率", "roic": "投入资本回报率", "roe_q": "单季净资产收益率",
    "return_on_assets_q": "单季总资产收益率", "grossprofit_margin_q": "单季毛利率",
    "netprofit_margin_q": "单季净利率", "expense_to_revenue": "费用占营收比",
    "inventory_turnover": "存货周转率", "receivables_turnover": "应收账款周转率",
    "current_assets_turnover": "流动资产周转率", "fixed_assets_turnover": "固定资产周转率",
    "total_assets_turnover": "总资产周转率", "current_ratio": "流动比率", "quick_ratio": "速动比率",
    "debt_to_equity": "产权比率", "interest_coverage": "利息保障倍数", "equity_multiplier": "权益乘数",
    "ocf_to_revenue": "经营现金流占营收比", "ocf_to_debt": "经营现金流占负债比",
    "underlying_symbol": "正股代码", "underlying_close": "正股收盘价",
    "conversion_price": "转股价", "conversion_value": "转股价值", "conversion_premium": "转股溢价率",
    "security_name": "证券名称", "taxonomy": "行业分类口径", "effective_from": "生效日",
    "effective_to": "失效日", "is_current": "当前分类", "up_limit": "涨停价", "down_limit": "跌停价",
    "suspension_events": "停牌事件", "adj_factor": "复权因子", "action_type": "权益事件",
    "record_date": "登记日", "ex_date": "除权日", "pay_date": "派息日", "listing_date": "上市日",
    "cash_per_share_pre_tax": "每股税前派息", "bonus_per_share": "每股送股",
    "capitalization_per_share": "每股转增", "subscription_start": "认购起始日",
    "subscription_end": "认购截止日", "subscription_price": "认购价格", "rights_per_share": "每股配股",
    "evidence_status": "证据状态", "evidence_url": "证据链接", "div_proc": "分红进度",
    "stk_div": "每股送转", "stk_bo_rate": "每股送股", "stk_co_rate": "每股转增",
    "cash_div": "每股税后分红", "cash_div_tax": "每股税前分红", "div_listdate": "红股上市日",
    "imp_ann_date": "实施公告日", "total_revenue": "营业总收入", "revenue": "营业收入",
    "int_income": "利息收入", "int_exp": "利息支出", "fv_value_chg_gain": "公允价值变动收益",
    "invest_income": "投资收益", "total_cogs": "营业总成本", "oper_cost": "营业成本",
    "biz_tax_surchg": "税金及附加", "sell_exp": "销售费用", "admin_exp": "管理费用",
    "fin_exp": "财务费用", "rd_exp": "研发费用", "assets_impair_loss": "资产减值损失",
    "operate_profit": "营业利润", "non_oper_income": "营业外收入", "non_oper_exp": "营业外支出",
    "total_profit": "利润总额", "income_tax": "所得税", "n_income": "净利润",
    "n_income_attr_p": "归母净利润", "minority_gain": "少数股东损益", "oth_compr_income": "其他综合收益",
    "t_compr_income": "综合收益总额", "compr_inc_attr_p": "归母综合收益",
    "ebit": "息税前利润", "ebitda": "息税折旧摊销前利润", "distable_profit": "可分配利润",
    "continued_net_profit": "持续经营净利润", "total_share": "总股本", "money_cap": "货币资金",
    "trading_fl": "交易性金融负债", "notes_receiv": "应收票据", "accounts_receiv": "应收账款",
    "oth_receiv": "其他应收款", "prepayment": "预付款项", "inventories": "存货",
    "total_cur_assets": "流动资产合计", "lt_eqt_invest": "长期股权投资", "fix_assets": "固定资产",
    "cip": "在建工程", "intan_assets": "无形资产", "goodwill": "商誉",
    "defer_tax_assets": "递延所得税资产", "total_nca": "非流动资产合计", "total_assets": "资产总计",
    "st_borr": "短期借款", "notes_payable": "应付票据", "acct_payable": "应付账款",
    "adv_receipts": "预收款项", "contract_liab": "合同负债", "payroll_payable": "应付职工薪酬",
    "taxes_payable": "应交税费", "non_cur_liab_due_1y": "一年内到期非流动负债",
    "oth_cur_liab": "其他流动负债", "total_cur_liab": "流动负债合计", "lt_borr": "长期借款",
    "bond_payable": "应付债券", "total_ncl": "非流动负债合计", "total_liab": "负债合计",
    "cap_rese": "资本公积", "surplus_rese": "盈余公积", "undistr_porfit": "未分配利润",
    "treasury_share": "库存股", "minority_int": "少数股东权益",
    "total_hldr_eqy_exc_min_int": "归母股东权益", "total_hldr_eqy_inc_min_int": "股东权益合计",
    "net_profit": "净利润", "finan_exp": "财务费用", "c_fr_sale_sg": "销售收现",
    "recp_tax_rends": "收到的税费返还", "c_inf_fr_operate_a": "经营现金流入",
    "c_paid_goods_s": "采购付现", "c_paid_to_for_empl": "支付给职工的现金",
    "c_paid_for_taxes": "支付税费", "oth_cash_pay_oper_act": "其他经营现金支出",
    "st_cash_out_act": "经营现金流出", "n_cashflow_act": "经营现金流净额",
    "c_recp_return_invest": "收回投资收到的现金", "n_recp_disp_fiolta": "处置长期资产收现净额",
    "stot_inflows_inv_act": "投资现金流入", "c_pay_acq_const_fiolta": "购建长期资产付现",
    "c_paid_invest": "投资付现", "stot_out_inv_act": "投资现金流出", "n_cashflow_inv_act": "投资现金流净额",
    "c_recp_borrow": "取得借款收现", "proc_issue_bonds": "发行债券收现",
    "stot_cash_in_fnc_act": "筹资现金流入", "c_prepay_amt_borr": "偿债付现",
    "c_pay_dist_dpcp_int_exp": "分配股利、利润或付息", "incl_dvd_profit_paid_sc_ms": "子公司付少数股东股利",
    "stot_cashout_fnc_act": "筹资现金流出", "n_cash_flows_fnc_act": "筹资现金流净额",
    "eff_fx_flu_cash": "汇率变动影响", "n_incr_cash_cash_equ": "现金及等价物净增加",
    "c_cash_equ_beg_period": "期初现金及等价物", "c_cash_equ_end_period": "期末现金及等价物",
    "free_cashflow": "自由现金流", "depr_fa_coga_dpba": "折旧折耗", "amort_intang_assets": "无形资产摊销",
    "credit_impa_loss": "信用减值损失", "loss_fv_chg": "公允价值变动损失", "invest_loss": "投资损失",
}
for _level in (1, 2, 3):
    _LABELS[f"level{_level}_name"] = f"{_level}级行业名称"
    _LABELS[f"level{_level}_code"] = f"{_level}级行业代码"

_PER_SHARE = {"eps", "basic_eps", "diluted_eps", "book_value_per_share",
              "operating_cash_flow_per_share", "cash_div", "cash_div_tax", "cash_per_share_pre_tax"}
_MULTIPLE = {"pe", "pe_ttm", "pb", "ps", "ps_ttm", "volume_ratio", "current_ratio",
             "quick_ratio", "equity_multiplier", "interest_coverage", "debt_to_equity"}
_RATIO = set(FINANCIAL_INDICATORS_FIELDS) | {
    "turnover_rate", "turnover_rate_free", "dividend_yield", "dividend_yield_ttm", "conversion_premium",
}


def field_label(key: str) -> str:
    return _LABELS.get(key, key)


def field_unit(key: str, kind: str, market: str, instrument_type: str) -> str:
    if key in {"announcement_date", "report_period", "update_flag", "comp_type", "report_type",
               "formal_announcement_date", "observed_at", "available_at", "source"}:
        return ""
    if key in _PER_SHARE:
        return "元/股"
    if key in _MULTIPLE:
        return "倍"
    if key.endswith("_turnover"):
        return "次"
    if key in _RATIO:
        return "比例 (1 = 100%)"
    if key in {"float_shares", "total_shares", "free_shares"}:
        return "股"
    if key == "volume":
        return {"stock": "股", "etf": "份", "futures": "张", "convertible": "张"}.get(instrument_type, "源单位")
    if kind in {"income_statements", "balance_sheets", "cashflow_statements"}:
        return "元"
    if key in {"open", "high", "low", "close"} and instrument_type == "index":
        return "点"
    if key in {"open", "close", "high", "low", "amount", "total_market_cap", "circulating_market_cap",
               "conversion_price", "conversion_value", "underlying_close", "up_limit", "down_limit"}:
        return {"a_share": "元", "future": "元", "hk": "港元", "us": "美元"}.get(market, "")
    return ""
