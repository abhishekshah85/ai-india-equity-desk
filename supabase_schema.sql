-- Run this once in Supabase SQL Editor.
-- Each signed-in user can access only their own paper account and trades.
create table if not exists public.paper_accounts (
  user_id uuid primary key references auth.users(id) on delete cascade,
  initial_capital numeric(18,2) not null default 1000000,
  cash numeric(18,2) not null default 1000000,
  realised_pnl numeric(18,2) not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.paper_trades (
  id bigint generated always as identity primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  executed_at timestamptz not null default now(),
  ticker text not null,
  side text not null check (side in ('BUY','SELL')),
  quantity integer not null check (quantity > 0),
  price numeric(18,4) not null check (price > 0),
  fees numeric(18,4) not null default 0,
  average_cost numeric(18,4) not null default 0
);

alter table public.paper_accounts enable row level security;
alter table public.paper_trades enable row level security;

drop policy if exists "users manage own paper account" on public.paper_accounts;
create policy "users manage own paper account" on public.paper_accounts
  for all to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);

drop policy if exists "users manage own paper trades" on public.paper_trades;
create policy "users manage own paper trades" on public.paper_trades
  for all to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);

create index if not exists paper_trades_user_id_id_idx on public.paper_trades(user_id, id);
