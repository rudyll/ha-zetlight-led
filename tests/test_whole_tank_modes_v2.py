"""Execute actual blueprint branches with fake states/services; no HA connection."""
import copy
from pathlib import Path
import unittest
import yaml
from jinja2 import Environment, StrictUndefined
ROOT=Path(__file__).resolve().parents[1]
class Input(str): pass
class Loader(yaml.SafeLoader): pass
Loader.add_constructor('!input',lambda l,n:Input(l.construct_scalar(n)))
BP=yaml.load((ROOT/'blueprints/automation/zetlight_led/whole_tank_modes_v2.yaml').read_text(),Loader=Loader)
FINISH=yaml.load((ROOT/'blueprints/automation/zetlight_led/whole_tank_feed_finish.yaml').read_text(),Loader=Loader)
ENV=Environment(undefined=StrictUndefined)
INPUTS=dict(feeding_switch='switch.feed',maintenance_toggle='input_boolean.maint',
 light_restore_marker='input_boolean.marker',light_entity='light.coral',pump_fan='fan.wave',
 pump_feed_button='button.feed',pump_flow_mode='sensor.flow',pump_feed_time='number.pump_feed_time',light_feed_duration='number.light_feed_duration',skimmer_supply='switch.skimmer',skimmer_dosing_pause='input_boolean.pause',return_supply='switch.return',ato_supply='switch.ato',feed_ato_restore_marker='input_boolean.feed_ato',ato_lockout='input_boolean.ato_lockout',skimmer_settle_seconds=30)
class Sim:
 def __init__(self,states=None,mode='schedule',fail=(),inputs=None,delay_hook=None):
  self.inputs=dict(INPUTS,**(inputs or {}));self.states={'switch.feed':'off','input_boolean.maint':'off','input_boolean.pause':'off','input_boolean.feed_ato':'off','input_boolean.ato_lockout':'off','switch.ato':'on',
   'input_boolean.marker':'off','light.coral':'on','fan.wave':'on','button.feed':'unknown',
   'sensor.flow':'sine','number.pump_feed_time':'5','number.light_feed_duration':'7','switch.skimmer':'on','switch.return':'on'}
  self.states.update(states or {});
  if self.states['input_boolean.maint']=='on' and 'switch.ato' not in (states or {}):self.states['switch.ato']='off'
  self.attrs={'active_mode':mode,'command_error':None};self.calls=[];self.fail=set(fail);self.delays=[];self.delay_hook=delay_hook;self.stopped=None
 def val(self,x):
  if isinstance(x,Input):return self.inputs[x]
  if isinstance(x,str) and ('{{' in x or '{%' in x):return ENV.from_string(x).render(**self.ctx).strip()
  return x
 def yes(self,x):return self.val(x)=='True'
 def run(self,trigger='mode',attribute=None,confirmation=None):
  self.ctx={'trigger':{'id':trigger,'attribute':attribute,'to_state':{'attributes':{'state_confirmation':confirmation}}},'states':lambda e:self.states.get(e,'unknown'),'is_number':lambda v: str(v).replace('.','',1).isdigit(),
   'is_state':lambda e,v:self.states.get(e,'unknown')==v,
   'state_attr':lambda e,k:self.attrs.get(k) if e=='light.coral' else None}
  self.ctx.update({k:self.val(v) for k,v in BP['variables'].items()})
  if self.yes(BP['condition'][0]['value_template']):
   try:self.exec(BP['action'])
   except RuntimeError as e:self.stopped=str(e)
  return self.calls
 def run_finish(self):
  self.ctx={'states':lambda e:self.states.get(e,'unknown'),
   'is_state':lambda e,v:self.states.get(e,'unknown')==v}
  self.ctx.update({k:self.val(v) for k,v in FINISH['variables'].items()})
  if all(self.yes(row['value_template']) for row in FINISH['condition']):
   self.exec(FINISH['action'])
  return self.calls
 def exec(self,seq):
  for row in seq:
   if 'wait_template' in row:
    if not self.yes(row['wait_template']) and not row.get('continue_on_timeout',False):return
   elif 'stop' in row:raise RuntimeError(row['stop'])
   elif 'delay' in row:
    self.delays.append(self.val(row['delay']['seconds']))
    if self.delay_hook:self.delay_hook(self)
   elif 'if' in row:self.exec(row.get('then',[]) if self.yes(row['if']) else row.get('else',[]))
   elif 'choose' in row:
    for branch in row['choose']:
     if self.yes(branch['conditions']):self.exec(branch['sequence']);break
    else:self.exec(row.get('default',[]))
   elif 'action' in row:
    service=row['action'];entity=self.val(row['target']['entity_id']);self.calls.append((service,entity))
    if (service,entity) in self.fail:
     if entity=='light.coral':self.attrs['command_error']='unconfirmed'
     if not row.get('continue_on_error'):raise RuntimeError('service failed')
     continue
    if service=='number.set_value':self.states[entity]=str(self.val(row['data']['value']))
    elif service=='button.press':self.states['sensor.flow']='feed';self.states['fan.wave']='on'
    else:
     self.states[entity]='on' if service.endswith('turn_on') else 'off'
     if entity=='light.coral':self.attrs.update(active_mode=('feeding' if self.states['switch.feed']=='on' else 'schedule') if service.endswith('turn_on') else 'off',command_error=None)
     if entity=='fan.wave' and service.endswith('turn_on'):self.states['sensor.flow']='sine'

