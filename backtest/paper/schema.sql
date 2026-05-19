-- Supabase schema for paper-trading sync.
-- Run this once in Supabase → SQL Editor for a new project.
-- Tables mirror the local file artifacts 1-to-1.

create table if not exists runs (
    run_name           text primary key,
    config_file        text not null,
    pairs              text[] not null,
    starting_equity    numeric not null,
    current_equity     numeric not null,
    started_at         timestamptz not null,
    last_tick_at       timestamptz,
    tick_count         int not null default 0
);

-- One row per (run, pair) — the agent UPSERTs on tick, DELETEs when closed.
create table if not exists positions (
    run_name           text not null references runs(run_name) on delete cascade,
    pair               text not null,
    side               text not null check (side in ('BUY','SELL')),
    entry_time         timestamptz not null,
    entry_price        numeric not null,
    stop_loss          numeric not null,
    take_profit        numeric not null,
    lots               numeric not null,
    pip_value_usd      numeric not null,
    primary key (run_name, pair)
);

create table if not exists pending_orders (
    run_name                 text not null references runs(run_name) on delete cascade,
    pair                     text not null,
    side                     text not null check (side in ('BUY','SELL')),
    order_type               text not null check (order_type in ('LIMIT','STOP')),
    entry_price              numeric not null,
    stop_loss                numeric not null,
    take_profit              numeric not null,
    signal_bar_time          timestamptz not null,
    expires_after_bar_time   timestamptz not null,
    primary key (run_name, pair)
);

create table if not exists last_decisions (
    run_name           text not null references runs(run_name) on delete cascade,
    pair               text not null,
    bar_time           timestamptz not null,
    decision           text not null,
    reason             text,
    details            jsonb,
    primary key (run_name, pair)
);

create table if not exists last_processed_bars (
    run_name           text not null references runs(run_name) on delete cascade,
    pair               text not null,
    bar_time           timestamptz not null,
    primary key (run_name, pair)
);

-- Append-only event logs.
create table if not exists trades (
    id                 bigserial primary key,
    run_name           text not null references runs(run_name) on delete cascade,
    entry_time         timestamptz not null,
    exit_time          timestamptz not null,
    pair               text not null,
    side               text not null,
    entry_price        numeric not null,
    stop_loss          numeric not null,
    take_profit        numeric not null,
    exit_price         numeric not null,
    exit_reason        text not null,
    same_bar_exit      boolean not null,
    lots               numeric not null,
    pip_value_usd      numeric not null,
    pips               numeric not null,
    r_multiple         numeric not null,
    dollar_pl          numeric not null,
    equity_after       numeric not null,
    inserted_at        timestamptz not null default now()
);
create index if not exists idx_trades_run_pair on trades(run_name, pair);
create index if not exists idx_trades_entry on trades(run_name, entry_time desc);

create table if not exists equity_snapshots (
    id                 bigserial primary key,
    run_name           text not null references runs(run_name) on delete cascade,
    timestamp          timestamptz not null,
    tick               int not null,
    equity             numeric not null,
    open_positions     int not null,
    pending_orders     int not null
);
create index if not exists idx_equity_run_ts on equity_snapshots(run_name, timestamp desc);

create table if not exists decisions (
    id                 bigserial primary key,
    run_name           text not null references runs(run_name) on delete cascade,
    bar_time           timestamptz not null,
    pair               text not null,
    decision           text not null,
    entry              numeric,
    sl                 numeric,
    tp                 numeric,
    inserted_at        timestamptz not null default now()
);
create index if not exists idx_decisions_run_pair on decisions(run_name, pair, bar_time desc);
