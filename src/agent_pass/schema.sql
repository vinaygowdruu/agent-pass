create table agents (
  id text primary key, name text not null, public_key bytea not null, suspended boolean not null default false);
create table billers (id text primary key, name text not null);
create table users (
  id text primary key, name text not null, role text not null check (role in ('customer', 'analyst')), password text not null);
create table sessions (token bytea primary key, user_id text not null references users, expires timestamptz not null);
create table login_failures (user_id text not null, at timestamptz not null);

create table passes (
  id text primary key, customer_id text not null references users, agent_id text not null references agents,
  per_payment_paise bigint not null check (per_payment_paise > 0),
  month_paise bigint not null check (month_paise > 0),
  approval_above_paise bigint not null check (approval_above_paise >= 0),
  created_at timestamptz not null, ends_at timestamptz not null,
  state text not null default 'active' check (state in ('active', 'paused', 'revoked')),
  note text not null default '', resumed_at timestamptz);
create unique index on passes (customer_id, agent_id) where state <> 'revoked';
create table pass_payees (
  pass_id text not null references passes, biller_id text not null references billers, primary key (pass_id, biller_id));

-- What the agent signed is kept as it came, so the payer and the watcher can check it again themselves.
create table payments (
  id bigint generated always as identity primary key,
  agent_id text not null references agents, reference text not null, pass_id text not null, customer_id text,
  bill_id text not null, biller_id text, amount_paise bigint not null check (amount_paise > 0),
  req_path text not null, req_time text not null, req_nonce text not null, req_signature text not null, req_body bytea not null,
  state text not null check (state in ('REFUSED','WAITING','READY','SENDING','PAID','CLOSED','FAILED')),
  rule text not null default '', reason text not null default '', requested_at timestamptz not null,
  tries int not null default 0, bank_refused boolean not null default false,
  sent_at timestamptz, ended_at timestamptz,
  unique (agent_id, reference));
create unique index one_live_payment on payments (bill_id) where state in ('WAITING','READY','SENDING','PAID');
create index on payments (customer_id, agent_id, requested_at);
create index on payments (state);
create index on payments (pass_id, requested_at);

create table approvals (
  payment_id bigint primary key references payments, bill_id text not null, biller_id text not null,
  amount_paise bigint not null, user_id text not null references users, at timestamptz not null);
create table permits (
  id text primary key, payment_id bigint not null references payments, issued_at timestamptz not null, expires_at timestamptz not null);
create index on permits (payment_id);
create table receipts (payment_id bigint primary key references payments, sealed text not null, at timestamptz not null);

create table bank_payments (
  seq bigint primary key, bank_ref text not null, account_ending text not null, amount_paise bigint not null,
  payment_id bigint unique references payments, seen_at timestamptz not null);
create table system_state (
  id int primary key check (id = 1), running boolean not null, reason text not null, since timestamptz not null);
create table alerts (
  id bigint generated always as identity primary key, at timestamptz not null,
  level text not null check (level in ('critical', 'warning')), message text not null, payment_id bigint references payments);
create table heartbeats (name text primary key, at timestamptz not null, good boolean not null, note text not null default '');
create table used_requests (agent_id text not null, nonce text not null, at timestamptz not null, primary key (agent_id, nonce));
create index on used_requests (agent_id, at);

create table audit_log (
  n bigint primary key, at timestamptz not null, who text not null, action text not null, detail text not null, hash bytea not null);
create function audit_is_add_only() returns trigger language plpgsql as
  $$ begin raise exception 'the audit log is add-only'; end $$;
create trigger audit_no_change before update or delete or truncate on audit_log
  for each statement execute function audit_is_add_only();
