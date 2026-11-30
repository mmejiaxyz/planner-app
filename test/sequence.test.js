/* Session order (30 Nov 2026): work for a session never starts before the course's previous class. Run: node --test test/ */
const test = require('node:test');
const assert = require('node:assert/strict');
const O = require('../page/js/organize.js');
const {makeEnv} = require('./env.js');
const NOCLASS = {classes: []};
const MON = '2026-12-28';
const day = n => O.addDays(MON, n);
const S1 = day(3), S2 = day(10), S3 = day(17);   /* Thursdays */
const course = (tasks) => ({id:'sem', sessions:[{d:S1, s:'10:00', e:'12:00'}, {d:S2, s:'10:00', e:'12:00'}, {d:S3, s:'10:00', e:'12:00'}],
  deliverables:[{id:'a', title:'Session 1', date:S1}, {id:'b', title:'Session 2', date:S2}, {id:'c', title:'Session 3', date:S3}], tasks});
const task = (id, did, due, est, more = {}) => Object.assign({id, did, title:id, due, est, status:'todo', where:'desk'}, more);

test('first day: the day after the class before it; none for the first session', () => {
  const c = course([]);
  assert.equal(O.firstDayOf(c, {did:'a'}), '');
  assert.equal(O.firstDayOf(c, {did:'b'}), day(4));
  assert.equal(O.firstDayOf(c, {did:'c'}), day(11));
  assert.equal(O.firstDayOf(c, {did:'zzz'}), '');
});

test('the organizer moves session 3 work out of session 1 week and never pulls it back', () => {
  const cs = [course([task('r1','a',day(1),1), task('w1','c',day(2),1.5), task('w2','c',day(2),1), task('r2','b',day(1),1)])];
  const env = makeEnv(MON, 9*60, NOCLASS), real = JSON.parse(JSON.stringify(cs));
  const {moves} = O.organizePlan(cs, env);
  const due = id => cs[0].tasks.find(t=>t.id===id).due;
  assert.ok(due('w1') >= day(11) && due('w1') <= day(16), 'session 3 work after session 2: '+due('w1'));
  assert.ok(due('w2') >= due('w1'), 'steps keep their order');
  assert.ok(due('r2') >= day(4) && due('r2') <= day(9), 'session 2 reading after session 1: '+due('r2'));
  assert.deepEqual(O.organizeProblems(real, cs, moves, MON), []);
  const again = O.organizePlan(cs, env);
  assert.equal(again.moves.length, 0, 'a second run makes no moves');
});

test('work he placed early stays', () => {
  const cs = [course([task('w1','c',day(2),1,{pin:day(2)})])];
  O.organizePlan(cs, makeEnv(MON, 9*60, NOCLASS));
  assert.equal(cs[0].tasks[0].due, day(2));
});

test('new work is placed from the first day', () => {
  const cs = [course([])], env = makeEnv(MON, 9*60, NOCLASS);
  const r = O.fillDays(cs, [{course:'sem', did:'c', est:1, where:'desk', last:day(16), first:day(11)}, {course:'sem', did:'a', est:1, where:'desk', last:day(2), first:''}], env);
  assert.equal(r.days[0], day(11)); assert.equal(r.days[1], day(1)); assert.ok(r.fit);
});
