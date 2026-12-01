-- FinDashboard 首发 PostgreSQL 结构。后续结构变更请使用新 revision。

CREATE TABLE public.accounts (
    id bigint NOT NULL,
    account_id character varying(64) NOT NULL,
    broker_kind character varying(16) NOT NULL,
    total_asset numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    cash numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    frozen_cash numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    margin_used numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.accounts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.accounts_id_seq OWNED BY public.accounts.id;

CREATE TABLE public.audit_logs (
    id bigint NOT NULL,
    actor character varying(64) NOT NULL,
    action character varying(32) NOT NULL,
    target character varying(128),
    payload text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.audit_logs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.audit_logs_id_seq OWNED BY public.audit_logs.id;

CREATE TABLE public.background_jobs (
    id bigint NOT NULL,
    job_id character varying(48) NOT NULL,
    kind character varying(32) NOT NULL,
    queue character varying(32) NOT NULL,
    status character varying(24) NOT NULL,
    priority integer NOT NULL,
    payload json NOT NULL,
    payload_checksum character varying(64) NOT NULL,
    idempotency_key character varying(128) NOT NULL,
    progress_total integer NOT NULL,
    progress_done integer NOT NULL,
    phase character varying(256),
    result_ref character varying(128),
    error_code character varying(64),
    error_summary text,
    attempt integer NOT NULL,
    max_attempts integer NOT NULL,
    worker_id character varying(64),
    heartbeat_at timestamp with time zone,
    lease_until timestamp with time zone,
    requested_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    archived_at timestamp with time zone,
    timing json
);

CREATE SEQUENCE public.background_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.background_jobs_id_seq OWNED BY public.background_jobs.id;

CREATE TABLE public.backtest_grid_runs (
    id bigint NOT NULL,
    grid_id character varying(48) NOT NULL,
    idempotency_key character varying(128) NOT NULL,
    combos_checksum character varying(64) NOT NULL,
    strategy character varying(64) NOT NULL,
    symbols json NOT NULL,
    start character varying(16) NOT NULL,
    "end" character varying(16) NOT NULL,
    capital numeric(20,4) NOT NULL,
    adjust character varying(8) NOT NULL,
    base_params json NOT NULL,
    selection json DEFAULT '{}'::json NOT NULL,
    combos json DEFAULT '[]'::json NOT NULL,
    combo_count integer DEFAULT 0 NOT NULL,
    max_combos integer DEFAULT 20 NOT NULL,
    requested_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.backtest_grid_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.backtest_grid_runs_id_seq OWNED BY public.backtest_grid_runs.id;

CREATE TABLE public.backtest_runs (
    id bigint NOT NULL,
    strategy character varying(64) NOT NULL,
    symbols json NOT NULL,
    start character varying(16) NOT NULL,
    "end" character varying(16) NOT NULL,
    capital numeric(20,4) NOT NULL,
    adjust character varying(8) DEFAULT 'qfq'::character varying NOT NULL,
    params json NOT NULL,
    metrics json NOT NULL,
    equity_curve json NOT NULL,
    fills json NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    selection json DEFAULT '{}'::json NOT NULL,
    dataset_versions json DEFAULT '{}'::json NOT NULL,
    factor_version character varying(32),
    selection_snapshots json DEFAULT '[]'::json NOT NULL,
    matching_model json DEFAULT '{}'::json NOT NULL,
    asset_rules json,
    fee_assumptions json DEFAULT '{}'::json NOT NULL,
    benchmark_config json DEFAULT '{}'::json NOT NULL
);

CREATE SEQUENCE public.backtest_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.backtest_runs_id_seq OWNED BY public.backtest_runs.id;

CREATE TABLE public.bond_metadata (
    id bigint NOT NULL,
    code character varying(20) NOT NULL,
    face_value numeric(20,4) DEFAULT '100'::numeric NOT NULL,
    coupon_rate numeric(28,8),
    coupon_frequency character varying(16) DEFAULT 'annual'::character varying NOT NULL,
    issue_date date,
    maturity_date date,
    issuer character varying(100),
    credit_rating character varying(16),
    credit_entity_type character varying(32),
    duration_years numeric(28,8),
    yield_to_maturity numeric(28,8),
    source character varying(32) DEFAULT 'manual'::character varying NOT NULL,
    dataset_version character varying(128) DEFAULT 'v1'::character varying NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.bond_metadata_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.bond_metadata_id_seq OWNED BY public.bond_metadata.id;

CREATE TABLE public.continuous_futures_rules (
    id bigint NOT NULL,
    series_id character varying(16) NOT NULL,
    roll_method character varying(16) NOT NULL,
    adjustment_method character varying(16) NOT NULL,
    roll_day_offset integer DEFAULT 0 NOT NULL,
    active boolean DEFAULT true NOT NULL,
    rule_version character varying(16) DEFAULT 'v1'::character varying NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.continuous_futures_rules_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.continuous_futures_rules_id_seq OWNED BY public.continuous_futures_rules.id;

CREATE TABLE public.convertible_metadata (
    id bigint NOT NULL,
    code character varying(20) NOT NULL,
    underlying_stock_code character varying(20) NOT NULL,
    conversion_price numeric(20,4) NOT NULL,
    conversion_ratio numeric(28,8),
    conversion_premium numeric(28,8),
    issue_date date,
    maturity_date date,
    coupon_schedule json DEFAULT '[]'::json NOT NULL,
    redemption_yield numeric(28,8),
    forced_redeem_trigger numeric(28,8),
    put_back_trigger numeric(28,8),
    downward_revision_trigger numeric(28,8),
    source character varying(32) DEFAULT 'manual'::character varying NOT NULL,
    dataset_version character varying(128) DEFAULT 'v1'::character varying NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    rating character varying(16)
);

CREATE SEQUENCE public.convertible_metadata_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.convertible_metadata_id_seq OWNED BY public.convertible_metadata.id;

CREATE TABLE public.data_backfill_request_items (
    id bigint NOT NULL,
    request_id character varying(32) NOT NULL,
    dataset character varying(32) NOT NULL,
    source character varying(32) NOT NULL,
    adjustment character varying(8) NOT NULL,
    action character varying(24) NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    symbols json NOT NULL,
    status character varying(16) NOT NULL,
    estimated_requests integer NOT NULL,
    batch_ids json NOT NULL,
    release_id character varying(128),
    accepted_rows bigint NOT NULL,
    rejected_rows bigint NOT NULL,
    error_code character varying(64),
    error_summary text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    universe_filters json DEFAULT '{}'::json NOT NULL,
    missing_ranges json DEFAULT '[]'::json NOT NULL,
    repair_symbols json DEFAULT '[]'::json NOT NULL
);

CREATE SEQUENCE public.data_backfill_request_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.data_backfill_request_items_id_seq OWNED BY public.data_backfill_request_items.id;

CREATE TABLE public.data_backfill_requests (
    id bigint NOT NULL,
    request_id character varying(32) NOT NULL,
    idempotency_key character varying(128) NOT NULL,
    fingerprint character varying(64) NOT NULL,
    scope_checksum character varying(64) NOT NULL,
    status character varying(16) NOT NULL,
    spec json NOT NULL,
    plan json NOT NULL,
    reused_request_ids json NOT NULL,
    retry_of_request_id character varying(32),
    job_id character varying(48),
    release_ids json NOT NULL,
    blockers json NOT NULL,
    requested_by character varying(128) NOT NULL,
    actor_type character varying(16) NOT NULL,
    error_code character varying(64),
    error_summary text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone
);

CREATE SEQUENCE public.data_backfill_requests_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.data_backfill_requests_id_seq OWNED BY public.data_backfill_requests.id;

CREATE TABLE public.dataset_manifests (
    id bigint NOT NULL,
    dataset_name character varying(64) NOT NULL,
    source character varying(32) NOT NULL,
    version character varying(128) NOT NULL,
    start_date date,
    end_date date,
    row_count integer DEFAULT 0 NOT NULL,
    symbol_count integer DEFAULT 0 NOT NULL,
    coverage_pct numeric(28,8) DEFAULT '0'::numeric NOT NULL,
    gaps json DEFAULT '[]'::json NOT NULL,
    checksum character varying(64) DEFAULT ''::character varying NOT NULL,
    quality_status character varying(16) DEFAULT 'unknown'::character varying NOT NULL,
    quality_report json DEFAULT '{}'::json NOT NULL,
    published_at timestamp with time zone DEFAULT now() NOT NULL,
    code_version character varying(64) DEFAULT ''::character varying NOT NULL
);

CREATE SEQUENCE public.dataset_manifests_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.dataset_manifests_id_seq OWNED BY public.dataset_manifests.id;

CREATE TABLE public.etf_metadata (
    id bigint NOT NULL,
    code character varying(20) NOT NULL,
    fund_code character varying(20) NOT NULL,
    category character varying(32) NOT NULL,
    underlying_index character varying(32),
    underlying_asset_class character varying(16) DEFAULT 'equity'::character varying NOT NULL,
    management_fee_rate numeric(28,8),
    custody_fee_rate numeric(28,8),
    tracking_error numeric(28,8),
    inception_date date,
    listing_date date,
    delisting_date date,
    iopv_available boolean DEFAULT false NOT NULL,
    allows_t_plus_0 boolean DEFAULT false NOT NULL,
    dividend_policy character varying(16) DEFAULT 'cash'::character varying NOT NULL,
    source character varying(32) DEFAULT 'manual'::character varying NOT NULL,
    dataset_version character varying(128) DEFAULT 'v1'::character varying NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    execution_profile character varying(32),
    underlying_market character varying(16) DEFAULT 'domestic'::character varying NOT NULL,
    strategy_type character varying(16) DEFAULT 'index'::character varying NOT NULL,
    source_updated_at timestamp with time zone,
    rule_version character varying(32) DEFAULT ''::character varying NOT NULL,
    confidence numeric(28,8) DEFAULT '0'::numeric NOT NULL,
    review_status character varying(32) DEFAULT 'needs_review'::character varying NOT NULL,
    evidence json DEFAULT '[]'::json NOT NULL,
    manual_override boolean DEFAULT false NOT NULL,
    raw_payload json DEFAULT '{}'::json NOT NULL
);

CREATE TABLE public.etf_metadata_audits (
    id bigint NOT NULL,
    code character varying(20) NOT NULL,
    field_name character varying(32) NOT NULL,
    old_value text,
    new_value text,
    changed_by character varying(64) DEFAULT 'system'::character varying NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    changed_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.etf_metadata_audits_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.etf_metadata_audits_id_seq OWNED BY public.etf_metadata_audits.id;

CREATE SEQUENCE public.etf_metadata_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.etf_metadata_id_seq OWNED BY public.etf_metadata.id;

CREATE TABLE public.factor_experiments (
    id bigint NOT NULL,
    experiment_id character varying(32) NOT NULL,
    hypothesis text NOT NULL,
    factor_names json NOT NULL,
    dataset_release_id character varying(128) NOT NULL,
    dataset_release_checksum character varying(64) NOT NULL,
    feature_snapshot_id character varying(64) NOT NULL,
    plan json NOT NULL,
    comparison_group character varying(64) NOT NULL,
    status character varying(24) NOT NULL,
    validation_experiment_id character varying(32),
    result json,
    failure_reason text,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);

CREATE SEQUENCE public.factor_experiments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.factor_experiments_id_seq OWNED BY public.factor_experiments.id;

CREATE TABLE public.factor_feature_snapshots (
    id bigint NOT NULL,
    snapshot_id character varying(64) NOT NULL,
    dataset_release_id character varying(128),
    dataset_release_checksum character varying(64) NOT NULL,
    decision_at timestamp with time zone NOT NULL,
    published_at timestamp with time zone NOT NULL,
    framework_version character varying(32) NOT NULL,
    feature_names json NOT NULL,
    symbol_count integer NOT NULL,
    observation_count integer NOT NULL,
    code_version character varying(64) NOT NULL,
    checksum character varying(64) NOT NULL,
    payload json NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    source_run_id character varying(32)
);

CREATE SEQUENCE public.factor_feature_snapshots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.factor_feature_snapshots_id_seq OWNED BY public.factor_feature_snapshots.id;

CREATE TABLE public.factor_signals (
    id bigint NOT NULL,
    signal_id character varying(64) NOT NULL,
    factor_name character varying(64) NOT NULL,
    factor_version character varying(32) NOT NULL,
    feature_snapshot_id character varying(64) NOT NULL,
    feature_snapshot_checksum character varying(64) NOT NULL,
    candidate_universe_version character varying(128) NOT NULL,
    research_status character varying(24) NOT NULL,
    validation_experiment_id character varying(32),
    symbol_count integer NOT NULL,
    checksum character varying(64) NOT NULL,
    payload json NOT NULL,
    created_at timestamp with time zone NOT NULL
);

CREATE SEQUENCE public.factor_signals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.factor_signals_id_seq OWNED BY public.factor_signals.id;

CREATE TABLE public.factor_snapshots (
    decision_at timestamp with time zone NOT NULL,
    business_date date NOT NULL,
    effective_date date NOT NULL,
    source character varying(32) NOT NULL,
    dataset_versions json NOT NULL,
    factor_version character varying(32) NOT NULL,
    static_universe json NOT NULL,
    selected_symbols json NOT NULL,
    config json NOT NULL,
    status character varying(16) NOT NULL,
    skip_reason text,
    checksum character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL,
    warnings json DEFAULT '[]'::json NOT NULL
);

CREATE SEQUENCE public.factor_snapshots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.factor_snapshots_id_seq OWNED BY public.factor_snapshots.id;

CREATE TABLE public.factor_values (
    snapshot_id bigint NOT NULL,
    symbol character varying(20) NOT NULL,
    factor_name character varying(64) NOT NULL,
    factor_version character varying(32) NOT NULL,
    value numeric(28,8) NOT NULL,
    global_rank integer,
    industry_rank integer,
    industry_code character varying(32),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.factor_values_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.factor_values_id_seq OWNED BY public.factor_values.id;

CREATE TABLE public.fills (
    id bigint NOT NULL,
    fill_id character varying(64) NOT NULL,
    broker_fill_id character varying(64),
    client_order_id character varying(64) NOT NULL,
    broker_order_id character varying(64),
    symbol character varying(32) NOT NULL,
    side character varying(8) NOT NULL,
    position_side character varying(8) NOT NULL,
    quantity numeric(20,4) NOT NULL,
    price numeric(20,4) NOT NULL,
    commission numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    tax numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    filled_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    market character varying(16)
);

CREATE SEQUENCE public.fills_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.fills_id_seq OWNED BY public.fills.id;

CREATE TABLE public.futures_contracts (
    id bigint NOT NULL,
    contract_code character varying(32) NOT NULL,
    series_id character varying(16) NOT NULL,
    underlying_symbol character varying(32) NOT NULL,
    exchange character varying(16) NOT NULL,
    multiplier numeric(20,4) NOT NULL,
    margin_rate numeric(28,8) NOT NULL,
    price_limit_pct numeric(28,8) NOT NULL,
    price_tick numeric(20,4) NOT NULL,
    listing_date date,
    last_trade_date date,
    delivery_date date,
    delivery_method character varying(16) DEFAULT 'cash'::character varying NOT NULL,
    settle_price numeric(20,4),
    open_interest numeric(20,4),
    source character varying(32) DEFAULT 'manual'::character varying NOT NULL,
    dataset_version character varying(128) DEFAULT 'v1'::character varying NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.futures_contracts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.futures_contracts_id_seq OWNED BY public.futures_contracts.id;

CREATE TABLE public.instrument_lifecycle_events (
    id bigint NOT NULL,
    symbol character varying(32) NOT NULL,
    event_type character varying(32) NOT NULL,
    effective_date date NOT NULL,
    available_at timestamp with time zone NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    details json DEFAULT '{}'::json NOT NULL,
    observed_at timestamp with time zone,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.instrument_lifecycle_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.instrument_lifecycle_events_id_seq OWNED BY public.instrument_lifecycle_events.id;

CREATE TABLE public.instrument_names (
    id bigint NOT NULL,
    instrument_code character varying(20) NOT NULL,
    name character varying(100) NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.instrument_names_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.instrument_names_id_seq OWNED BY public.instrument_names.id;

CREATE TABLE public.instruments (
    id bigint NOT NULL,
    code character varying(20) NOT NULL,
    name character varying(100) DEFAULT ''::character varying NOT NULL,
    market character varying(16) NOT NULL,
    instrument_type character varying(16) NOT NULL,
    exchange character varying(16),
    list_date date,
    delist_date date,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    sector character varying(50),
    industry character varying(50),
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    missing_runs integer DEFAULT 0 NOT NULL,
    listing_board character varying(16) DEFAULT 'unknown'::character varying NOT NULL
);

CREATE SEQUENCE public.instruments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.instruments_id_seq OWNED BY public.instruments.id;

CREATE TABLE public.mcp_audit_events (
    id bigint NOT NULL,
    operation_id character varying(64) NOT NULL,
    tool_name character varying(128) NOT NULL,
    status character varying(24) NOT NULL,
    latency_ms integer NOT NULL,
    error_kind character varying(64),
    caller character varying(128),
    arguments_summary json NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.mcp_audit_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.mcp_audit_events_id_seq OWNED BY public.mcp_audit_events.id;

CREATE TABLE public.mcp_clients (
    id bigint NOT NULL,
    client_id character varying(32) NOT NULL,
    name character varying(64) NOT NULL,
    token_hash character varying(64) NOT NULL,
    token_prefix character varying(16) NOT NULL,
    scopes json NOT NULL,
    created_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone,
    expires_at timestamp with time zone,
    revoked_at timestamp with time zone
);

CREATE SEQUENCE public.mcp_clients_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.mcp_clients_id_seq OWNED BY public.mcp_clients.id;

CREATE TABLE public.orders (
    id bigint NOT NULL,
    client_order_id character varying(64) NOT NULL,
    broker_order_id character varying(64),
    account_id character varying(64) NOT NULL,
    broker_kind character varying(16) NOT NULL,
    strategy_id character varying(64),
    symbol character varying(32) NOT NULL,
    market character varying(16) NOT NULL,
    side character varying(8) NOT NULL,
    order_type character varying(8) NOT NULL,
    time_in_force character varying(8) NOT NULL,
    position_side character varying(8) NOT NULL,
    price numeric(20,4),
    quantity numeric(20,4) NOT NULL,
    filled_quantity numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    average_fill_price numeric(20,4),
    status character varying(24) NOT NULL,
    reject_reason character varying(32),
    reject_message text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    risk_checked_at timestamp with time zone,
    submitted_at timestamp with time zone,
    acknowledged_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.orders_id_seq OWNED BY public.orders.id;

CREATE TABLE public.positions (
    id bigint NOT NULL,
    account_id character varying(64) NOT NULL,
    symbol character varying(32) NOT NULL,
    position_side character varying(8) NOT NULL,
    source character varying(8) NOT NULL,
    total_quantity numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    available_quantity numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    frozen_quantity numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    average_price numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    market_value numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    unrealized_pnl numeric(20,4) DEFAULT '0'::numeric NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    market character varying(16)
);

CREATE SEQUENCE public.positions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.positions_id_seq OWNED BY public.positions.id;

CREATE TABLE public.reconciliation_logs (
    id bigint NOT NULL,
    account_id character varying(64) NOT NULL,
    snapshot_at timestamp with time zone DEFAULT now() NOT NULL,
    kind character varying(24) NOT NULL,
    key character varying(128) NOT NULL,
    local_state text,
    broker_state text,
    diff text,
    action_taken character varying(32),
    notes text
);

CREATE SEQUENCE public.reconciliation_logs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.reconciliation_logs_id_seq OWNED BY public.reconciliation_logs.id;

CREATE TABLE public.research_audit_events (
    id bigint NOT NULL,
    audit_id character varying(32) NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    actor character varying(128) NOT NULL,
    actor_type character varying(16) NOT NULL,
    source character varying(16) NOT NULL,
    client_id character varying(32),
    topic_id character varying(32),
    entry_id character varying(32),
    operation character varying(64) NOT NULL,
    entity_type character varying(32),
    entity_id character varying(64),
    outcome character varying(16) NOT NULL,
    result_code character varying(64),
    correlation json NOT NULL,
    params_summary json NOT NULL,
    params_digest character varying(64) NOT NULL,
    error_summary text,
    idempotency_key character varying(128),
    trust character varying(16) DEFAULT 'server_observed'::character varying NOT NULL,
    CONSTRAINT ck_research_audit_events_outcome CHECK (outcome IN ('succeeded', 'failed', 'rejected', 'denied')),
    CONSTRAINT ck_research_audit_events_trust CHECK (trust IN ('server_observed', 'client_declared'))
);

CREATE SEQUENCE public.research_audit_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_audit_events_id_seq OWNED BY public.research_audit_events.id;

CREATE TABLE public.research_balance_sheets (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    announcement_date date NOT NULL,
    report_period date NOT NULL,
    formal_announcement_date date,
    report_type character varying(16) NOT NULL,
    comp_type character varying(16) NOT NULL,
    update_flag character varying(16) NOT NULL,
    total_share numeric(28,8),
    money_cap numeric(28,8),
    trading_fl numeric(28,8),
    notes_receiv numeric(28,8),
    accounts_receiv numeric(28,8),
    oth_receiv numeric(28,8),
    prepayment numeric(28,8),
    inventories numeric(28,8),
    total_cur_assets numeric(28,8),
    lt_eqt_invest numeric(28,8),
    fix_assets numeric(28,8),
    cip numeric(28,8),
    intan_assets numeric(28,8),
    goodwill numeric(28,8),
    defer_tax_assets numeric(28,8),
    total_nca numeric(28,8),
    total_assets numeric(28,8),
    st_borr numeric(28,8),
    notes_payable numeric(28,8),
    acct_payable numeric(28,8),
    adv_receipts numeric(28,8),
    contract_liab numeric(28,8),
    payroll_payable numeric(28,8),
    taxes_payable numeric(28,8),
    non_cur_liab_due_1y numeric(28,8),
    oth_cur_liab numeric(28,8),
    total_cur_liab numeric(28,8),
    lt_borr numeric(28,8),
    bond_payable numeric(28,8),
    total_ncl numeric(28,8),
    total_liab numeric(28,8),
    cap_rese numeric(28,8),
    surplus_rese numeric(28,8),
    undistr_porfit numeric(28,8),
    treasury_share numeric(28,8),
    minority_int numeric(28,8),
    total_hldr_eqy_exc_min_int numeric(28,8),
    total_hldr_eqy_inc_min_int numeric(28,8),
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_balance_sheets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_balance_sheets_id_seq OWNED BY public.research_balance_sheets.id;

CREATE TABLE public.research_cashflow_statements (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    announcement_date date NOT NULL,
    report_period date NOT NULL,
    formal_announcement_date date,
    report_type character varying(16) NOT NULL,
    comp_type character varying(16) NOT NULL,
    update_flag character varying(16) NOT NULL,
    net_profit numeric(28,8),
    finan_exp numeric(28,8),
    c_fr_sale_sg numeric(28,8),
    recp_tax_rends numeric(28,8),
    c_inf_fr_operate_a numeric(28,8),
    c_paid_goods_s numeric(28,8),
    c_paid_to_for_empl numeric(28,8),
    c_paid_for_taxes numeric(28,8),
    oth_cash_pay_oper_act numeric(28,8),
    st_cash_out_act numeric(28,8),
    n_cashflow_act numeric(28,8),
    c_recp_return_invest numeric(28,8),
    n_recp_disp_fiolta numeric(28,8),
    stot_inflows_inv_act numeric(28,8),
    c_pay_acq_const_fiolta numeric(28,8),
    c_paid_invest numeric(28,8),
    stot_out_inv_act numeric(28,8),
    n_cashflow_inv_act numeric(28,8),
    c_recp_borrow numeric(28,8),
    proc_issue_bonds numeric(28,8),
    stot_cash_in_fnc_act numeric(28,8),
    c_prepay_amt_borr numeric(28,8),
    c_pay_dist_dpcp_int_exp numeric(28,8),
    incl_dvd_profit_paid_sc_ms numeric(28,8),
    stot_cashout_fnc_act numeric(28,8),
    n_cash_flows_fnc_act numeric(28,8),
    eff_fx_flu_cash numeric(28,8),
    n_incr_cash_cash_equ numeric(28,8),
    c_cash_equ_beg_period numeric(28,8),
    c_cash_equ_end_period numeric(28,8),
    free_cashflow numeric(28,8),
    depr_fa_coga_dpba numeric(28,8),
    amort_intang_assets numeric(28,8),
    credit_impa_loss numeric(28,8),
    loss_fv_chg numeric(28,8),
    invest_loss numeric(28,8),
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_cashflow_statements_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_cashflow_statements_id_seq OWNED BY public.research_cashflow_statements.id;

CREATE TABLE public.research_code_artifacts (
    id bigint NOT NULL,
    artifact_id character varying(32) NOT NULL,
    kind character varying(16) NOT NULL,
    name character varying(64) NOT NULL,
    commit character varying(40) NOT NULL,
    path character varying(160) NOT NULL,
    checksum character varying(32) NOT NULL,
    status character varying(16) NOT NULL,
    created_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    promotion_status character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    validation_experiment_id character varying(32),
    screen_run_id character varying(96),
    promotion_evidence json,
    promoted_at timestamp with time zone,
    retired_at timestamp with time zone
);

CREATE SEQUENCE public.research_code_artifacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_code_artifacts_id_seq OWNED BY public.research_code_artifacts.id;

CREATE TABLE public.research_code_runs (
    id bigint NOT NULL,
    run_id character varying(32) NOT NULL,
    job_id character varying(48),
    kind character varying(16) NOT NULL,
    name character varying(64) NOT NULL,
    commit character varying(40) NOT NULL,
    code_checksum character varying(64) NOT NULL,
    artifact_id character varying(32),
    dataset_release_ids json DEFAULT '[]'::json NOT NULL,
    dataset_release_checksums json DEFAULT '{}'::json NOT NULL,
    decision_at timestamp with time zone NOT NULL,
    params json,
    image character varying(128) NOT NULL,
    image_digest character varying(160) NOT NULL,
    mount_manifest_checksum character varying(64),
    scores_checksum character varying(64),
    status character varying(16) NOT NULL,
    error_code character varying(64),
    error_summary text,
    exit_code integer,
    timed_out boolean DEFAULT false NOT NULL,
    oom_killed boolean DEFAULT false NOT NULL,
    usage json,
    metrics json,
    artifact_dir character varying(260) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    output_snapshot_id character varying(64),
    mode character varying(16) DEFAULT 'factor'::character varying NOT NULL
);

CREATE SEQUENCE public.research_code_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_code_runs_id_seq OWNED BY public.research_code_runs.id;

CREATE TABLE public.research_daily_metrics (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    trade_date date NOT NULL,
    close numeric(28,8),
    turnover_rate numeric(28,8),
    turnover_rate_free numeric(28,8),
    volume_ratio numeric(28,8),
    pe numeric(28,8),
    pe_ttm numeric(28,8),
    pb numeric(28,8),
    ps numeric(28,8),
    ps_ttm numeric(28,8),
    dividend_yield numeric(28,8),
    dividend_yield_ttm numeric(28,8),
    total_shares numeric(28,8),
    float_shares numeric(28,8),
    free_shares numeric(28,8),
    total_market_cap numeric(28,8),
    circulating_market_cap numeric(28,8),
    limit_status integer,
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_daily_metrics_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_daily_metrics_id_seq OWNED BY public.research_daily_metrics.id;

CREATE TABLE public.research_dataset_release_instruments (
    id bigint NOT NULL,
    release_id character varying(128) NOT NULL,
    code character varying(32) NOT NULL,
    name character varying(100) NOT NULL,
    market character varying(32) NOT NULL,
    instrument_type character varying(32) NOT NULL,
    asset_class character varying(32) NOT NULL,
    exchange character varying(16),
    listing_board character varying(32) NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    row_count bigint NOT NULL,
    expected_sessions integer NOT NULL,
    missing_sessions integer NOT NULL,
    suspended_sessions integer NOT NULL,
    anomaly_count integer NOT NULL,
    duplicate_count integer NOT NULL,
    coverage_pct numeric(28,8) NOT NULL,
    ready boolean NOT NULL,
    issues json NOT NULL,
    list_date date,
    delist_date date,
    status character varying(16) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.research_dataset_release_instruments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_dataset_release_instruments_id_seq OWNED BY public.research_dataset_release_instruments.id;

CREATE TABLE public.research_dataset_releases (
    id bigint NOT NULL,
    release_id character varying(128) NOT NULL,
    dataset_name character varying(64) NOT NULL,
    source character varying(32) NOT NULL,
    version character varying(128) NOT NULL,
    schema_version character varying(32) NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    period character varying(8) NOT NULL,
    adjustment character varying(8) NOT NULL,
    code_version character varying(64) NOT NULL,
    metadata_version character varying(32) NOT NULL,
    symbol_count integer NOT NULL,
    row_count bigint NOT NULL,
    coverage_pct numeric(28,8) NOT NULL,
    quality_status character varying(16) NOT NULL,
    capabilities json NOT NULL,
    quality_report json NOT NULL,
    known_limitations json NOT NULL,
    storage_uri text NOT NULL,
    release_checksum character varying(64) NOT NULL,
    manifest json NOT NULL,
    published_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.research_dataset_releases_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_dataset_releases_id_seq OWNED BY public.research_dataset_releases.id;

CREATE TABLE public.research_dividends (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    announcement_date date NOT NULL,
    report_period date NOT NULL,
    div_proc character varying(32) NOT NULL,
    stk_div numeric(28,8),
    stk_bo_rate numeric(28,8),
    stk_co_rate numeric(28,8),
    cash_div numeric(28,8),
    cash_div_tax numeric(28,8),
    record_date date,
    ex_date date,
    pay_date date,
    div_listdate date,
    imp_ann_date date,
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_dividends_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_dividends_id_seq OWNED BY public.research_dividends.id;

CREATE TABLE public.research_experiments (
    id bigint NOT NULL,
    experiment_id character varying(32) NOT NULL,
    hypothesis text NOT NULL,
    version_stamp json NOT NULL,
    version_checksum character varying(64) NOT NULL,
    plan json NOT NULL,
    thresholds json NOT NULL,
    robustness json NOT NULL,
    strategy_params_space json DEFAULT '{}'::json NOT NULL,
    status character varying(16) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    frozen_at timestamp with time zone NOT NULL,
    finalized_at timestamp with time zone,
    trials_used integer DEFAULT 0 NOT NULL,
    final_test_unsealed boolean DEFAULT false NOT NULL,
    rejection_reason text,
    supersedes_id character varying(32),
    notes text DEFAULT ''::text NOT NULL
);

CREATE SEQUENCE public.research_experiments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_experiments_id_seq OWNED BY public.research_experiments.id;

CREATE TABLE public.research_factor_series (
    id bigint NOT NULL,
    series_id character varying(20) NOT NULL,
    series_key character varying(64) NOT NULL,
    code_artifact character varying(64) NOT NULL,
    code_commit character varying(40) NOT NULL,
    kind character varying(32) NOT NULL,
    release_id character varying(128) NOT NULL,
    dataset_release_ids jsonb NOT NULL,
    params jsonb NOT NULL,
    window_start date NOT NULL,
    window_end date NOT NULL,
    dates jsonb NOT NULL,
    content_checksum character varying(64) NOT NULL,
    quality jsonb,
    source_run_id character varying(32),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    artifact_relpath character varying(260) NOT NULL
);

CREATE SEQUENCE public.research_factor_series_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_factor_series_id_seq OWNED BY public.research_factor_series.id;

CREATE TABLE public.research_financial_indicators (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    announcement_date date NOT NULL,
    report_period date NOT NULL,
    update_flag character varying(16) NOT NULL,
    eps numeric(28,8),
    diluted_eps numeric(28,8),
    book_value_per_share numeric(28,8),
    operating_cash_flow_per_share numeric(28,8),
    return_on_equity numeric(28,8),
    weighted_return_on_equity numeric(28,8),
    gross_profit_margin numeric(28,8),
    net_profit_margin numeric(28,8),
    debt_to_assets numeric(28,8),
    revenue_yoy numeric(28,8),
    net_profit_yoy numeric(28,8),
    operating_cash_flow_yoy numeric(28,8),
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL,
    operating_revenue_yoy numeric(28,8),
    basic_eps_yoy numeric(28,8),
    deducted_netprofit_yoy numeric(28,8),
    operating_profit_yoy numeric(28,8),
    revenue_yoy_q numeric(28,8),
    revenue_qoq numeric(28,8),
    netprofit_yoy_q numeric(28,8),
    netprofit_qoq numeric(28,8),
    return_on_assets numeric(28,8),
    return_on_assets_np numeric(28,8),
    roe_deducted numeric(28,8),
    roic numeric(28,8),
    roe_q numeric(28,8),
    return_on_assets_q numeric(28,8),
    grossprofit_margin_q numeric(28,8),
    netprofit_margin_q numeric(28,8),
    expense_to_revenue numeric(28,8),
    inventory_turnover numeric(28,8),
    receivables_turnover numeric(28,8),
    current_assets_turnover numeric(28,8),
    fixed_assets_turnover numeric(28,8),
    total_assets_turnover numeric(28,8),
    current_ratio numeric(28,8),
    quick_ratio numeric(28,8),
    debt_to_equity numeric(28,8),
    interest_coverage numeric(28,8),
    equity_multiplier numeric(28,8),
    ocf_to_revenue numeric(28,8),
    ocf_to_debt numeric(28,8)
);

CREATE SEQUENCE public.research_financial_indicators_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_financial_indicators_id_seq OWNED BY public.research_financial_indicators.id;

CREATE TABLE public.research_income_statements (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    announcement_date date NOT NULL,
    report_period date NOT NULL,
    formal_announcement_date date,
    report_type character varying(16) NOT NULL,
    comp_type character varying(16) NOT NULL,
    update_flag character varying(16) NOT NULL,
    basic_eps numeric(28,8),
    diluted_eps numeric(28,8),
    total_revenue numeric(28,8),
    revenue numeric(28,8),
    int_income numeric(28,8),
    int_exp numeric(28,8),
    fv_value_chg_gain numeric(28,8),
    invest_income numeric(28,8),
    total_cogs numeric(28,8),
    oper_cost numeric(28,8),
    biz_tax_surchg numeric(28,8),
    sell_exp numeric(28,8),
    admin_exp numeric(28,8),
    fin_exp numeric(28,8),
    rd_exp numeric(28,8),
    assets_impair_loss numeric(28,8),
    operate_profit numeric(28,8),
    non_oper_income numeric(28,8),
    non_oper_exp numeric(28,8),
    total_profit numeric(28,8),
    income_tax numeric(28,8),
    n_income numeric(28,8),
    n_income_attr_p numeric(28,8),
    minority_gain numeric(28,8),
    oth_compr_income numeric(28,8),
    t_compr_income numeric(28,8),
    compr_inc_attr_p numeric(28,8),
    ebit numeric(28,8),
    ebitda numeric(28,8),
    distable_profit numeric(28,8),
    continued_net_profit numeric(28,8),
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_income_statements_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_income_statements_id_seq OWNED BY public.research_income_statements.id;

CREATE TABLE public.research_industry_classifications (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    taxonomy character varying(32) NOT NULL,
    level integer NOT NULL,
    industry_code character varying(32) NOT NULL,
    industry_name character varying(100) NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_industry_classifications_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_industry_classifications_id_seq OWNED BY public.research_industry_classifications.id;

CREATE TABLE public.research_industry_memberships (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    taxonomy character varying(32) NOT NULL,
    symbol character varying(20) NOT NULL,
    security_name character varying(100) NOT NULL,
    level1_code character varying(32) NOT NULL,
    level2_code character varying(32) NOT NULL,
    level3_code character varying(32) NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    is_current boolean NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_industry_memberships_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_industry_memberships_id_seq OWNED BY public.research_industry_memberships.id;

CREATE TABLE public.research_instrument_profiles (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    name character varying(100) NOT NULL,
    exchange character varying(16) NOT NULL,
    market character varying(32) NOT NULL,
    list_status character varying(8) NOT NULL,
    list_date date NOT NULL,
    delist_date date,
    industry character varying(100),
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_instrument_profiles_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_instrument_profiles_id_seq OWNED BY public.research_instrument_profiles.id;

CREATE TABLE public.research_memories (
    id bigint NOT NULL,
    memory_id character varying(32) NOT NULL,
    memory_type character varying(24) NOT NULL,
    content text NOT NULL,
    source_refs json NOT NULL,
    status character varying(16) NOT NULL,
    tags json NOT NULL,
    created_by character varying(128) NOT NULL,
    conversation_id character varying(32),
    confirmed_by character varying(128),
    confirmed_at timestamp with time zone,
    supersedes_id character varying(32),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.research_memories_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_memories_id_seq OWNED BY public.research_memories.id;

CREATE TABLE public.research_run_artifacts (
    id bigint NOT NULL,
    run_id character varying(96) NOT NULL,
    artifact_id character varying(160) NOT NULL,
    decision_id character varying(128),
    sequence integer NOT NULL,
    stage character varying(48) NOT NULL,
    trace_id character varying(64) NOT NULL,
    parent_trace_ids json DEFAULT '[]'::json NOT NULL,
    payload json NOT NULL,
    checksum character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.research_run_artifacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_run_artifacts_id_seq OWNED BY public.research_run_artifacts.id;

CREATE TABLE public.research_runs (
    id bigint NOT NULL,
    run_id character varying(96) NOT NULL,
    idempotency_key character varying(128) NOT NULL,
    replay_of_run_id character varying(96),
    strategy_id character varying(64) NOT NULL,
    strategy_kind character varying(64) NOT NULL,
    status character varying(24) NOT NULL,
    schema_version character varying(16) NOT NULL,
    manifest_checksum character varying(64) NOT NULL,
    manifest json NOT NULL,
    result json,
    result_checksum character varying(64),
    error_code character varying(64),
    error_summary text,
    requested_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    job_id character varying(48)
);

CREATE SEQUENCE public.research_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_runs_id_seq OWNED BY public.research_runs.id;

CREATE TABLE public.research_strategy_specs (
    id bigint NOT NULL,
    strategy_id character varying(64) NOT NULL,
    version integer NOT NULL,
    schema_version character varying(16) NOT NULL,
    name character varying(100) NOT NULL,
    strategy_kind character varying(64) NOT NULL,
    status character varying(24) NOT NULL,
    change_type character varying(24) NOT NULL,
    checksum character varying(64) NOT NULL,
    payload json NOT NULL,
    validation_errors json DEFAULT '[]'::json NOT NULL,
    parent_version integer,
    rollback_of_version integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    published_at timestamp with time zone
);

CREATE SEQUENCE public.research_strategy_specs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_strategy_specs_id_seq OWNED BY public.research_strategy_specs.id;

CREATE TABLE public.research_suspensions (
    batch_id bigint NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    symbol character varying(20) NOT NULL,
    trade_date date NOT NULL,
    suspend_type character varying(8) NOT NULL,
    suspend_timing character varying(32),
    suspend_kind character varying(24) NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    available_at timestamp with time zone NOT NULL,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_suspensions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_suspensions_id_seq OWNED BY public.research_suspensions.id;

CREATE TABLE public.research_sync_batches (
    dataset character varying(32) NOT NULL,
    source character varying(32) NOT NULL,
    dataset_version character varying(128) NOT NULL,
    code_version character varying(64) NOT NULL,
    parameters json NOT NULL,
    raw_payload json,
    status character varying(16) NOT NULL,
    quality_status character varying(16),
    expected_rows integer,
    received_rows integer NOT NULL,
    accepted_rows integer NOT NULL,
    rejected_rows integer NOT NULL,
    quality_report json,
    error_summary text,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    published_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    id bigint NOT NULL
);

CREATE SEQUENCE public.research_sync_batches_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_sync_batches_id_seq OWNED BY public.research_sync_batches.id;

CREATE TABLE public.research_topic_action_receipts (
    id bigint NOT NULL,
    topic_id character varying(32) NOT NULL,
    operation_id character varying(64) NOT NULL,
    action character varying(48) NOT NULL,
    entity_type character varying(32) NOT NULL,
    entity_id character varying(64) NOT NULL,
    job_id character varying(48),
    result_code character varying(64) NOT NULL,
    result_summary json NOT NULL,
    created_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.research_topic_action_receipts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_topic_action_receipts_id_seq OWNED BY public.research_topic_action_receipts.id;

CREATE TABLE public.research_topic_entries (
    id bigint NOT NULL,
    entry_id character varying(32) NOT NULL,
    topic_id character varying(32) NOT NULL,
    idempotency_key character varying(128) NOT NULL,
    payload json NOT NULL,
    checksum character varying(64) NOT NULL,
    created_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.research_topic_entries_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_topic_entries_id_seq OWNED BY public.research_topic_entries.id;

CREATE TABLE public.research_topic_links (
    id bigint NOT NULL,
    topic_id character varying(32) NOT NULL,
    goal_version character varying(64) NOT NULL,
    entry_id character varying(32),
    entity_type character varying(32) NOT NULL,
    entity_id character varying(64) NOT NULL,
    job_id character varying(48),
    operation_id character varying(64),
    created_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.research_topic_links_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_topic_links_id_seq OWNED BY public.research_topic_links.id;

CREATE TABLE public.research_topics (
    id bigint NOT NULL,
    topic_id character varying(32) NOT NULL,
    payload json NOT NULL,
    revision integer NOT NULL,
    created_by character varying(128) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    idempotency_key character varying(128),
    CONSTRAINT ck_research_topics_status CHECK (status IN ('draft', 'active', 'paused', 'closed'))
);

CREATE SEQUENCE public.research_topics_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_topics_id_seq OWNED BY public.research_topics.id;

CREATE TABLE public.research_trials (
    id bigint NOT NULL,
    trial_id character varying(64) NOT NULL,
    experiment_id character varying(32) NOT NULL,
    trial_index integer NOT NULL,
    parameters json NOT NULL,
    status character varying(16) NOT NULL,
    in_sample_metrics json,
    oos_metrics json,
    walk_forward_windows json DEFAULT '[]'::json NOT NULL,
    robustness_probes json DEFAULT '[]'::json NOT NULL,
    statistical_report json,
    failure_reason text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone
);

CREATE SEQUENCE public.research_trials_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.research_trials_id_seq OWNED BY public.research_trials.id;

CREATE TABLE public.simulation_accounts (
    id bigint NOT NULL,
    simulation_account_id character varying(96) NOT NULL,
    name character varying(100) NOT NULL,
    mode character varying(16) NOT NULL,
    status character varying(24) NOT NULL,
    currency character varying(8) NOT NULL,
    initial_cash numeric(28,8) NOT NULL,
    cash numeric(28,8) NOT NULL,
    frozen_cash numeric(28,8) NOT NULL,
    margin_used numeric(28,8) NOT NULL,
    equity numeric(28,8) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    archived_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_accounts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_accounts_id_seq OWNED BY public.simulation_accounts.id;

CREATE TABLE public.simulation_audit (
    id bigint NOT NULL,
    audit_id character varying(96) NOT NULL,
    event_key character varying(192) NOT NULL,
    simulation_account_id character varying(96) NOT NULL,
    simulation_session_id character varying(96),
    sequence integer NOT NULL,
    actor character varying(128) NOT NULL,
    action character varying(48) NOT NULL,
    target character varying(128),
    payload json DEFAULT '{}'::json NOT NULL,
    checksum character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_audit_id_seq OWNED BY public.simulation_audit.id;

CREATE TABLE public.simulation_decisions (
    id bigint NOT NULL,
    simulation_session_id character varying(96) NOT NULL,
    decision_id character varying(128) NOT NULL,
    source_run_id character varying(96) NOT NULL,
    source_decision_id character varying(128) NOT NULL,
    source_signal_trace_ids json NOT NULL,
    payload json NOT NULL,
    checksum character varying(64) NOT NULL,
    status character varying(24) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_decisions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_decisions_id_seq OWNED BY public.simulation_decisions.id;

CREATE TABLE public.simulation_fills (
    id bigint NOT NULL,
    simulation_fill_id character varying(96) NOT NULL,
    fill_event_key character varying(192) NOT NULL,
    simulation_order_id character varying(96) NOT NULL,
    simulation_account_id character varying(96) NOT NULL,
    simulation_session_id character varying(96) NOT NULL,
    symbol character varying(32) NOT NULL,
    market character varying(16) NOT NULL,
    position_side character varying(8) NOT NULL,
    position_effect character varying(8) NOT NULL,
    side character varying(8) NOT NULL,
    quantity numeric(28,8) NOT NULL,
    price numeric(28,8) NOT NULL,
    commission numeric(28,8) NOT NULL,
    tax numeric(28,8) NOT NULL,
    slippage_cost numeric(28,8) NOT NULL,
    filled_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_fills_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_fills_id_seq OWNED BY public.simulation_fills.id;

CREATE TABLE public.simulation_ledger (
    id bigint NOT NULL,
    ledger_id character varying(96) NOT NULL,
    simulation_account_id character varying(96) NOT NULL,
    simulation_session_id character varying(96) NOT NULL,
    sequence integer NOT NULL,
    event_type character varying(32) NOT NULL,
    reference_id character varying(128),
    cash_delta numeric(28,8) NOT NULL,
    margin_delta numeric(28,8) NOT NULL,
    realized_pnl numeric(28,8) NOT NULL,
    commission numeric(28,8) NOT NULL,
    tax numeric(28,8) NOT NULL,
    cash_after numeric(28,8) NOT NULL,
    frozen_cash_after numeric(28,8) NOT NULL,
    margin_used_after numeric(28,8) NOT NULL,
    equity_after numeric(28,8) NOT NULL,
    payload json DEFAULT '{}'::json NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_ledger_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_ledger_id_seq OWNED BY public.simulation_ledger.id;

CREATE TABLE public.simulation_market_events (
    id bigint NOT NULL,
    simulation_session_id character varying(96) NOT NULL,
    source_event_id character varying(160) NOT NULL,
    checksum character varying(64) NOT NULL,
    status character varying(24) NOT NULL,
    symbol character varying(32) NOT NULL,
    market character varying(16) NOT NULL,
    "timestamp" timestamp with time zone NOT NULL,
    payload json NOT NULL,
    error_summary text,
    processed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_market_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_market_events_id_seq OWNED BY public.simulation_market_events.id;

CREATE TABLE public.simulation_orders (
    id bigint NOT NULL,
    simulation_order_id character varying(96) NOT NULL,
    intent_key character varying(160) NOT NULL,
    simulation_account_id character varying(96) NOT NULL,
    simulation_session_id character varying(96) NOT NULL,
    decision_id character varying(128) NOT NULL,
    strategy_id character varying(64) NOT NULL,
    signal_trace_id character varying(64) NOT NULL,
    symbol character varying(32) NOT NULL,
    market character varying(16) NOT NULL,
    instrument_type character varying(24) NOT NULL,
    asset_rule_key character varying(32) NOT NULL,
    position_side character varying(8) NOT NULL,
    position_effect character varying(8) NOT NULL,
    side character varying(8) NOT NULL,
    order_type character varying(8) NOT NULL,
    time_in_force character varying(8) NOT NULL,
    quantity numeric(28,8) NOT NULL,
    price numeric(28,8),
    filled_quantity numeric(28,8) NOT NULL,
    average_fill_price numeric(28,8),
    status character varying(24) NOT NULL,
    reject_reason character varying(64),
    reject_message text,
    rule_snapshot json NOT NULL,
    reserved_cash numeric(28,8) NOT NULL,
    reserved_quantity numeric(28,8) NOT NULL,
    submitted_market_at timestamp with time zone NOT NULL,
    eligible_after timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_orders_id_seq OWNED BY public.simulation_orders.id;

CREATE TABLE public.simulation_positions (
    id bigint NOT NULL,
    simulation_account_id character varying(96) NOT NULL,
    symbol character varying(32) NOT NULL,
    market character varying(16) NOT NULL,
    instrument_type character varying(24) NOT NULL,
    asset_rule_key character varying(32) NOT NULL,
    position_side character varying(8) NOT NULL,
    total_quantity numeric(28,8) NOT NULL,
    available_quantity numeric(28,8) NOT NULL,
    frozen_quantity numeric(28,8) NOT NULL,
    average_price numeric(28,8) NOT NULL,
    market_value numeric(28,8) NOT NULL,
    realized_pnl numeric(28,8) NOT NULL,
    unrealized_pnl numeric(28,8) NOT NULL,
    margin_used numeric(28,8) NOT NULL,
    last_price numeric(28,8) NOT NULL,
    last_settlement_price numeric(28,8) NOT NULL,
    last_settlement_date date,
    lots json DEFAULT '[]'::json NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_positions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_positions_id_seq OWNED BY public.simulation_positions.id;

CREATE TABLE public.simulation_sessions (
    id bigint NOT NULL,
    simulation_session_id character varying(96) NOT NULL,
    simulation_account_id character varying(96) NOT NULL,
    mode character varying(16) NOT NULL,
    source_mode character varying(32) NOT NULL,
    status character varying(24) NOT NULL,
    strategy_id character varying(64) NOT NULL,
    strategy_version integer NOT NULL,
    strategy_checksum character varying(64) NOT NULL,
    validation_run_id character varying(96) NOT NULL,
    data_release_id character varying(128) NOT NULL,
    config json NOT NULL,
    clock json DEFAULT '{}'::json NOT NULL,
    promotion_status character varying(24) NOT NULL,
    reset_of_session_id character varying(96),
    recovery_count integer DEFAULT 0 NOT NULL,
    last_sequence integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    paused_at timestamp with time zone,
    stopped_at timestamp with time zone,
    archived_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.simulation_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.simulation_sessions_id_seq OWNED BY public.simulation_sessions.id;

CREATE TABLE public.strategy_presets (
    id bigint NOT NULL,
    name character varying(100) NOT NULL,
    strategy character varying(64) NOT NULL,
    params json NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    selection json DEFAULT '{}'::json NOT NULL
);

CREATE SEQUENCE public.strategy_presets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.strategy_presets_id_seq OWNED BY public.strategy_presets.id;

CREATE TABLE public.trade_cal (
    exchange character varying(16) NOT NULL,
    cal_date date NOT NULL,
    is_open boolean NOT NULL,
    source character varying(32) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.watchlist_items (
    id bigint NOT NULL,
    watchlist_id bigint NOT NULL,
    symbol_code character varying(20) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.watchlist_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.watchlist_items_id_seq OWNED BY public.watchlist_items.id;

CREATE TABLE public.watchlists (
    id bigint NOT NULL,
    name character varying(100) NOT NULL,
    description text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE public.watchlists_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.watchlists_id_seq OWNED BY public.watchlists.id;

ALTER TABLE ONLY public.accounts ALTER COLUMN id SET DEFAULT nextval('public.accounts_id_seq'::regclass);

ALTER TABLE ONLY public.audit_logs ALTER COLUMN id SET DEFAULT nextval('public.audit_logs_id_seq'::regclass);

ALTER TABLE ONLY public.background_jobs ALTER COLUMN id SET DEFAULT nextval('public.background_jobs_id_seq'::regclass);

ALTER TABLE ONLY public.backtest_grid_runs ALTER COLUMN id SET DEFAULT nextval('public.backtest_grid_runs_id_seq'::regclass);

ALTER TABLE ONLY public.backtest_runs ALTER COLUMN id SET DEFAULT nextval('public.backtest_runs_id_seq'::regclass);

ALTER TABLE ONLY public.bond_metadata ALTER COLUMN id SET DEFAULT nextval('public.bond_metadata_id_seq'::regclass);

ALTER TABLE ONLY public.continuous_futures_rules ALTER COLUMN id SET DEFAULT nextval('public.continuous_futures_rules_id_seq'::regclass);

ALTER TABLE ONLY public.convertible_metadata ALTER COLUMN id SET DEFAULT nextval('public.convertible_metadata_id_seq'::regclass);

ALTER TABLE ONLY public.data_backfill_request_items ALTER COLUMN id SET DEFAULT nextval('public.data_backfill_request_items_id_seq'::regclass);

ALTER TABLE ONLY public.data_backfill_requests ALTER COLUMN id SET DEFAULT nextval('public.data_backfill_requests_id_seq'::regclass);

ALTER TABLE ONLY public.dataset_manifests ALTER COLUMN id SET DEFAULT nextval('public.dataset_manifests_id_seq'::regclass);

ALTER TABLE ONLY public.etf_metadata ALTER COLUMN id SET DEFAULT nextval('public.etf_metadata_id_seq'::regclass);

ALTER TABLE ONLY public.etf_metadata_audits ALTER COLUMN id SET DEFAULT nextval('public.etf_metadata_audits_id_seq'::regclass);

ALTER TABLE ONLY public.factor_experiments ALTER COLUMN id SET DEFAULT nextval('public.factor_experiments_id_seq'::regclass);

ALTER TABLE ONLY public.factor_feature_snapshots ALTER COLUMN id SET DEFAULT nextval('public.factor_feature_snapshots_id_seq'::regclass);

ALTER TABLE ONLY public.factor_signals ALTER COLUMN id SET DEFAULT nextval('public.factor_signals_id_seq'::regclass);

ALTER TABLE ONLY public.factor_snapshots ALTER COLUMN id SET DEFAULT nextval('public.factor_snapshots_id_seq'::regclass);

ALTER TABLE ONLY public.factor_values ALTER COLUMN id SET DEFAULT nextval('public.factor_values_id_seq'::regclass);

ALTER TABLE ONLY public.fills ALTER COLUMN id SET DEFAULT nextval('public.fills_id_seq'::regclass);

ALTER TABLE ONLY public.futures_contracts ALTER COLUMN id SET DEFAULT nextval('public.futures_contracts_id_seq'::regclass);

ALTER TABLE ONLY public.instrument_lifecycle_events ALTER COLUMN id SET DEFAULT nextval('public.instrument_lifecycle_events_id_seq'::regclass);

ALTER TABLE ONLY public.instrument_names ALTER COLUMN id SET DEFAULT nextval('public.instrument_names_id_seq'::regclass);

ALTER TABLE ONLY public.instruments ALTER COLUMN id SET DEFAULT nextval('public.instruments_id_seq'::regclass);

ALTER TABLE ONLY public.mcp_audit_events ALTER COLUMN id SET DEFAULT nextval('public.mcp_audit_events_id_seq'::regclass);

ALTER TABLE ONLY public.mcp_clients ALTER COLUMN id SET DEFAULT nextval('public.mcp_clients_id_seq'::regclass);

ALTER TABLE ONLY public.orders ALTER COLUMN id SET DEFAULT nextval('public.orders_id_seq'::regclass);

ALTER TABLE ONLY public.positions ALTER COLUMN id SET DEFAULT nextval('public.positions_id_seq'::regclass);

ALTER TABLE ONLY public.reconciliation_logs ALTER COLUMN id SET DEFAULT nextval('public.reconciliation_logs_id_seq'::regclass);

ALTER TABLE ONLY public.research_audit_events ALTER COLUMN id SET DEFAULT nextval('public.research_audit_events_id_seq'::regclass);

ALTER TABLE ONLY public.research_balance_sheets ALTER COLUMN id SET DEFAULT nextval('public.research_balance_sheets_id_seq'::regclass);

ALTER TABLE ONLY public.research_cashflow_statements ALTER COLUMN id SET DEFAULT nextval('public.research_cashflow_statements_id_seq'::regclass);

ALTER TABLE ONLY public.research_code_artifacts ALTER COLUMN id SET DEFAULT nextval('public.research_code_artifacts_id_seq'::regclass);

ALTER TABLE ONLY public.research_code_runs ALTER COLUMN id SET DEFAULT nextval('public.research_code_runs_id_seq'::regclass);

ALTER TABLE ONLY public.research_daily_metrics ALTER COLUMN id SET DEFAULT nextval('public.research_daily_metrics_id_seq'::regclass);

ALTER TABLE ONLY public.research_dataset_release_instruments ALTER COLUMN id SET DEFAULT nextval('public.research_dataset_release_instruments_id_seq'::regclass);

ALTER TABLE ONLY public.research_dataset_releases ALTER COLUMN id SET DEFAULT nextval('public.research_dataset_releases_id_seq'::regclass);

ALTER TABLE ONLY public.research_dividends ALTER COLUMN id SET DEFAULT nextval('public.research_dividends_id_seq'::regclass);

ALTER TABLE ONLY public.research_experiments ALTER COLUMN id SET DEFAULT nextval('public.research_experiments_id_seq'::regclass);

ALTER TABLE ONLY public.research_factor_series ALTER COLUMN id SET DEFAULT nextval('public.research_factor_series_id_seq'::regclass);

ALTER TABLE ONLY public.research_financial_indicators ALTER COLUMN id SET DEFAULT nextval('public.research_financial_indicators_id_seq'::regclass);

ALTER TABLE ONLY public.research_income_statements ALTER COLUMN id SET DEFAULT nextval('public.research_income_statements_id_seq'::regclass);

ALTER TABLE ONLY public.research_industry_classifications ALTER COLUMN id SET DEFAULT nextval('public.research_industry_classifications_id_seq'::regclass);

ALTER TABLE ONLY public.research_industry_memberships ALTER COLUMN id SET DEFAULT nextval('public.research_industry_memberships_id_seq'::regclass);

ALTER TABLE ONLY public.research_instrument_profiles ALTER COLUMN id SET DEFAULT nextval('public.research_instrument_profiles_id_seq'::regclass);

ALTER TABLE ONLY public.research_memories ALTER COLUMN id SET DEFAULT nextval('public.research_memories_id_seq'::regclass);

ALTER TABLE ONLY public.research_run_artifacts ALTER COLUMN id SET DEFAULT nextval('public.research_run_artifacts_id_seq'::regclass);

ALTER TABLE ONLY public.research_runs ALTER COLUMN id SET DEFAULT nextval('public.research_runs_id_seq'::regclass);

ALTER TABLE ONLY public.research_strategy_specs ALTER COLUMN id SET DEFAULT nextval('public.research_strategy_specs_id_seq'::regclass);

ALTER TABLE ONLY public.research_suspensions ALTER COLUMN id SET DEFAULT nextval('public.research_suspensions_id_seq'::regclass);

ALTER TABLE ONLY public.research_sync_batches ALTER COLUMN id SET DEFAULT nextval('public.research_sync_batches_id_seq'::regclass);

ALTER TABLE ONLY public.research_topic_action_receipts ALTER COLUMN id SET DEFAULT nextval('public.research_topic_action_receipts_id_seq'::regclass);

ALTER TABLE ONLY public.research_topic_entries ALTER COLUMN id SET DEFAULT nextval('public.research_topic_entries_id_seq'::regclass);

ALTER TABLE ONLY public.research_topic_links ALTER COLUMN id SET DEFAULT nextval('public.research_topic_links_id_seq'::regclass);

ALTER TABLE ONLY public.research_topics ALTER COLUMN id SET DEFAULT nextval('public.research_topics_id_seq'::regclass);

ALTER TABLE ONLY public.research_trials ALTER COLUMN id SET DEFAULT nextval('public.research_trials_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_accounts ALTER COLUMN id SET DEFAULT nextval('public.simulation_accounts_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_audit ALTER COLUMN id SET DEFAULT nextval('public.simulation_audit_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_decisions ALTER COLUMN id SET DEFAULT nextval('public.simulation_decisions_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_fills ALTER COLUMN id SET DEFAULT nextval('public.simulation_fills_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_ledger ALTER COLUMN id SET DEFAULT nextval('public.simulation_ledger_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_market_events ALTER COLUMN id SET DEFAULT nextval('public.simulation_market_events_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_orders ALTER COLUMN id SET DEFAULT nextval('public.simulation_orders_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_positions ALTER COLUMN id SET DEFAULT nextval('public.simulation_positions_id_seq'::regclass);

ALTER TABLE ONLY public.simulation_sessions ALTER COLUMN id SET DEFAULT nextval('public.simulation_sessions_id_seq'::regclass);

ALTER TABLE ONLY public.strategy_presets ALTER COLUMN id SET DEFAULT nextval('public.strategy_presets_id_seq'::regclass);

ALTER TABLE ONLY public.watchlist_items ALTER COLUMN id SET DEFAULT nextval('public.watchlist_items_id_seq'::regclass);

ALTER TABLE ONLY public.watchlists ALTER COLUMN id SET DEFAULT nextval('public.watchlists_id_seq'::regclass);

ALTER TABLE ONLY public.accounts
    ADD CONSTRAINT accounts_account_id_key UNIQUE (account_id);

ALTER TABLE ONLY public.accounts
    ADD CONSTRAINT accounts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.audit_logs
    ADD CONSTRAINT audit_logs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.background_jobs
    ADD CONSTRAINT background_jobs_job_id_key UNIQUE (job_id);

ALTER TABLE ONLY public.background_jobs
    ADD CONSTRAINT background_jobs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.backtest_grid_runs
    ADD CONSTRAINT backtest_grid_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.backtest_runs
    ADD CONSTRAINT backtest_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.bond_metadata
    ADD CONSTRAINT bond_metadata_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.continuous_futures_rules
    ADD CONSTRAINT continuous_futures_rules_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.convertible_metadata
    ADD CONSTRAINT convertible_metadata_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.data_backfill_request_items
    ADD CONSTRAINT data_backfill_request_items_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.data_backfill_requests
    ADD CONSTRAINT data_backfill_requests_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.dataset_manifests
    ADD CONSTRAINT dataset_manifests_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.etf_metadata_audits
    ADD CONSTRAINT etf_metadata_audits_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.etf_metadata
    ADD CONSTRAINT etf_metadata_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.factor_experiments
    ADD CONSTRAINT factor_experiments_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.factor_feature_snapshots
    ADD CONSTRAINT factor_feature_snapshots_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.factor_signals
    ADD CONSTRAINT factor_signals_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.factor_snapshots
    ADD CONSTRAINT factor_snapshots_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.factor_values
    ADD CONSTRAINT factor_values_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.fills
    ADD CONSTRAINT fills_fill_id_key UNIQUE (fill_id);

ALTER TABLE ONLY public.fills
    ADD CONSTRAINT fills_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.futures_contracts
    ADD CONSTRAINT futures_contracts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.instrument_lifecycle_events
    ADD CONSTRAINT instrument_lifecycle_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.instrument_names
    ADD CONSTRAINT instrument_names_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.instruments
    ADD CONSTRAINT instruments_code_key UNIQUE (code);

ALTER TABLE ONLY public.instruments
    ADD CONSTRAINT instruments_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.mcp_audit_events
    ADD CONSTRAINT mcp_audit_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.mcp_clients
    ADD CONSTRAINT mcp_clients_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.orders
    ADD CONSTRAINT orders_client_order_id_key UNIQUE (client_order_id);

ALTER TABLE ONLY public.orders
    ADD CONSTRAINT orders_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_factor_series
    ADD CONSTRAINT pk_research_factor_series PRIMARY KEY (id);

ALTER TABLE ONLY public.trade_cal
    ADD CONSTRAINT pk_trade_cal PRIMARY KEY (exchange, cal_date);

ALTER TABLE ONLY public.positions
    ADD CONSTRAINT positions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.reconciliation_logs
    ADD CONSTRAINT reconciliation_logs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_audit_events
    ADD CONSTRAINT research_audit_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_balance_sheets
    ADD CONSTRAINT research_balance_sheets_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_cashflow_statements
    ADD CONSTRAINT research_cashflow_statements_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_code_artifacts
    ADD CONSTRAINT research_code_artifacts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_code_runs
    ADD CONSTRAINT research_code_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_daily_metrics
    ADD CONSTRAINT research_daily_metrics_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_dataset_release_instruments
    ADD CONSTRAINT research_dataset_release_instruments_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_dataset_releases
    ADD CONSTRAINT research_dataset_releases_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_dividends
    ADD CONSTRAINT research_dividends_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_experiments
    ADD CONSTRAINT research_experiments_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_financial_indicators
    ADD CONSTRAINT research_financial_indicators_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_income_statements
    ADD CONSTRAINT research_income_statements_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_industry_classifications
    ADD CONSTRAINT research_industry_classifications_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_industry_memberships
    ADD CONSTRAINT research_industry_memberships_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_instrument_profiles
    ADD CONSTRAINT research_instrument_profiles_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_memories
    ADD CONSTRAINT research_memories_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_run_artifacts
    ADD CONSTRAINT research_run_artifacts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_runs
    ADD CONSTRAINT research_runs_idempotency_key_key UNIQUE (idempotency_key);

ALTER TABLE ONLY public.research_runs
    ADD CONSTRAINT research_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_runs
    ADD CONSTRAINT research_runs_run_id_key UNIQUE (run_id);

ALTER TABLE ONLY public.research_strategy_specs
    ADD CONSTRAINT research_strategy_specs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_suspensions
    ADD CONSTRAINT research_suspensions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_sync_batches
    ADD CONSTRAINT research_sync_batches_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_topic_action_receipts
    ADD CONSTRAINT research_topic_action_receipts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_topic_entries
    ADD CONSTRAINT research_topic_entries_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_topic_links
    ADD CONSTRAINT research_topic_links_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_topics
    ADD CONSTRAINT research_topics_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.research_trials
    ADD CONSTRAINT research_trials_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_accounts
    ADD CONSTRAINT simulation_accounts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_audit
    ADD CONSTRAINT simulation_audit_event_key_key UNIQUE (event_key);

ALTER TABLE ONLY public.simulation_audit
    ADD CONSTRAINT simulation_audit_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_decisions
    ADD CONSTRAINT simulation_decisions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_fills
    ADD CONSTRAINT simulation_fills_fill_event_key_key UNIQUE (fill_event_key);

ALTER TABLE ONLY public.simulation_fills
    ADD CONSTRAINT simulation_fills_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_ledger
    ADD CONSTRAINT simulation_ledger_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_market_events
    ADD CONSTRAINT simulation_market_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_orders
    ADD CONSTRAINT simulation_orders_intent_key_key UNIQUE (intent_key);

ALTER TABLE ONLY public.simulation_orders
    ADD CONSTRAINT simulation_orders_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_positions
    ADD CONSTRAINT simulation_positions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.simulation_sessions
    ADD CONSTRAINT simulation_sessions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.strategy_presets
    ADD CONSTRAINT strategy_presets_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.data_backfill_request_items
    ADD CONSTRAINT uq_backfill_item_identity UNIQUE (request_id, dataset, source, adjustment, start_date, end_date);

ALTER TABLE ONLY public.backtest_grid_runs
    ADD CONSTRAINT uq_backtest_grid_runs_key UNIQUE (idempotency_key);

ALTER TABLE ONLY public.bond_metadata
    ADD CONSTRAINT uq_bond_metadata_code UNIQUE (code);

ALTER TABLE ONLY public.continuous_futures_rules
    ADD CONSTRAINT uq_continuous_futures_rule_series_id UNIQUE (series_id);

ALTER TABLE ONLY public.convertible_metadata
    ADD CONSTRAINT uq_convertible_metadata_code UNIQUE (code);

ALTER TABLE ONLY public.data_backfill_requests
    ADD CONSTRAINT uq_data_backfill_request_id UNIQUE (request_id);

ALTER TABLE ONLY public.dataset_manifests
    ADD CONSTRAINT uq_dataset_manifest UNIQUE (dataset_name, source, version);

ALTER TABLE ONLY public.etf_metadata
    ADD CONSTRAINT uq_etf_metadata_code UNIQUE (code);

ALTER TABLE ONLY public.factor_values
    ADD CONSTRAINT uq_factor_value_snapshot_symbol_factor UNIQUE (snapshot_id, symbol, factor_name);

ALTER TABLE ONLY public.futures_contracts
    ADD CONSTRAINT uq_futures_contract_code UNIQUE (contract_code);

ALTER TABLE ONLY public.instrument_lifecycle_events
    ADD CONSTRAINT uq_instrument_lifecycle_event UNIQUE (symbol, event_type, effective_date, source, dataset_version);

ALTER TABLE ONLY public.positions
    ADD CONSTRAINT uq_positions_account_symbol_side_source UNIQUE (account_id, symbol, position_side, source);

ALTER TABLE ONLY public.research_dataset_release_instruments
    ADD CONSTRAINT uq_release_instrument_code UNIQUE (release_id, code);

ALTER TABLE ONLY public.research_balance_sheets
    ADD CONSTRAINT uq_research_balance_revision UNIQUE (source, dataset_version, symbol, report_period, announcement_date, update_flag, report_type, comp_type);

ALTER TABLE ONLY public.research_sync_batches
    ADD CONSTRAINT uq_research_batch_dataset_source_version UNIQUE (dataset, source, dataset_version);

ALTER TABLE ONLY public.research_cashflow_statements
    ADD CONSTRAINT uq_research_cashflow_revision UNIQUE (source, dataset_version, symbol, report_period, announcement_date, update_flag, report_type, comp_type);

ALTER TABLE ONLY public.research_daily_metrics
    ADD CONSTRAINT uq_research_daily_source_version_symbol_date UNIQUE (source, dataset_version, symbol, trade_date);

ALTER TABLE ONLY public.research_dataset_releases
    ADD CONSTRAINT uq_research_dataset_release_checksum UNIQUE (release_checksum);

ALTER TABLE ONLY public.research_dataset_releases
    ADD CONSTRAINT uq_research_dataset_release_id UNIQUE (release_id);

ALTER TABLE ONLY public.research_dataset_releases
    ADD CONSTRAINT uq_research_dataset_release_version UNIQUE (dataset_name, source, version);

ALTER TABLE ONLY public.research_dividends
    ADD CONSTRAINT uq_research_dividend_revision UNIQUE (source, dataset_version, symbol, report_period, announcement_date, div_proc);

ALTER TABLE ONLY public.research_experiments
    ADD CONSTRAINT uq_research_experiment_experiment_id UNIQUE (experiment_id);

ALTER TABLE ONLY public.research_financial_indicators
    ADD CONSTRAINT uq_research_financial_revision UNIQUE (source, dataset_version, symbol, report_period, announcement_date, update_flag);

ALTER TABLE ONLY public.research_income_statements
    ADD CONSTRAINT uq_research_income_revision UNIQUE (source, dataset_version, symbol, report_period, announcement_date, update_flag, report_type, comp_type);

ALTER TABLE ONLY public.research_industry_classifications
    ADD CONSTRAINT uq_research_industry_classification UNIQUE (source, dataset_version, taxonomy, level, industry_code);

ALTER TABLE ONLY public.research_industry_memberships
    ADD CONSTRAINT uq_research_industry_membership UNIQUE (source, dataset_version, taxonomy, symbol, level3_code, valid_from);

ALTER TABLE ONLY public.research_instrument_profiles
    ADD CONSTRAINT uq_research_profile_source_version_symbol UNIQUE (source, dataset_version, symbol);

ALTER TABLE ONLY public.research_run_artifacts
    ADD CONSTRAINT uq_research_run_artifact_id UNIQUE (run_id, artifact_id);

ALTER TABLE ONLY public.research_run_artifacts
    ADD CONSTRAINT uq_research_run_artifact_sequence UNIQUE (run_id, sequence);

ALTER TABLE ONLY public.research_run_artifacts
    ADD CONSTRAINT uq_research_run_trace_id UNIQUE (run_id, trace_id);

ALTER TABLE ONLY public.research_strategy_specs
    ADD CONSTRAINT uq_research_strategy_spec_version UNIQUE (strategy_id, version);

ALTER TABLE ONLY public.research_suspensions
    ADD CONSTRAINT uq_research_suspension_source_version_symbol_date UNIQUE (source, dataset_version, symbol, trade_date);

ALTER TABLE ONLY public.research_topic_action_receipts
    ADD CONSTRAINT uq_research_topic_action_receipts_topic_operation UNIQUE (topic_id, operation_id);

ALTER TABLE ONLY public.research_topic_entries
    ADD CONSTRAINT uq_research_topic_entry_key UNIQUE (topic_id, idempotency_key);

ALTER TABLE ONLY public.research_topic_links
    ADD CONSTRAINT uq_research_topic_links_topic_entity UNIQUE (topic_id, entity_type, entity_id);

ALTER TABLE ONLY public.research_trials
    ADD CONSTRAINT uq_research_trial_experiment_index UNIQUE (experiment_id, trial_index);

ALTER TABLE ONLY public.simulation_decisions
    ADD CONSTRAINT uq_simulation_decision UNIQUE (simulation_session_id, decision_id);

ALTER TABLE ONLY public.simulation_ledger
    ADD CONSTRAINT uq_simulation_ledger_sequence UNIQUE (simulation_session_id, sequence);

ALTER TABLE ONLY public.simulation_market_events
    ADD CONSTRAINT uq_simulation_market_event UNIQUE (simulation_session_id, source_event_id);

ALTER TABLE ONLY public.simulation_positions
    ADD CONSTRAINT uq_simulation_position UNIQUE (simulation_account_id, symbol, position_side);

ALTER TABLE ONLY public.watchlist_items
    ADD CONSTRAINT uq_watchlist_item UNIQUE (watchlist_id, symbol_code);

ALTER TABLE ONLY public.watchlist_items
    ADD CONSTRAINT watchlist_items_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.watchlists
    ADD CONSTRAINT watchlists_pkey PRIMARY KEY (id);

CREATE UNIQUE INDEX ix_accounts_account_id ON public.accounts USING btree (account_id);

CREATE INDEX ix_audit_logs_action ON public.audit_logs USING btree (action);

CREATE INDEX ix_audit_logs_created_at ON public.audit_logs USING btree (created_at);

CREATE INDEX ix_backfill_fingerprint ON public.data_backfill_requests USING btree (fingerprint, status);

CREATE INDEX ix_backfill_item_dataset ON public.data_backfill_request_items USING btree (dataset, source, status, end_date);

CREATE INDEX ix_backfill_status_created ON public.data_backfill_requests USING btree (status, created_at);

CREATE INDEX ix_background_jobs_created_at ON public.background_jobs USING btree (created_at);

CREATE UNIQUE INDEX ix_background_jobs_job_id ON public.background_jobs USING btree (job_id);

CREATE INDEX ix_background_jobs_kind ON public.background_jobs USING btree (kind);

CREATE INDEX ix_background_jobs_kind_status_created ON public.background_jobs USING btree (kind, status, created_at);

CREATE INDEX ix_background_jobs_payload_checksum ON public.background_jobs USING btree (payload_checksum);

CREATE INDEX ix_background_jobs_queue ON public.background_jobs USING btree (queue);

CREATE INDEX ix_background_jobs_queue_priority_created ON public.background_jobs USING btree (queue, priority, created_at);

CREATE INDEX ix_background_jobs_status ON public.background_jobs USING btree (status);

CREATE INDEX ix_background_jobs_status_lease ON public.background_jobs USING btree (status, lease_until);

CREATE UNIQUE INDEX ix_backtest_grid_runs_grid_id ON public.backtest_grid_runs USING btree (grid_id);

CREATE UNIQUE INDEX ix_backtest_grid_runs_idempotency_key ON public.backtest_grid_runs USING btree (idempotency_key);

CREATE INDEX ix_backtest_grid_runs_strategy ON public.backtest_grid_runs USING btree (strategy);

CREATE INDEX ix_backtest_runs_created_at ON public.backtest_runs USING btree (created_at);

CREATE INDEX ix_backtest_runs_strategy ON public.backtest_runs USING btree (strategy);

CREATE UNIQUE INDEX ix_bond_metadata_code ON public.bond_metadata USING btree (code);

CREATE INDEX ix_bond_metadata_credit_entity_type ON public.bond_metadata USING btree (credit_entity_type);

CREATE INDEX ix_bond_metadata_maturity_date ON public.bond_metadata USING btree (maturity_date);

CREATE UNIQUE INDEX ix_continuous_futures_rules_series_id ON public.continuous_futures_rules USING btree (series_id);

CREATE UNIQUE INDEX ix_convertible_metadata_code ON public.convertible_metadata USING btree (code);

CREATE INDEX ix_convertible_metadata_maturity_date ON public.convertible_metadata USING btree (maturity_date);

CREATE INDEX ix_convertible_metadata_underlying_stock_code ON public.convertible_metadata USING btree (underlying_stock_code);

CREATE INDEX ix_data_backfill_request_items_request_id ON public.data_backfill_request_items USING btree (request_id);

CREATE INDEX ix_data_backfill_request_items_status ON public.data_backfill_request_items USING btree (status);

CREATE INDEX ix_data_backfill_requests_created_at ON public.data_backfill_requests USING btree (created_at);

CREATE INDEX ix_data_backfill_requests_idempotency_key ON public.data_backfill_requests USING btree (idempotency_key);

CREATE INDEX ix_data_backfill_requests_request_id ON public.data_backfill_requests USING btree (request_id);

CREATE INDEX ix_data_backfill_requests_status ON public.data_backfill_requests USING btree (status);

CREATE INDEX ix_dataset_manifests_checksum ON public.dataset_manifests USING btree (checksum);

CREATE INDEX ix_dataset_manifests_dataset_name ON public.dataset_manifests USING btree (dataset_name);

CREATE INDEX ix_dataset_manifests_quality_status ON public.dataset_manifests USING btree (quality_status);

CREATE INDEX ix_etf_audit_code_changed ON public.etf_metadata_audits USING btree (code, changed_at);

CREATE INDEX ix_etf_metadata_category ON public.etf_metadata USING btree (category);

CREATE UNIQUE INDEX ix_etf_metadata_code ON public.etf_metadata USING btree (code);

CREATE INDEX ix_etf_metadata_execution_profile ON public.etf_metadata USING btree (execution_profile);

CREATE INDEX ix_etf_metadata_fund_code ON public.etf_metadata USING btree (fund_code);

CREATE INDEX ix_etf_metadata_review_status ON public.etf_metadata USING btree (review_status);

CREATE INDEX ix_etf_metadata_underlying_index ON public.etf_metadata USING btree (underlying_index);

CREATE INDEX ix_factor_experiment_group_status_created ON public.factor_experiments USING btree (comparison_group, status, created_at);

CREATE INDEX ix_factor_experiments_comparison_group ON public.factor_experiments USING btree (comparison_group);

CREATE INDEX ix_factor_experiments_created_at ON public.factor_experiments USING btree (created_at);

CREATE INDEX ix_factor_experiments_dataset_release_id ON public.factor_experiments USING btree (dataset_release_id);

CREATE UNIQUE INDEX ix_factor_experiments_experiment_id ON public.factor_experiments USING btree (experiment_id);

CREATE INDEX ix_factor_experiments_feature_snapshot_id ON public.factor_experiments USING btree (feature_snapshot_id);

CREATE INDEX ix_factor_experiments_status ON public.factor_experiments USING btree (status);

CREATE INDEX ix_factor_experiments_validation_experiment_id ON public.factor_experiments USING btree (validation_experiment_id);

CREATE INDEX ix_factor_feature_release_decision ON public.factor_feature_snapshots USING btree (dataset_release_id, decision_at);

CREATE UNIQUE INDEX ix_factor_feature_snapshots_checksum ON public.factor_feature_snapshots USING btree (checksum);

CREATE INDEX ix_factor_feature_snapshots_dataset_release_checksum ON public.factor_feature_snapshots USING btree (dataset_release_checksum);

CREATE INDEX ix_factor_feature_snapshots_dataset_release_id ON public.factor_feature_snapshots USING btree (dataset_release_id);

CREATE INDEX ix_factor_feature_snapshots_decision_at ON public.factor_feature_snapshots USING btree (decision_at);

CREATE INDEX ix_factor_feature_snapshots_published_at ON public.factor_feature_snapshots USING btree (published_at);

CREATE UNIQUE INDEX ix_factor_feature_snapshots_snapshot_id ON public.factor_feature_snapshots USING btree (snapshot_id);

CREATE INDEX ix_factor_feature_snapshots_source_run_id ON public.factor_feature_snapshots USING btree (source_run_id);

CREATE INDEX ix_factor_signal_factor_status_created ON public.factor_signals USING btree (factor_name, research_status, created_at);

CREATE UNIQUE INDEX ix_factor_signals_checksum ON public.factor_signals USING btree (checksum);

CREATE INDEX ix_factor_signals_created_at ON public.factor_signals USING btree (created_at);

CREATE INDEX ix_factor_signals_factor_name ON public.factor_signals USING btree (factor_name);

CREATE INDEX ix_factor_signals_feature_snapshot_id ON public.factor_signals USING btree (feature_snapshot_id);

CREATE INDEX ix_factor_signals_research_status ON public.factor_signals USING btree (research_status);

CREATE UNIQUE INDEX ix_factor_signals_signal_id ON public.factor_signals USING btree (signal_id);

CREATE INDEX ix_factor_signals_validation_experiment_id ON public.factor_signals USING btree (validation_experiment_id);

CREATE INDEX ix_factor_snapshot_decision_effective ON public.factor_snapshots USING btree (decision_at, effective_date);

CREATE INDEX ix_factor_snapshot_effective_decision ON public.factor_snapshots USING btree (effective_date, decision_at);

CREATE UNIQUE INDEX ix_factor_snapshots_checksum ON public.factor_snapshots USING btree (checksum);

CREATE INDEX ix_factor_snapshots_decision_at ON public.factor_snapshots USING btree (decision_at);

CREATE INDEX ix_factor_snapshots_effective_date ON public.factor_snapshots USING btree (effective_date);

CREATE INDEX ix_factor_snapshots_source ON public.factor_snapshots USING btree (source);

CREATE INDEX ix_factor_snapshots_status ON public.factor_snapshots USING btree (status);

CREATE INDEX ix_factor_value_factor_symbol ON public.factor_values USING btree (factor_name, symbol);

CREATE INDEX ix_factor_value_symbol_factor ON public.factor_values USING btree (symbol, factor_name);

CREATE INDEX ix_factor_values_snapshot_id ON public.factor_values USING btree (snapshot_id);

CREATE INDEX ix_fills_broker_fill_id ON public.fills USING btree (broker_fill_id);

CREATE INDEX ix_fills_client_order_id ON public.fills USING btree (client_order_id);

CREATE UNIQUE INDEX ix_fills_fill_id ON public.fills USING btree (fill_id);

CREATE INDEX ix_fills_filled_at ON public.fills USING btree (filled_at);

CREATE INDEX ix_fills_market ON public.fills USING btree (market);

CREATE INDEX ix_fills_symbol ON public.fills USING btree (symbol);

CREATE UNIQUE INDEX ix_futures_contracts_contract_code ON public.futures_contracts USING btree (contract_code);

CREATE INDEX ix_futures_contracts_exchange ON public.futures_contracts USING btree (exchange);

CREATE INDEX ix_futures_contracts_last_trade_date ON public.futures_contracts USING btree (last_trade_date);

CREATE INDEX ix_futures_contracts_series_id ON public.futures_contracts USING btree (series_id);

CREATE INDEX ix_futures_series_exchange ON public.futures_contracts USING btree (series_id, exchange);

CREATE INDEX ix_instrument_lifecycle_events_available_at ON public.instrument_lifecycle_events USING btree (available_at);

CREATE INDEX ix_instrument_lifecycle_events_effective_date ON public.instrument_lifecycle_events USING btree (effective_date);

CREATE INDEX ix_instrument_lifecycle_events_event_type ON public.instrument_lifecycle_events USING btree (event_type);

CREATE INDEX ix_instrument_lifecycle_events_symbol ON public.instrument_lifecycle_events USING btree (symbol);

CREATE INDEX ix_instrument_names_code_valid ON public.instrument_names USING btree (instrument_code, valid_from);

CREATE INDEX ix_instrument_names_instrument_code ON public.instrument_names USING btree (instrument_code);

CREATE UNIQUE INDEX ix_instruments_code ON public.instruments USING btree (code);

CREATE INDEX ix_instruments_listing_board ON public.instruments USING btree (listing_board);

CREATE INDEX ix_instruments_market ON public.instruments USING btree (market);

CREATE INDEX ix_instruments_market_type ON public.instruments USING btree (market, instrument_type);

CREATE INDEX ix_instruments_status ON public.instruments USING btree (status);

CREATE INDEX ix_instruments_type ON public.instruments USING btree (instrument_type);

CREATE INDEX ix_lifecycle_effective_symbol ON public.instrument_lifecycle_events USING btree (effective_date, symbol);

CREATE INDEX ix_lifecycle_symbol_effective ON public.instrument_lifecycle_events USING btree (symbol, effective_date);

CREATE INDEX ix_mcp_audit_events_operation_id ON public.mcp_audit_events USING btree (operation_id);

CREATE INDEX ix_mcp_audit_events_recorded_at ON public.mcp_audit_events USING btree (recorded_at);

CREATE INDEX ix_mcp_audit_events_tool_name ON public.mcp_audit_events USING btree (tool_name);

CREATE UNIQUE INDEX ix_mcp_clients_client_id ON public.mcp_clients USING btree (client_id);

CREATE UNIQUE INDEX ix_mcp_clients_name ON public.mcp_clients USING btree (name);

CREATE UNIQUE INDEX ix_mcp_clients_token_hash ON public.mcp_clients USING btree (token_hash);

CREATE INDEX ix_orders_account_id ON public.orders USING btree (account_id);

CREATE INDEX ix_orders_account_status ON public.orders USING btree (account_id, status);

CREATE INDEX ix_orders_broker_order_id ON public.orders USING btree (broker_order_id);

CREATE UNIQUE INDEX ix_orders_client_order_id ON public.orders USING btree (client_order_id);

CREATE INDEX ix_orders_created_at ON public.orders USING btree (created_at);

CREATE INDEX ix_orders_status ON public.orders USING btree (status);

CREATE INDEX ix_orders_strategy_id ON public.orders USING btree (strategy_id);

CREATE INDEX ix_orders_symbol ON public.orders USING btree (symbol);

CREATE INDEX ix_orders_symbol_created ON public.orders USING btree (symbol, created_at);

CREATE INDEX ix_positions_account_id ON public.positions USING btree (account_id);

CREATE INDEX ix_positions_market ON public.positions USING btree (market);

CREATE INDEX ix_positions_symbol ON public.positions USING btree (symbol);

CREATE INDEX ix_reconciliation_logs_account_id ON public.reconciliation_logs USING btree (account_id);

CREATE INDEX ix_reconciliation_logs_snapshot_at ON public.reconciliation_logs USING btree (snapshot_at);

CREATE INDEX ix_release_instrument_code ON public.research_dataset_release_instruments USING btree (code, release_id);

CREATE INDEX ix_release_instrument_missing ON public.research_dataset_release_instruments USING btree (release_id, missing_sessions);

CREATE INDEX ix_release_instrument_type ON public.research_dataset_release_instruments USING btree (release_id, instrument_type, ready);

CREATE UNIQUE INDEX ix_research_audit_events_audit_id ON public.research_audit_events USING btree (audit_id);

CREATE INDEX ix_research_audit_events_client_occurred ON public.research_audit_events USING btree (client_id, occurred_at DESC);

CREATE INDEX ix_research_audit_events_entity ON public.research_audit_events USING btree (entity_type, entity_id);

CREATE INDEX ix_research_audit_events_occurred ON public.research_audit_events USING btree (occurred_at DESC);

CREATE INDEX ix_research_audit_events_outcome ON public.research_audit_events USING btree (outcome);

CREATE INDEX ix_research_audit_events_topic_occurred ON public.research_audit_events USING btree (topic_id, occurred_at DESC);

CREATE INDEX ix_research_balance_period_symbol ON public.research_balance_sheets USING btree (report_period, symbol);

CREATE INDEX ix_research_balance_sheets_available_at ON public.research_balance_sheets USING btree (available_at);

CREATE INDEX ix_research_balance_symbol_period ON public.research_balance_sheets USING btree (symbol, report_period);

CREATE INDEX ix_research_batch_lookup ON public.research_sync_batches USING btree (dataset, source, status, published_at);

CREATE INDEX ix_research_cashflow_period_symbol ON public.research_cashflow_statements USING btree (report_period, symbol);

CREATE INDEX ix_research_cashflow_statements_available_at ON public.research_cashflow_statements USING btree (available_at);

CREATE INDEX ix_research_cashflow_symbol_period ON public.research_cashflow_statements USING btree (symbol, report_period);

CREATE UNIQUE INDEX ix_research_code_artifacts_artifact_id ON public.research_code_artifacts USING btree (artifact_id);

CREATE INDEX ix_research_code_artifacts_created_at ON public.research_code_artifacts USING btree (created_at);

CREATE INDEX ix_research_code_artifacts_kind ON public.research_code_artifacts USING btree (kind);

CREATE INDEX ix_research_code_artifacts_kind_name_promotion ON public.research_code_artifacts USING btree (kind, name, promotion_status);

CREATE INDEX ix_research_code_artifacts_kind_name_status ON public.research_code_artifacts USING btree (kind, name, status);

CREATE INDEX ix_research_code_artifacts_name ON public.research_code_artifacts USING btree (name);

CREATE INDEX ix_research_code_artifacts_promotion_status ON public.research_code_artifacts USING btree (promotion_status);

CREATE INDEX ix_research_code_artifacts_screen_run_id ON public.research_code_artifacts USING btree (screen_run_id);

CREATE INDEX ix_research_code_artifacts_status ON public.research_code_artifacts USING btree (status);

CREATE INDEX ix_research_code_artifacts_validation_experiment_id ON public.research_code_artifacts USING btree (validation_experiment_id);

CREATE INDEX ix_research_code_runs_created_at ON public.research_code_runs USING btree (created_at);

CREATE INDEX ix_research_code_runs_job_id ON public.research_code_runs USING btree (job_id);

CREATE INDEX ix_research_code_runs_kind ON public.research_code_runs USING btree (kind);

CREATE INDEX ix_research_code_runs_kind_name_status ON public.research_code_runs USING btree (kind, name, status);

CREATE INDEX ix_research_code_runs_name ON public.research_code_runs USING btree (name);

CREATE INDEX ix_research_code_runs_output_snapshot_id ON public.research_code_runs USING btree (output_snapshot_id);

CREATE UNIQUE INDEX ix_research_code_runs_run_id ON public.research_code_runs USING btree (run_id);

CREATE INDEX ix_research_code_runs_status ON public.research_code_runs USING btree (status);

CREATE INDEX ix_research_daily_date_symbol ON public.research_daily_metrics USING btree (trade_date, symbol);

CREATE INDEX ix_research_daily_metrics_available_at ON public.research_daily_metrics USING btree (available_at);

CREATE INDEX ix_research_daily_metrics_batch_id ON public.research_daily_metrics USING btree (batch_id);

CREATE INDEX ix_research_daily_symbol_date ON public.research_daily_metrics USING btree (symbol, trade_date);

CREATE INDEX ix_research_dataset_release_instruments_release_id ON public.research_dataset_release_instruments USING btree (release_id);

CREATE INDEX ix_research_dataset_release_lookup ON public.research_dataset_releases USING btree (dataset_name, source, quality_status, published_at);

CREATE INDEX ix_research_dataset_releases_dataset_name ON public.research_dataset_releases USING btree (dataset_name);

CREATE INDEX ix_research_dataset_releases_published_at ON public.research_dataset_releases USING btree (published_at);

CREATE INDEX ix_research_dataset_releases_quality_status ON public.research_dataset_releases USING btree (quality_status);

CREATE UNIQUE INDEX ix_research_dataset_releases_release_checksum ON public.research_dataset_releases USING btree (release_checksum);

CREATE UNIQUE INDEX ix_research_dataset_releases_release_id ON public.research_dataset_releases USING btree (release_id);

CREATE INDEX ix_research_dataset_releases_source ON public.research_dataset_releases USING btree (source);

CREATE INDEX ix_research_dividend_ex_date ON public.research_dividends USING btree (ex_date);

CREATE INDEX ix_research_dividend_symbol_period ON public.research_dividends USING btree (symbol, report_period);

CREATE INDEX ix_research_dividends_available_at ON public.research_dividends USING btree (available_at);

CREATE INDEX ix_research_experiment_status_created ON public.research_experiments USING btree (status, created_at);

CREATE INDEX ix_research_experiments_created_at ON public.research_experiments USING btree (created_at);

CREATE UNIQUE INDEX ix_research_experiments_experiment_id ON public.research_experiments USING btree (experiment_id);

CREATE INDEX ix_research_experiments_status ON public.research_experiments USING btree (status);

CREATE INDEX ix_research_experiments_supersedes_id ON public.research_experiments USING btree (supersedes_id);

CREATE INDEX ix_research_experiments_version_checksum ON public.research_experiments USING btree (version_checksum);

CREATE INDEX ix_research_factor_series_code_artifact ON public.research_factor_series USING btree (code_artifact);

CREATE INDEX ix_research_factor_series_release_id ON public.research_factor_series USING btree (release_id);

CREATE INDEX ix_research_factor_series_release_window ON public.research_factor_series USING btree (release_id, window_start, window_end);

CREATE UNIQUE INDEX ix_research_factor_series_series_id ON public.research_factor_series USING btree (series_id);

CREATE UNIQUE INDEX ix_research_factor_series_series_key ON public.research_factor_series USING btree (series_key);

CREATE INDEX ix_research_financial_indicators_available_at ON public.research_financial_indicators USING btree (available_at);

CREATE INDEX ix_research_financial_indicators_batch_id ON public.research_financial_indicators USING btree (batch_id);

CREATE INDEX ix_research_financial_period_symbol ON public.research_financial_indicators USING btree (report_period, symbol);

CREATE INDEX ix_research_financial_symbol_period ON public.research_financial_indicators USING btree (symbol, report_period);

CREATE INDEX ix_research_income_period_symbol ON public.research_income_statements USING btree (report_period, symbol);

CREATE INDEX ix_research_income_statements_available_at ON public.research_income_statements USING btree (available_at);

CREATE INDEX ix_research_income_symbol_period ON public.research_income_statements USING btree (symbol, report_period);

CREATE INDEX ix_research_industry_classifications_batch_id ON public.research_industry_classifications USING btree (batch_id);

CREATE INDEX ix_research_industry_memberships_available_at ON public.research_industry_memberships USING btree (available_at);

CREATE INDEX ix_research_industry_memberships_batch_id ON public.research_industry_memberships USING btree (batch_id);

CREATE INDEX ix_research_industry_taxonomy_level ON public.research_industry_classifications USING btree (taxonomy, level, industry_code);

CREATE INDEX ix_research_instrument_profiles_available_at ON public.research_instrument_profiles USING btree (available_at);

CREATE INDEX ix_research_instrument_profiles_batch_id ON public.research_instrument_profiles USING btree (batch_id);

CREATE INDEX ix_research_membership_symbol_valid ON public.research_industry_memberships USING btree (symbol, valid_from, valid_to);

CREATE INDEX ix_research_membership_valid_symbol ON public.research_industry_memberships USING btree (valid_from, valid_to, symbol);

CREATE INDEX ix_research_memories_conversation_id ON public.research_memories USING btree (conversation_id);

CREATE INDEX ix_research_memories_created_at ON public.research_memories USING btree (created_at);

CREATE UNIQUE INDEX ix_research_memories_memory_id ON public.research_memories USING btree (memory_id);

CREATE INDEX ix_research_memories_memory_type ON public.research_memories USING btree (memory_type);

CREATE INDEX ix_research_memories_status ON public.research_memories USING btree (status);

CREATE INDEX ix_research_memories_supersedes_id ON public.research_memories USING btree (supersedes_id);

CREATE INDEX ix_research_memory_status_type_created ON public.research_memories USING btree (status, memory_type, created_at);

CREATE INDEX ix_research_profile_date_symbol ON public.research_instrument_profiles USING btree (list_date, symbol);

CREATE INDEX ix_research_profile_symbol_date ON public.research_instrument_profiles USING btree (symbol, list_date);

CREATE INDEX ix_research_run_artifact_history ON public.research_run_artifacts USING btree (run_id, decision_id, sequence);

CREATE INDEX ix_research_run_artifacts_decision_id ON public.research_run_artifacts USING btree (decision_id);

CREATE INDEX ix_research_run_artifacts_run_id ON public.research_run_artifacts USING btree (run_id);

CREATE INDEX ix_research_run_artifacts_stage ON public.research_run_artifacts USING btree (stage);

CREATE INDEX ix_research_run_artifacts_trace_id ON public.research_run_artifacts USING btree (trace_id);

CREATE INDEX ix_research_runs_created_at ON public.research_runs USING btree (created_at);

CREATE INDEX ix_research_runs_job_id ON public.research_runs USING btree (job_id);

CREATE INDEX ix_research_runs_manifest_checksum ON public.research_runs USING btree (manifest_checksum);

CREATE INDEX ix_research_runs_run_id ON public.research_runs USING btree (run_id);

CREATE INDEX ix_research_runs_status ON public.research_runs USING btree (status);

CREATE INDEX ix_research_runs_strategy_id ON public.research_runs USING btree (strategy_id);

CREATE INDEX ix_research_runs_strategy_kind ON public.research_runs USING btree (strategy_kind);

CREATE INDEX ix_research_strategy_spec_history ON public.research_strategy_specs USING btree (strategy_id, version);

CREATE INDEX ix_research_strategy_specs_checksum ON public.research_strategy_specs USING btree (checksum);

CREATE INDEX ix_research_strategy_specs_status ON public.research_strategy_specs USING btree (status);

CREATE INDEX ix_research_strategy_specs_strategy_id ON public.research_strategy_specs USING btree (strategy_id);

CREATE INDEX ix_research_strategy_specs_strategy_kind ON public.research_strategy_specs USING btree (strategy_kind);

CREATE INDEX ix_research_suspension_date_symbol ON public.research_suspensions USING btree (trade_date, symbol);

CREATE INDEX ix_research_suspension_symbol_date ON public.research_suspensions USING btree (symbol, trade_date);

CREATE INDEX ix_research_sync_batches_dataset ON public.research_sync_batches USING btree (dataset);

CREATE INDEX ix_research_sync_batches_published_at ON public.research_sync_batches USING btree (published_at);

CREATE INDEX ix_research_sync_batches_source ON public.research_sync_batches USING btree (source);

CREATE INDEX ix_research_sync_batches_status ON public.research_sync_batches USING btree (status);

CREATE INDEX ix_research_topic_action_receipts_entity ON public.research_topic_action_receipts USING btree (entity_type, entity_id);

CREATE INDEX ix_research_topic_action_receipts_entity_id ON public.research_topic_action_receipts USING btree (entity_id);

CREATE INDEX ix_research_topic_action_receipts_topic_id ON public.research_topic_action_receipts USING btree (topic_id);

CREATE UNIQUE INDEX ix_research_topic_entries_entry_id ON public.research_topic_entries USING btree (entry_id);

CREATE INDEX ix_research_topic_entries_topic_id ON public.research_topic_entries USING btree (topic_id);

CREATE INDEX ix_research_topic_links_entity ON public.research_topic_links USING btree (entity_type, entity_id);

CREATE INDEX ix_research_topic_links_topic_created ON public.research_topic_links USING btree (topic_id, created_at DESC);

CREATE INDEX ix_research_topics_status_updated ON public.research_topics USING btree (status, updated_at DESC);

CREATE UNIQUE INDEX ix_research_topics_topic_id ON public.research_topics USING btree (topic_id);

CREATE INDEX ix_research_trial_experiment_status ON public.research_trials USING btree (experiment_id, status);

CREATE INDEX ix_research_trials_experiment_id ON public.research_trials USING btree (experiment_id);

CREATE INDEX ix_research_trials_status ON public.research_trials USING btree (status);

CREATE UNIQUE INDEX ix_research_trials_trial_id ON public.research_trials USING btree (trial_id);

CREATE INDEX ix_simulation_accounts_created_at ON public.simulation_accounts USING btree (created_at);

CREATE UNIQUE INDEX ix_simulation_accounts_simulation_account_id ON public.simulation_accounts USING btree (simulation_account_id);

CREATE INDEX ix_simulation_accounts_status ON public.simulation_accounts USING btree (status);

CREATE INDEX ix_simulation_audit_action ON public.simulation_audit USING btree (action);

CREATE UNIQUE INDEX ix_simulation_audit_audit_id ON public.simulation_audit USING btree (audit_id);

CREATE INDEX ix_simulation_audit_created_at ON public.simulation_audit USING btree (created_at);

CREATE INDEX ix_simulation_audit_simulation_account_id ON public.simulation_audit USING btree (simulation_account_id);

CREATE INDEX ix_simulation_audit_simulation_session_id ON public.simulation_audit USING btree (simulation_session_id);

CREATE INDEX ix_simulation_decisions_created_at ON public.simulation_decisions USING btree (created_at);

CREATE INDEX ix_simulation_decisions_simulation_session_id ON public.simulation_decisions USING btree (simulation_session_id);

CREATE INDEX ix_simulation_decisions_source_decision_id ON public.simulation_decisions USING btree (source_decision_id);

CREATE INDEX ix_simulation_decisions_source_run_id ON public.simulation_decisions USING btree (source_run_id);

CREATE INDEX ix_simulation_decisions_status ON public.simulation_decisions USING btree (status);

CREATE INDEX ix_simulation_fills_filled_at ON public.simulation_fills USING btree (filled_at);

CREATE INDEX ix_simulation_fills_simulation_account_id ON public.simulation_fills USING btree (simulation_account_id);

CREATE UNIQUE INDEX ix_simulation_fills_simulation_fill_id ON public.simulation_fills USING btree (simulation_fill_id);

CREATE INDEX ix_simulation_fills_simulation_order_id ON public.simulation_fills USING btree (simulation_order_id);

CREATE INDEX ix_simulation_fills_simulation_session_id ON public.simulation_fills USING btree (simulation_session_id);

CREATE INDEX ix_simulation_fills_symbol ON public.simulation_fills USING btree (symbol);

CREATE INDEX ix_simulation_ledger_event_type ON public.simulation_ledger USING btree (event_type);

CREATE UNIQUE INDEX ix_simulation_ledger_ledger_id ON public.simulation_ledger USING btree (ledger_id);

CREATE INDEX ix_simulation_ledger_occurred_at ON public.simulation_ledger USING btree (occurred_at);

CREATE INDEX ix_simulation_ledger_reference_id ON public.simulation_ledger USING btree (reference_id);

CREATE INDEX ix_simulation_ledger_simulation_account_id ON public.simulation_ledger USING btree (simulation_account_id);

CREATE INDEX ix_simulation_ledger_simulation_session_id ON public.simulation_ledger USING btree (simulation_session_id);

CREATE INDEX ix_simulation_market_events_simulation_session_id ON public.simulation_market_events USING btree (simulation_session_id);

CREATE INDEX ix_simulation_market_events_status ON public.simulation_market_events USING btree (status);

CREATE INDEX ix_simulation_market_events_symbol ON public.simulation_market_events USING btree (symbol);

CREATE INDEX ix_simulation_market_events_timestamp ON public.simulation_market_events USING btree ("timestamp");

CREATE INDEX ix_simulation_market_symbol_time ON public.simulation_market_events USING btree (simulation_session_id, symbol, "timestamp");

CREATE INDEX ix_simulation_orders_created_at ON public.simulation_orders USING btree (created_at);

CREATE INDEX ix_simulation_orders_decision_id ON public.simulation_orders USING btree (decision_id);

CREATE INDEX ix_simulation_orders_eligible_after ON public.simulation_orders USING btree (eligible_after);

CREATE INDEX ix_simulation_orders_session_status ON public.simulation_orders USING btree (simulation_session_id, status);

CREATE INDEX ix_simulation_orders_signal_trace_id ON public.simulation_orders USING btree (signal_trace_id);

CREATE INDEX ix_simulation_orders_simulation_account_id ON public.simulation_orders USING btree (simulation_account_id);

CREATE UNIQUE INDEX ix_simulation_orders_simulation_order_id ON public.simulation_orders USING btree (simulation_order_id);

CREATE INDEX ix_simulation_orders_simulation_session_id ON public.simulation_orders USING btree (simulation_session_id);

CREATE INDEX ix_simulation_orders_status ON public.simulation_orders USING btree (status);

CREATE INDEX ix_simulation_orders_strategy_id ON public.simulation_orders USING btree (strategy_id);

CREATE INDEX ix_simulation_orders_symbol ON public.simulation_orders USING btree (symbol);

CREATE INDEX ix_simulation_positions_simulation_account_id ON public.simulation_positions USING btree (simulation_account_id);

CREATE INDEX ix_simulation_positions_symbol ON public.simulation_positions USING btree (symbol);

CREATE INDEX ix_simulation_sessions_account_status ON public.simulation_sessions USING btree (simulation_account_id, status);

CREATE INDEX ix_simulation_sessions_created_at ON public.simulation_sessions USING btree (created_at);

CREATE INDEX ix_simulation_sessions_data_release_id ON public.simulation_sessions USING btree (data_release_id);

CREATE INDEX ix_simulation_sessions_promotion_status ON public.simulation_sessions USING btree (promotion_status);

CREATE INDEX ix_simulation_sessions_reset_of_session_id ON public.simulation_sessions USING btree (reset_of_session_id);

CREATE INDEX ix_simulation_sessions_simulation_account_id ON public.simulation_sessions USING btree (simulation_account_id);

CREATE UNIQUE INDEX ix_simulation_sessions_simulation_session_id ON public.simulation_sessions USING btree (simulation_session_id);

CREATE INDEX ix_simulation_sessions_status ON public.simulation_sessions USING btree (status);

CREATE INDEX ix_simulation_sessions_strategy_id ON public.simulation_sessions USING btree (strategy_id);

CREATE INDEX ix_simulation_sessions_validation_run_id ON public.simulation_sessions USING btree (validation_run_id);

CREATE UNIQUE INDEX ix_strategy_presets_name ON public.strategy_presets USING btree (name);

CREATE INDEX ix_strategy_presets_strategy ON public.strategy_presets USING btree (strategy);

CREATE INDEX ix_trade_cal_open_date ON public.trade_cal USING btree (exchange, is_open, cal_date);

CREATE INDEX ix_watchlist_items_symbol_code ON public.watchlist_items USING btree (symbol_code);

CREATE INDEX ix_watchlist_items_watchlist_id ON public.watchlist_items USING btree (watchlist_id);

CREATE INDEX ix_watchlists_name ON public.watchlists USING btree (name);

CREATE UNIQUE INDEX uq_backfill_idempotency_active ON public.data_backfill_requests (idempotency_key) WHERE status NOT IN ('failed', 'cancelled');

CREATE UNIQUE INDEX uq_background_jobs_idempotency_active ON public.background_jobs (idempotency_key) WHERE status NOT IN ('failed', 'cancelled');

CREATE UNIQUE INDEX uq_research_audit_client_event ON public.research_audit_events USING btree (client_id, idempotency_key) WHERE (((trust)::text = 'client_declared'::text) AND (idempotency_key IS NOT NULL));

CREATE UNIQUE INDEX uq_research_topic_links_operation ON public.research_topic_links USING btree (operation_id) WHERE (operation_id IS NOT NULL);

CREATE UNIQUE INDEX uq_research_topics_idempotency_key ON public.research_topics USING btree (idempotency_key) WHERE (idempotency_key IS NOT NULL);

ALTER TABLE ONLY public.data_backfill_request_items
    ADD CONSTRAINT data_backfill_request_items_request_id_fkey FOREIGN KEY (request_id) REFERENCES public.data_backfill_requests(request_id) ON DELETE CASCADE;

ALTER TABLE ONLY public.factor_experiments
    ADD CONSTRAINT factor_experiments_dataset_release_id_fkey FOREIGN KEY (dataset_release_id) REFERENCES public.research_dataset_releases(release_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.factor_experiments
    ADD CONSTRAINT factor_experiments_feature_snapshot_id_fkey FOREIGN KEY (feature_snapshot_id) REFERENCES public.factor_feature_snapshots(snapshot_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.factor_experiments
    ADD CONSTRAINT factor_experiments_validation_experiment_id_fkey FOREIGN KEY (validation_experiment_id) REFERENCES public.research_experiments(experiment_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.factor_feature_snapshots
    ADD CONSTRAINT factor_feature_snapshots_dataset_release_id_fkey FOREIGN KEY (dataset_release_id) REFERENCES public.research_dataset_releases(release_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.factor_signals
    ADD CONSTRAINT factor_signals_feature_snapshot_id_fkey FOREIGN KEY (feature_snapshot_id) REFERENCES public.factor_feature_snapshots(snapshot_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.factor_signals
    ADD CONSTRAINT factor_signals_validation_experiment_id_fkey FOREIGN KEY (validation_experiment_id) REFERENCES public.research_experiments(experiment_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.factor_values
    ADD CONSTRAINT factor_values_snapshot_id_fkey FOREIGN KEY (snapshot_id) REFERENCES public.factor_snapshots(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.fills
    ADD CONSTRAINT fills_client_order_id_fkey FOREIGN KEY (client_order_id) REFERENCES public.orders(client_order_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.research_balance_sheets
    ADD CONSTRAINT research_balance_sheets_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_cashflow_statements
    ADD CONSTRAINT research_cashflow_statements_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_daily_metrics
    ADD CONSTRAINT research_daily_metrics_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_dataset_release_instruments
    ADD CONSTRAINT research_dataset_release_instruments_release_id_fkey FOREIGN KEY (release_id) REFERENCES public.research_dataset_releases(release_id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_dividends
    ADD CONSTRAINT research_dividends_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_financial_indicators
    ADD CONSTRAINT research_financial_indicators_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_income_statements
    ADD CONSTRAINT research_income_statements_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_industry_classifications
    ADD CONSTRAINT research_industry_classifications_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_industry_memberships
    ADD CONSTRAINT research_industry_memberships_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_instrument_profiles
    ADD CONSTRAINT research_instrument_profiles_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_run_artifacts
    ADD CONSTRAINT research_run_artifacts_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.research_runs(run_id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_suspensions
    ADD CONSTRAINT research_suspensions_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.research_sync_batches(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.research_trials
    ADD CONSTRAINT research_trials_experiment_id_fkey FOREIGN KEY (experiment_id) REFERENCES public.research_experiments(experiment_id) ON DELETE CASCADE;

ALTER TABLE ONLY public.simulation_decisions
    ADD CONSTRAINT simulation_decisions_simulation_session_id_fkey FOREIGN KEY (simulation_session_id) REFERENCES public.simulation_sessions(simulation_session_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.simulation_fills
    ADD CONSTRAINT simulation_fills_simulation_order_id_fkey FOREIGN KEY (simulation_order_id) REFERENCES public.simulation_orders(simulation_order_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.simulation_market_events
    ADD CONSTRAINT simulation_market_events_simulation_session_id_fkey FOREIGN KEY (simulation_session_id) REFERENCES public.simulation_sessions(simulation_session_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.simulation_orders
    ADD CONSTRAINT simulation_orders_simulation_session_id_fkey FOREIGN KEY (simulation_session_id) REFERENCES public.simulation_sessions(simulation_session_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.simulation_sessions
    ADD CONSTRAINT simulation_sessions_simulation_account_id_fkey FOREIGN KEY (simulation_account_id) REFERENCES public.simulation_accounts(simulation_account_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.simulation_sessions
    ADD CONSTRAINT simulation_sessions_validation_run_id_fkey FOREIGN KEY (validation_run_id) REFERENCES public.research_runs(run_id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.watchlist_items
    ADD CONSTRAINT watchlist_items_watchlist_id_fkey FOREIGN KEY (watchlist_id) REFERENCES public.watchlists(id) ON DELETE CASCADE;
