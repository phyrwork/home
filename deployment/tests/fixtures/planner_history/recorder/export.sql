.bail on
.mode list
begin;
create temp table selected as select metadata_id, entity_id from states_meta where
 entity_id in ('binary_sensor.car_plugged_in','binary_sensor.car_charging','input_number.solar_installed_size')
 or entity_id glob '*octopus_energy*intelligent_*'
 or (entity_id glob '*octopus_energy_electricity_*' and (entity_id glob 'event.*day_rates' or entity_id glob '*_rate' or entity_id glob '*_day_rates' or entity_id glob '*_off_peak' or entity_id glob '*current_demand' or entity_id glob '*current_total_consumption'))
 or entity_id glob 'sensor.house_battery*' or entity_id glob 'input_number.house_battery*'
 or entity_id glob '*garage_inverter_control_*'
 or entity_id glob '*garage_inverter_telemetry_garage_inverter_*'
 or entity_id glob 'sensor.energy_production_*' or entity_id glob 'sensor.power_highest_peak_time_*'
 or entity_id in ('sensor.energy_current_hour','sensor.energy_next_hour','sensor.power_production_now')
 or entity_id glob 'sensor.ev_charg*'
 or entity_id in ('sensor.solar_generation_meter_daily_energy','sensor.solar_generation_meter_total_energy','sensor.solar_generation_meter_power','sensor.solar_generation_meter_power_raw');
create temp table bounds as select min(last_updated_ts) as lo,max(last_updated_ts) as hi from states where last_updated_ts>0;
select json_array('bounds',lo,hi) from bounds;
select json_array('entity',metadata_id,entity_id) from selected;
create temp table attrs(id integer primary key);
insert or ignore into attrs select attributes_id from selected cross join states using(metadata_id) where attributes_id is not null and last_updated_ts>0;
select json_array('attributes',attributes_id,json(shared_attrs)) from attrs cross join state_attributes on id=attributes_id;
select json_array('state',state_id,metadata_id,last_updated_ts,last_changed_ts,last_reported_ts,state,attributes_id) from selected cross join states using(metadata_id) where last_updated_ts>0;
create temp table metrics as select m.* from statistics_meta m join selected on statistic_id=entity_id;
select json_array('metric',id,statistic_id,unit_of_measurement,source) from metrics;
select json_array('5min',s.metadata_id,s.start_ts,s.mean,s.min,s.max,s.state,s.sum,s.mean_weight,s.last_reset_ts) from metrics m cross join statistics_short_term s on s.metadata_id=m.id;
select json_array('hour',s.metadata_id,s.start_ts,s.mean,s.min,s.max,s.state,s.sum,s.mean_weight,s.last_reset_ts) from metrics m cross join statistics s on s.metadata_id=m.id, bounds where s.start_ts+3600>lo and s.start_ts<=hi;
select json_array('complete',(select count(*) from selected cross join states using(metadata_id) where last_updated_ts>0),(select count(*) from attrs));
commit;
