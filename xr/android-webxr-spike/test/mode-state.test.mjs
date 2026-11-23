import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ModeState } from '../src/nav/mode-state.js';

test('closing the shutter forces seated mode and blocks frames immediately', () => {
  const m = new ModeState({ baseMode: 'remote', scale: 10 });
  assert.equal(m.mode, 'remote');
  assert.ok(m.frameAllowed(1.0));
  m.closeShutter(5.0);
  assert.equal(m.mode, 'seated');
  assert.equal(m.effectiveGain, 0);
  assert.equal(m.frameAllowed(4.9), false, 'nothing is saved while closed, even with an older timestamp');
  assert.equal(m.setScale(3, 6), false, 'gain locked while closed');
  m.openShutter(9.0);
  assert.equal(m.mode, 'remote');
  assert.equal(m.scale, 10, 'gain restored');
  assert.equal(m.frameAllowed(7.0), false, 'a late frame timestamped inside the closed interval is refused');
  assert.equal(m.frameAllowed(9.0), false, 'interval end is inclusive');
  assert.ok(m.frameAllowed(9.001));
  assert.deepEqual(m.closedIntervals(100), [[5, 9]]);
});

test('reopening restores a manually chosen seated mode too', () => {
  const m = new ModeState({ baseMode: 'remote', scale: 1 });
  m.setBaseMode('seated', 1);
  m.closeShutter(2);
  m.openShutter(3);
  assert.equal(m.mode, 'seated');
  assert.equal(m.scale, 1);
});

test('rapid toggling (5x) yields 5 well-formed intervals and ends open + remote', () => {
  const m = new ModeState({ baseMode: 'remote', scale: 3 });
  let t = 10;
  for (let i = 0; i < 5; i++) {
    assert.ok(m.toggleShutter(t));
    t += 0.08;
    assert.ok(m.toggleShutter(t));
    t += 0.08;
  }
  assert.equal(m.shutterClosed, false);
  assert.equal(m.mode, 'remote');
  assert.equal(m.scale, 3);
  const iv = m.closedIntervals(t);
  assert.equal(iv.length, 5);
  for (const [a, b] of iv) assert.ok(b > a);
  for (let i = 1; i < iv.length; i++) assert.ok(iv[i][0] > iv[i - 1][1]);
  assert.equal(m.events.filter((e) => e.type === 'shutter_close').length, 5);
});

test('two events in the same timer tick still give a positive interval', () => {
  const m = new ModeState();
  m.closeShutter(3);
  m.openShutter(3);
  const [[a, b]] = m.closedIntervals(10);
  assert.ok(b > a);
});

test('an interval still open at export ends at the export time', () => {
  const m = new ModeState();
  m.closeShutter(42);
  assert.deepEqual(m.closedIntervals(50), [[42, 50]]);
  assert.equal(m.closeShutter(43), false, 'double close ignored');
});