class ModesTests(unittest.TestCase):
 def test_maintenance_order_and_marker_before_off(self):
  s=Sim({'input_boolean.maint':'on'});calls=s.run()
  self.assertEqual(calls,[('input_boolean.turn_on','input_boolean.marker'),('fan.turn_off','fan.wave'),('light.turn_off','light.coral'),('switch.turn_off','switch.skimmer'),('switch.turn_off','switch.return')])
  self.assertEqual(s.states['input_boolean.marker'],'on')
 def test_end_restores_return_skimmer_wave_then_owned_light(self):
  s=Sim({'input_boolean.marker':'on','fan.wave':'off','switch.skimmer':'off','switch.return':'off','light.coral':'off'},mode='off')
  self.assertEqual(s.run(),[('switch.turn_on','switch.return'),('fan.turn_on','fan.wave'),('switch.turn_on','switch.skimmer'),('light.turn_on','light.coral'),('input_boolean.turn_off','input_boolean.marker')])
 def test_maintenance_wins_over_feed_even_if_feed_ends(self):
  s=Sim({'input_boolean.maint':'on','switch.feed':'on'});s.run();s.calls=[];s.states['switch.feed']='off';s.run()
  self.assertEqual(s.calls,[])
  for e in ['fan.wave','switch.skimmer','switch.return','light.coral']:self.assertEqual(s.states[e],'off')
 def test_maintenance_end_while_feeding_keeps_supplies_off(self):
  s=Sim({'switch.feed':'on','input_boolean.marker':'on','fan.wave':'off','switch.skimmer':'off','switch.return':'off','light.coral':'off'},mode='off');s.run(trigger='maintenance_changed')
  self.assertEqual(s.states['switch.skimmer'],'off');self.assertEqual(s.states['switch.return'],'off')
  self.assertIn(('fan.turn_on','fan.wave'),s.calls);self.assertIn(('button.press','button.feed'),s.calls)
  self.assertEqual(s.attrs['active_mode'],'feeding')
 def test_unknown_modes_do_not_restore_but_maintenance_can_stop(self):
  for key in ['switch.feed','input_boolean.maint']:
   s=Sim({key:'unavailable'});self.assertEqual(s.run(),[])
  s=Sim({'switch.feed':'unavailable','input_boolean.maint':'on'});s.run();self.assertEqual(s.states['switch.return'],'off')
 def test_initially_off_light_stays_off_after_maintenance(self):
  s=Sim({'input_boolean.maint':'on','light.coral':'off'},mode='off');s.run();self.assertNotIn(('input_boolean.turn_on','input_boolean.marker'),s.calls)
  s.states['input_boolean.maint']='off';s.calls=[];s.run();self.assertNotIn(('light.turn_on','light.coral'),s.calls)
 def test_one_failed_stop_does_not_block_other_stops(self):
  s=Sim({'input_boolean.maint':'on'},fail=[('fan.turn_off','fan.wave')]);s.run()
  self.assertEqual(s.states['switch.return'],'off');self.assertEqual(s.states['light.coral'],'off')
 def test_failed_light_restore_keeps_marker_for_recovery(self):
  s=Sim({'input_boolean.marker':'on','light.coral':'off'},mode='off',fail=[('light.turn_on','light.coral')]);s.run()
  self.assertEqual(s.states['input_boolean.marker'],'on')
  s.fail=set();s.run(trigger='reconcile');self.assertEqual(s.states['input_boolean.marker'],'off')
 def test_unconfirmed_lamp_mode_does_not_restart_maintenance_transition(self):
  for phase in [{'input_boolean.maint':'on'},{'input_boolean.marker':'on'}]:
   s=Sim(phase)
   self.assertEqual(s.run(trigger='lamp_change',attribute='active_mode',confirmation=None),[])
   self.assertEqual(s.run(trigger='lamp_change',attribute='active_mode',confirmation='intent_only'),[])
   self.assertTrue(s.yes(BP['condition'][0]['value_template']) is False)
   s=Sim(phase)
   s.run(trigger='lamp_change',attribute='active_mode',confirmation='device_reported')
   self.assertTrue(s.calls)
  s=Sim({'input_boolean.marker':'on'})
  s.run(trigger='lamp_change',attribute='command_error',confirmation=None)
  self.assertTrue(s.calls)
 def test_native_feed_is_preserved_and_not_repressed_if_active(self):
  s=Sim({'switch.feed':'on'});s.run(trigger='feeding_changed');self.assertEqual(s.states['sensor.flow'],'feed');self.assertIn(('button.press','button.feed'),s.calls)
  s.calls=[];s.run(trigger='reconcile');self.assertNotIn(('button.press','button.feed'),s.calls)
  s.states['switch.feed']='off';s.calls=[];s.run(trigger='feeding_changed');self.assertIn(('fan.turn_on','fan.wave'),s.calls);self.assertEqual(s.states['sensor.flow'],'sine')
 def test_feeding_stops_ato_skimmer_then_return(self):
  s=Sim({'switch.feed':'on'});s.run(trigger='feeding_changed')
  self.assertEqual(s.states['switch.return'],'off');self.assertEqual(s.states['switch.skimmer'],'off');self.assertEqual(s.states['switch.ato'],'off')
  self.assertEqual(s.states['input_boolean.feed_ato'],'on')
  self.assertLess(s.calls.index(('switch.turn_off','switch.ato')),s.calls.index(('switch.turn_off','switch.skimmer')))
  self.assertLess(s.calls.index(('switch.turn_off','switch.skimmer')),s.calls.index(('switch.turn_off','switch.return')))
 def test_failed_ato_or_skimmer_stop_keeps_return_on(self):
  for failed in [('switch.turn_off','switch.ato'),('switch.turn_off','switch.skimmer')]:
   s=Sim({'switch.feed':'on'},fail=[failed]);s.run(trigger='feeding_changed')
   self.assertEqual(s.states['switch.return'],'on');self.assertIsNotNone(s.stopped)
 def test_feed_restores_only_previously_on_ato_after_return_and_lockout_check(self):
  s=Sim({'switch.feed':'on'});s.run(trigger='feeding_changed');s.states['switch.feed']='off';s.calls=[];s.run(trigger='feeding_changed')
  self.assertLess(s.calls.index(('switch.turn_on','switch.return')),s.calls.index(('switch.turn_on','switch.ato')))
  self.assertEqual(s.states['switch.ato'],'on');self.assertEqual(s.states['input_boolean.feed_ato'],'off')
  self.assertEqual(s.delays,[30,30])
  s=Sim({'switch.feed':'on','switch.ato':'off'});s.run(trigger='feeding_changed');s.states['switch.feed']='off';s.calls=[];s.run(trigger='feeding_changed')
  self.assertNotIn(('switch.turn_on','switch.ato'),s.calls)
  s=Sim({'switch.feed':'off','switch.ato':'off','input_boolean.feed_ato':'on','input_boolean.ato_lockout':'on'})
  s.run(trigger='feeding_changed');self.assertNotIn(('switch.turn_on','switch.ato'),s.calls);self.assertEqual(s.states['input_boolean.feed_ato'],'off')
 def test_feed_return_failure_keeps_ato_and_skimmer_off(self):
  s=Sim({'switch.return':'off','switch.skimmer':'off','switch.ato':'off','input_boolean.feed_ato':'on'},fail=[('switch.turn_on','switch.return')])
  s.run(trigger='feeding_changed')
  self.assertNotIn(('switch.turn_on','switch.ato'),s.calls);self.assertNotIn(('switch.turn_on','switch.skimmer'),s.calls)
 def test_feed_lockout_during_delay_abandons_auto_ato_restore(self):
  s=Sim({'switch.return':'off','switch.skimmer':'off','switch.ato':'off','input_boolean.feed_ato':'on'},delay_hook=lambda sim:sim.states.update({'input_boolean.ato_lockout':'on'}))
  s.run(trigger='feeding_changed')
  self.assertNotIn(('switch.turn_on','switch.ato'),s.calls);self.assertEqual(s.states['input_boolean.feed_ato'],'off')
 def test_maintenance_clears_feed_ato_restore_and_waits_for_separate_ato_rule(self):
  s=Sim({'input_boolean.maint':'on','switch.ato':'on','input_boolean.feed_ato':'on'});s.run(trigger='maintenance_changed')
  self.assertEqual(s.states['input_boolean.feed_ato'],'off')
  self.assertNotIn(('switch.turn_off','switch.return'),s.calls)
 def test_pump_feed_completion_ends_lamp_feeding(self):
  self.assertEqual(BP['mode'],'restart')
  self.assertFalse(any(row.get('id')=='pump_feed_finished' for row in BP['trigger']))
  self.assertEqual(FINISH['mode'],'single')
  s=Sim({'switch.feed':'on','sensor.flow':'sine'});s.run_finish()
  self.assertIn(('switch.turn_off','switch.feed'),s.calls)
  self.assertNotIn(('button.press','button.feed'),s.calls)
 def test_pump_feed_completion_restores_supplies_left_off_by_old_feed_rule(self):
  s=Sim({'switch.feed':'on','sensor.flow':'surge','switch.return':'off','switch.skimmer':'off'})
  self.assertEqual(s.run_finish(),[('switch.turn_off','switch.feed')])
  self.assertEqual(s.states['switch.return'],'off')
  s.calls=[]
  s.run(trigger='feeding_changed')
  self.assertEqual(s.calls[0],('switch.turn_on','switch.return'))
  self.assertEqual(s.states['switch.return'],'on')
  self.assertIn(('switch.turn_on','switch.skimmer'),s.calls)
  self.assertEqual(s.delays,[30])
  self.assertNotIn(('button.press','button.feed'),s.calls)
  self.assertNotIn(('fan.turn_on','fan.wave'),s.calls)
 def test_feed_report_unknown_does_not_end_early(self):
  for flow in ('unavailable','off'):
   s=Sim({'switch.feed':'on','sensor.flow':flow});s.run_finish()
   self.assertNotIn(('switch.turn_off','switch.feed'),s.calls)
  s=Sim({'switch.feed':'on','sensor.flow':'surge','input_boolean.maint':'on'})
  self.assertNotIn(('switch.turn_off','switch.feed'),s.run_finish())
 def test_reported_normal_mode_does_not_get_second_fan_command(self):
  s=Sim({'switch.feed':'off','sensor.flow':'turbulence'});s.run(trigger='feeding_changed')
  self.assertNotIn(('fan.turn_on','fan.wave'),s.calls)
 def test_fallback_duration_tracks_pump_setting_only_while_idle(self):
  s=Sim({'number.pump_feed_time':'8','number.light_feed_duration':'10'});s.run(trigger='feed_time_changed')
  self.assertEqual(s.calls,[])
  s=Sim({'number.pump_feed_time':'8','number.light_feed_duration':'7'});s.run(trigger='feed_time_changed')
  self.assertEqual(s.states['number.light_feed_duration'],'10.0')
  s=Sim({'switch.feed':'on','number.pump_feed_time':'8','number.light_feed_duration':'7'});s.run(trigger='feed_time_changed')
  self.assertNotIn(('number.set_value','number.light_feed_duration'),s.calls)
 def test_return_failure_never_starts_skimmer(self):
  s=Sim({'switch.return':'off','switch.skimmer':'off'},fail=[('switch.turn_on','switch.return')]);s.run();self.assertNotIn(('switch.turn_on','switch.skimmer'),s.calls);self.assertIsNotNone(s.stopped)
 def test_skimmer_stop_failure_keeps_return_on(self):
  s=Sim({'input_boolean.maint':'on'},fail=[('switch.turn_off','switch.skimmer')]);s.run();self.assertNotIn(('switch.turn_off','switch.return'),s.calls);self.assertEqual(s.states['switch.return'],'on');self.assertIsNotNone(s.stopped)
 def test_exact_30_second_settle_and_mode_or_power_change_cancels_skimmer(self):
  s=Sim({'switch.return':'off','switch.skimmer':'off'});s.run();self.assertEqual(s.delays,[30]);self.assertIn(('switch.turn_on','switch.skimmer'),s.calls)
  for target,value in [('switch.feed','on'),('input_boolean.maint','on'),('switch.return','off')]:
   s=Sim({'switch.return':'off','switch.skimmer':'off'},delay_hook=lambda sim,t=target,v=value:sim.states.update({t:v}));s.run();self.assertNotIn(('switch.turn_on','switch.skimmer'),s.calls);self.assertIsNotNone(s.stopped)
 def test_dosing_pause_lamp_reconcile_never_reopens_skimmer(self):
  s=Sim({'input_boolean.marker':'on','input_boolean.pause':'on','switch.skimmer':'off'})
  s.run(trigger='lamp_change')
  self.assertNotIn(('switch.turn_on','switch.skimmer'),s.calls)
  self.assertEqual(s.states['switch.skimmer'],'off')
  self.assertIn(('input_boolean.turn_off','input_boolean.marker'),s.calls)
 def test_dosing_pause_during_settle_blocks_restart(self):
  s=Sim({'switch.skimmer':'off'},delay_hook=lambda sim:sim.states.update({'input_boolean.pause':'on'}))
  s.run()
  self.assertNotIn(('switch.turn_on','switch.skimmer'),s.calls)
  self.assertEqual(s.states['switch.skimmer'],'off')
 def test_unknown_pause_fails_closed_and_unbound_keeps_old_behavior(self):
  s=Sim({'switch.skimmer':'off','input_boolean.pause':'unavailable'})
  s.run(trigger='reconcile')
  self.assertNotIn(('switch.turn_on','switch.skimmer'),s.calls)
  s=Sim({'switch.skimmer':'off'},inputs={'skimmer_dosing_pause':[]})
  s.run(trigger='reconcile')
  self.assertIn(('switch.turn_on','switch.skimmer'),s.calls)
 def test_missing_optional_targets_never_called(self):
  s=Sim({'input_boolean.maint':'on'},inputs={k:[] for k in ['pump_fan','pump_feed_button','pump_flow_mode','skimmer_supply','return_supply']});s.run()
  self.assertTrue(all(e in ['input_boolean.marker','light.coral'] for _,e in s.calls))
 def test_partial_optional_native_feed_without_fan_is_safe(self):
  s=Sim({'switch.feed':'on','sensor.flow':'feed'},inputs={'pump_fan':[]});s.run();self.assertNotIn(('button.press','button.feed'),s.calls)
 def test_failed_marker_does_not_block_maintenance_stops(self):
  s=Sim({'input_boolean.maint':'on'},fail=[('input_boolean.turn_on','input_boolean.marker')]);s.run();self.assertEqual(s.states['switch.return'],'off');self.assertEqual(s.states['light.coral'],'off')
 def test_idle_reconcile_no_actuator_command_and_lamp_change_is_ignored(self):
  self.assertEqual(Sim().run(trigger='reconcile'),[])
  self.assertEqual(Sim({'switch.feed':'on'}).run(trigger='lamp_change'),[])
 def test_active_mode_overrides_stale_off_state(self):
  s=Sim({'input_boolean.maint':'on','light.coral':'off'},mode='viewing');s.run();self.assertIn(('light.turn_off','light.coral'),s.calls)

if __name__=='__main__':unittest.main()
