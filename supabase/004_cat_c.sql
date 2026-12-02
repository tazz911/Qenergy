-- EnergyIQ part 4: CAT C (AI) - read readings for the AI, save AI anomaly alerts.
-- Run AFTER 003_cat_b.sql. Safe to run more than once: it KEEPS all data,
-- and adds NO tables and NO columns (the tables stay the same as in the report).
-- Supabase -> SQL Editor -> New query -> paste -> Run.
--
-- The AI server (ai/ folder) calls these WITH THE LOGGED-IN USER'S TOKEN that the
-- app gives it. No secret / service_role key is used anywhere: a user can only
-- ever read and alert on their OWN devices.

begin;

-- ── AI input: the user's readings, averaged per 5 minutes ─────────────────
-- One JSON value (not rows), so Supabase's 1000-row limit does not cut it off.
-- [{device_id, device_name, zone_name, t:[time...], p:[W...], v:[V...],
--   i:[A...], pf:[...]}, ...]   times are UTC.
-- "security invoker" (the default) -> Row Level Security decides what is seen.
create or replace function public.ai_readings(p_days int default 21)
returns json
language sql stable set search_path = public as $$
  with mine as (          -- the caller's own devices (uses the device + time index below)
    select d.device_id, d.device_name, z.zone_name
    from public.devices d join public.zones z on z.zone_id = d.zone_id
    where z.user_id = auth.uid()
  ), b as (
    select r.device_id,
           to_timestamp(floor(extract(epoch from r."timestamp") / 300) * 300) as t,
           avg(r.power) as p, avg(r.voltage) as v, avg(r.current) as i,
           avg(r.power_factor) as pf
    from mine m
    join public.energy_readings r
      on r.device_id = m.device_id
     and r."timestamp" >= now() - make_interval(days => least(greatest(coalesce(p_days, 21), 1), 31))
    group by 1, 2
  )
  select coalesce(json_agg(x), '[]'::json) from (
    select m.device_id, m.device_name, m.zone_name,
           json_agg(b.t order by b.t)                 as t,
           json_agg(round(b.p, 1)  order by b.t)      as p,
           json_agg(round(b.v, 1)  order by b.t)      as v,
           json_agg(round(b.i, 3)  order by b.t)      as i,
           json_agg(round(b.pf, 3) order by b.t)      as pf
    from b join mine m on m.device_id = b.device_id
    group by m.device_id, m.device_name, m.zone_name
  ) x;
$$;

-- ── AI output: save anomaly alerts (M2F1 spikes, M2F2 unusual patterns) ───
-- p_alerts = [{device_id, severity, message, alert_time}, ...]
-- Checks every item, only for the caller's own devices, alert_type is always
-- 'anomaly', and the same anomaly (same device, within 30 minutes) is saved
-- only once even though the AI runs again every few minutes.
-- Returns how many NEW alerts were saved.
create or replace function public.ai_save_alerts(p_alerts jsonb)
returns int
language plpgsql security definer set search_path = public as $$
declare
  a        jsonb;
  v_device uuid;
  v_time   timestamptz;
  v_sev    text;
  v_msg    text;
  v_new    int := 0;
begin
  if auth.uid() is null then
    raise exception 'log in first' using errcode = '28000';
  end if;
  if p_alerts is null or jsonb_typeof(p_alerts) <> 'array' or jsonb_array_length(p_alerts) > 50 then
    raise exception 'p_alerts must be a list of at most 50 alerts' using errcode = '22023';
  end if;

  for a in select * from jsonb_array_elements(p_alerts) loop
    begin
      v_device := (a->>'device_id')::uuid;
      v_time   := (a->>'alert_time')::timestamptz;
    exception when others then
      raise exception 'bad device_id or alert_time' using errcode = '22023';
    end;
    v_sev := a->>'severity';
    v_msg := left(coalesce(a->>'message', ''), 500);
    if v_sev is null or v_sev not in ('low','medium','high') or v_msg = ''
       or v_time is null or v_time > now() + interval '5 minutes' or v_time < now() - interval '32 days' then
      raise exception 'bad alert values' using errcode = '22023';
    end if;

    -- only the caller's own devices
    perform 1 from public.devices d join public.zones z on z.zone_id = d.zone_id
     where d.device_id = v_device and z.user_id = auth.uid()
     for update of d;          -- two AI runs at once wait here, so no copies
    if not found then
      raise exception 'not your device' using errcode = '42501';
    end if;

    -- already saved by an earlier run?
    perform 1 from public.alerts
     where device_id = v_device and alert_type = 'anomaly'
       and alert_time between v_time - interval '30 minutes' and v_time + interval '30 minutes';
    if found then
      continue;
    end if;

    insert into public.alerts (device_id, reading_id, alert_type, severity, message, alert_time)
    values (v_device,
            (select reading_id from public.energy_readings
              where device_id = v_device and "timestamp" between v_time - interval '5 minutes' and v_time + interval '5 minutes'
              order by abs(extract(epoch from "timestamp" - v_time)) limit 1),
            'anomaly', v_sev, v_msg, v_time);
    v_new := v_new + 1;
  end loop;
  return v_new;
end $$;

-- Only logged-in users (the AI server passes the user's own token).
revoke all on function public.ai_readings(int)     from public, anon;
revoke all on function public.ai_save_alerts(jsonb) from public, anon;
grant execute on function public.ai_readings(int)     to authenticated;
grant execute on function public.ai_save_alerts(jsonb) to authenticated;

commit;

notify pgrst, 'reload schema';
