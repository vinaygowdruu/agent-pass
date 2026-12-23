-- Each program starts with no rights and gets only what it needs.
alter table billers add column if not exists kind text not null default '';  -- what the biller supplies, such as water

alter table bank_payments add column if not exists bill text not null default '';  -- what the bank says it was for
alter table payments add column if not exists has_receipt boolean not null default false;
create index if not exists payments_without_receipt on payments (id) where not has_receipt;

grant usage on schema public to gate_app, console_app, payer_app, watcher_app;
grant select, insert on audit_log to gate_app, console_app, payer_app, watcher_app;
grant select on system_state to gate_app, console_app, payer_app, watcher_app;
grant insert on alerts to gate_app, console_app, payer_app, watcher_app;

grant select on agents, billers, passes, pass_payees, payments, receipts to gate_app;
grant insert (agent_id, reference, pass_id, customer_id, bill_id, biller_id, amount_paise, req_path, req_time, req_nonce,
  req_signature, req_body, state, rule, reason, requested_at, ended_at) on payments to gate_app;
grant update (state, note) on passes to gate_app;
grant select, insert, delete on used_requests to gate_app;

grant select on agents, billers, users, sessions, login_failures, passes, pass_payees, payments, approvals, permits, receipts,
  bank_payments, alerts, heartbeats to console_app;
grant insert on sessions, login_failures, passes, pass_payees, approvals to console_app;
grant delete on sessions, login_failures to console_app;
grant update (state, note, resumed_at) on passes to console_app;
grant update (state, rule, reason, ended_at) on payments to console_app;
grant update (suspended) on agents to console_app;
grant update (running, reason, since) on system_state to console_app;

grant select on agents, billers, passes, pass_payees, payments, approvals, permits, receipts, bank_payments, heartbeats to payer_app;
grant update (state, rule, reason, tries, bank_refused, sent_at, ended_at, has_receipt) on payments to payer_app;
grant insert on permits, receipts, heartbeats to payer_app;
grant update on heartbeats to payer_app;

grant select on agents, billers, passes, pass_payees, payments, approvals, permits, bank_payments, heartbeats to watcher_app;
grant insert on bank_payments, heartbeats to watcher_app;
grant update on heartbeats to watcher_app;
grant update (running, reason, since) on system_state to watcher_app;

-- The payer may report on itself only. A false "the bank was checked" would let it settle payments wrongly.
create or replace function beat_owner() returns trigger language plpgsql as $$
begin
  if current_user = 'payer_app' and new.name <> 'payer' or current_user = 'watcher_app' and new.name = 'payer' then
    raise exception 'a program may only report on itself';
  end if;
  return new;
end $$;
drop trigger if exists beat_owner on heartbeats;
create trigger beat_owner before insert or update on heartbeats for each row execute function beat_owner();

-- Which program may move what. Column rights below say who may write; these say to where.
create or replace function payment_moves() returns trigger language plpgsql as $$
begin
  if current_user = 'gate_app' and (tg_op <> 'INSERT' or new.state not in ('REFUSED', 'WAITING', 'READY')) then
    raise exception 'the gate may only add new requests';
  end if;
  if current_user = 'console_app' and not (
       (old.state = 'WAITING' and new.state in ('READY', 'CLOSED')) or (old.state = 'READY' and new.state = 'CLOSED')) then
    raise exception 'the console may only answer or close payments that have not been sent';
  end if;
  if current_user = 'payer_app' and new.state <> old.state and not (
       (old.state = 'READY' and new.state in ('SENDING', 'CLOSED')) or (old.state = 'WAITING' and new.state = 'CLOSED')
       or (old.state = 'SENDING' and new.state in ('PAID', 'READY', 'FAILED'))) then
    raise exception 'the payer may not move a payment from % to %', old.state, new.state;
  end if;
  return new;
end $$;
drop trigger if exists payment_moves on payments;
create trigger payment_moves before insert or update on payments for each row execute function payment_moves();

create or replace function pass_moves() returns trigger language plpgsql as $$
begin
  if current_user = 'gate_app' and not (old.state = 'active' and new.state = 'paused') then
    raise exception 'the gate may only pause a pass';
  end if;
  if old.state = 'revoked' then
    raise exception 'a revoked pass stays revoked';
  end if;
  return new;
end $$;
drop trigger if exists pass_moves on passes;
create trigger pass_moves before update on passes for each row execute function pass_moves();

create index if not exists payments_by_bill on payments (bill_id);
create index if not exists payments_by_sent on payments (customer_id, agent_id, sent_at);
