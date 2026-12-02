-- EnergyIQ part 3: CAT B Module 3 (edge alerts) + Module 4 (timestamps).
-- Run AFTER 002_app_features.sql. Safe to run more than once: it KEEPS all data,
-- and adds NO tables and NO columns (the tables stay the same as in the report).
-- Supabase -> SQL Editor -> New query -> paste -> Run.
--
-- The ESP32 now finds overcurrent / voltage problems itself, so these functions
-- do NOT create alerts from readings. The old ingest_reading (used by the Python
-- fake meter) is unchanged and still creates its own alerts.
--
-- A message can arrive twice (the ESP32 sends again when it gets no answer).
-- The same device + the same time = the same reading, so it is saved only once.

begin;

-- 4 decimals was too few: a 30 W load uses 0.00004 kWh in 5 s, which was saved as 0.
alter table public.energy_readings alter column energy_kwh type numeric(14,7);

-- M4F1 + M4F2: save a reading with the time the ESP32 measured it.
create or replace function public.ingest_device_reading(
  p_serial text, p_api_key uuid, p_timestamp timestamptz,
  p_voltage numeric, p_current numeric, p_power numeric, p_energy_kwh numeric,
  p_power_factor numeric default null
) returns bigint
language plpgsql security definer set search_path = public as $$
declare
  v_device  public.devices%rowtype;
  v_reading bigint;
begin
  -- "for update" makes two copies of one message wait for each other.
  select * into v_device from public.devices
   where serial_number = p_serial and api_key = p_api_key and status = 'active'
   for update;
  if not found then
    raise exception 'unknown device or wrong api key' using errcode = '28000';
  end if;
  if p_timestamp is null or p_timestamp > now() + interval '5 minutes'
     or p_timestamp < now() - interval '7 days' then
    raise exception 'bad timestamp' using errcode = '22008';
  end if;
  if p_voltage is null or p_current is null or p_power is null or p_energy_kwh is null
     or p_voltage not between 0 and 1000 or p_current not between 0 and 1000
     or p_power not between 0 and 1000000 or p_energy_kwh not between 0 and 10000
     or p_power_factor not between 0 and 1 then
    raise exception 'reading out of range' using errcode = '22003';
  end if;

  update public.devices set last_seen_at = now() where device_id = v_device.device_id;

  select reading_id into v_reading from public.energy_readings
   where device_id = v_device.device_id and "timestamp" = p_timestamp limit 1;
  if found then
    return v_reading;
  end if;

  insert into public.energy_readings (device_id, "timestamp", voltage, current, power, energy_kwh, power_factor)
  values (v_device.device_id, p_timestamp, p_voltage, p_current, p_power, p_energy_kwh, p_power_factor)
  returning reading_id into v_reading;

  -- The alert found in this reading may have arrived first: link them.
  update public.alerts set reading_id = v_reading
   where device_id = v_device.device_id and alert_time = p_timestamp and reading_id is null;

  return v_reading;
end $$;

-- M3F1 + M3F2 + M3F4: save an alert that the ESP32 found.
create or replace function public.ingest_device_alert(
  p_serial text, p_api_key uuid, p_timestamp timestamptz,
  p_alert_type text, p_value numeric, p_limit numeric
) returns uuid
language plpgsql security definer set search_path = public as $$
declare
  v_device public.devices%rowtype;
  v_alert  uuid;
  v_sev    text;
  v_msg    text;
begin
  select * into v_device from public.devices
   where serial_number = p_serial and api_key = p_api_key and status = 'active'
   for update;
  if not found then
    raise exception 'unknown device or wrong api key' using errcode = '28000';
  end if;
  if p_timestamp is null or p_timestamp > now() + interval '5 minutes'
     or p_timestamp < now() - interval '7 days' then
    raise exception 'bad timestamp' using errcode = '22008';
  end if;
  -- 'anomaly' is not allowed here: only the AI (CAT C) may create it.
  if p_alert_type is null or p_alert_type not in ('overload', 'voltage_high', 'voltage_low')
     or p_value is null or p_limit is null
     or p_value not between 0 and 1000 or p_limit not between 0 and 1000 then
    raise exception 'bad alert' using errcode = '22023';
  end if;

  -- Already saved, or the same problem is still open from the last 10 minutes.
  select alert_id into v_alert from public.alerts a
   where a.device_id = v_device.device_id and a.alert_type = p_alert_type
     and (a.alert_time = p_timestamp
          or (not a.is_acknowledged
              and a.alert_time > p_timestamp - interval '10 minutes'
              and a.alert_time < p_timestamp + interval '10 minutes'))
   order by (a.alert_time = p_timestamp) desc limit 1;
  if found then
    return v_alert;
  end if;

  v_sev := case when p_alert_type = 'overload' then 'medium' else 'high' end;
  v_msg := case p_alert_type
    when 'overload'     then format('Current %s A is above the %s A limit', round(p_value, 2), round(p_limit, 1))
    when 'voltage_high' then format('Voltage %s V is above the %s V limit', round(p_value, 2), round(p_limit, 1))
    else                     format('Voltage %s V is below the %s V limit', round(p_value, 2), round(p_limit, 1))
  end;

  insert into public.alerts (device_id, reading_id, alert_type, severity, message, alert_time)
  values (v_device.device_id,
          (select reading_id from public.energy_readings
            where device_id = v_device.device_id and "timestamp" = p_timestamp limit 1),
          p_alert_type, v_sev, v_msg, p_timestamp)
  returning alert_id into v_alert;
  return v_alert;
end $$;

-- The ESP32 uses the same limits as the app (Settings -> Thresholds).
-- Returns "voltage_min,voltage_max,current_max", for example 210.0,250.0,20.0
create or replace function public.get_device_limits(p_serial text, p_api_key uuid)
returns text
language plpgsql stable security definer set search_path = public as $$
declare
  v_limits text;
begin
  select p.voltage_min || ',' || p.voltage_max || ',' || p.current_max into v_limits
    from public.devices d
    join public.zones z on z.zone_id = d.zone_id
    join public.profiles p on p.user_id = z.user_id
   where d.serial_number = p_serial and d.api_key = p_api_key and d.status = 'active';
  if not found then
    raise exception 'unknown device or wrong api key' using errcode = '28000';
  end if;
  return v_limits;
end $$;

revoke all on function public.ingest_device_reading from public;
revoke all on function public.ingest_device_alert from public;
revoke all on function public.get_device_limits from public;
grant execute on function public.ingest_device_reading to anon, authenticated;
grant execute on function public.ingest_device_alert to anon, authenticated;
grant execute on function public.get_device_limits to anon, authenticated;

commit;

-- Make the new functions visible to the API at once.
notify pgrst, 'reload schema';
