import test from 'node:test';
import assert from 'node:assert/strict';
import { assertTypeable, BoxCountMismatch, codeWriter, pluginMouse, targetWriter, TypingRefused } from '../scripts/type-fill.mjs';

// No pacing or mouse in unit tests unless a test asks for them.
const quiet = { pace: async () => 0, mouse: { moveTo: async () => null } };

function typingLocator({ press = true } = {}) {
  let value = 'stale text';
  const calls = [];
  const result = {
    calls,
    async fill(text) { calls.push(['fill', text]); value = text; },
    async pressSequentially(text) { calls.push(['pressSequentially', text]); value += text; },
    evaluate: async fn => fn({ type: 'text', value, getBoundingClientRect: () => ({ width: 120 }) }),
    get value() { return value; },
  };
  if (press) result.press = async key => {
    calls.push(['press', key]);
    if (key === 'Backspace') value = '';
  };
  return result;
}

test('a locator is cleared with keys that never carry the value, then typed', async () => {
  const field = typingLocator();
  await targetWriter({ id: 'tab' }, field, quiet)('hello');
  assert.deepEqual(field.calls, [['press', 'ControlOrMeta+a'], ['press', 'Backspace'], ['pressSequentially', 'hello']]);
  assert.equal(field.value, 'hello');
  const noPress = typingLocator({ press: false });
  await targetWriter({ id: 'tab' }, noPress, quiet)('hello');
  assert.deepEqual(noPress.calls, [['fill', ''], ['pressSequentially', 'hello']]);
});

test('a target with fill but no pressSequentially fills directly', async () => {
  const calls = [];
  await targetWriter({}, { fill: async value => calls.push(value) }, quiet)('value');
  assert.deepEqual(calls, ['value']);
});

test('a locator fill paces, checks, moves, checks again, then clears and types', async () => {
  const order = [];
  const target = { evaluate: async () => null, fill: async () => order.push('fill'),
    press: async key => order.push(`press ${key}`), pressSequentially: async text => order.push(`type ${text}`) };
  const write = targetWriter({}, target, {
    check: async () => order.push('check'),
    pace: async read => { order.push('pace'); await read(); },
    mouse: { moveTo: async () => { order.push('move'); return { x: 1, y: 1 }; } },
  });
  await write('pw-1');
  assert.deepEqual(order, ['pace', 'check', 'move', 'check', 'press ControlOrMeta+a', 'press Backspace', 'check', 'type pw-1']);
});

test('pacing keys are per tab', async () => {
  const keys = [];
  const pace = async read => { keys.push((await read()).key); };
  const field = typingLocator();
  const target = { ...field, press: field.press, evaluate: async () => ({ key: 'url|https://example.com/', complete: true }) };
  await targetWriter({ id: 'tab-a' }, target, { pace, mouse: quiet.mouse })('x');
  await targetWriter({ id: 'tab-b' }, target, { pace, mouse: quiet.mouse })('x');
  assert.deepEqual(keys, ['tab-a|url|https://example.com/', 'tab-b|url|https://example.com/']);
});

test('AX fills pace on the top document, then check, with no move', async () => {
  const order = [];
  const tab = { playwright: { evaluate: async () => order.push('read') },
    ax: { pressKey: async (_, key) => order.push(key), typeText: async () => order.push('typeText'), setValue: async () => order.push('setValue') } };
  const options = { check: async () => order.push('check'), pace: async read => { order.push('pace'); await read(); },
    mouse: { moveTo: async () => assert.fail('AX has no coordinates') } };
  await targetWriter(tab, { ax: 1 }, options)('123456');
  await targetWriter(tab, { ax: 1, method: 'setValue' }, options)('123456');
  assert.deepEqual(order, ['pace', 'read', 'check', 'ctrl+a', 'BackSpace', 'check', 'typeText', 'pace', 'read', 'check', 'setValue']);
});

test('a failing check stops typing at once', async () => {
  const field = typingLocator();
  let checks = 0;
  const value = 'x'.repeat(40);
  await assert.rejects(targetWriter({}, field, { ...quiet, check: async () => {
    if (++checks === 3) throw new Error('page changed');
  } })(value), /page changed/);
  assert.deepEqual(field.calls.filter(([kind]) => kind === 'pressSequentially'), [['pressSequentially', 'x'.repeat(16)]]);
});

test('control characters are refused before any call, without the value; setValue still injects', async () => {
  const calls = [];
  const tab = { playwright: { evaluate: async () => null },
    ax: { pressKey: async () => calls.push('pressKey'), typeText: async () => calls.push('typeText'),
      setValue: async (_, value) => calls.push(['setValue', value]) } };
  let checks = 0;
  const check = async () => { checks++; };
  for (const value of ['a\tb', 'a\rb', 'a\nb', 'a\u0000b', 'a\u007fb']) {
    for (const target of [{ ax: 1 }, typingLocator()]) {
      await assert.rejects(targetWriter(tab, target, { ...quiet, check })(value), error => {
        assert.ok(error instanceof TypingRefused);
        assert.ok(!error.message.includes(value) && !error.stack.includes(value));
        return true;
      });
      if (target.calls) assert.deepEqual(target.calls, []);
    }
  }
  assert.deepEqual(calls, []);
  assert.equal(checks, 0);
  await targetWriter(tab, { ax: 1, method: 'setValue' }, quiet)('a\nb');
  assert.deepEqual(calls, [['setValue', 'a\nb']]);
});

test('assertTypeable accepts plain strings and refuses others', () => {
  assertTypeable('plain text with spaces, ñ and 😀');
  for (const value of ['line\nbreak', 'tab\there', 42, undefined, null])
    assert.throws(() => assertTypeable(value), TypingRefused);
});

test('long values type in 16-character chunks without splitting a character', async () => {
  const field = typingLocator();
  const value = 'é'.repeat(15) + '😀' + 'x'.repeat(20);
  await targetWriter(null, field, quiet)(value);
  const typedChunks = field.calls.filter(([kind]) => kind === 'pressSequentially').map(([, text]) => text);
  assert.deepEqual(typedChunks, ['é'.repeat(15) + '😀', 'x'.repeat(16), 'x'.repeat(4)]);
  assert.equal(typedChunks.join(''), value);
});

test('bad targets return null', () => {
  assert.equal(targetWriter({}, null), null);
  assert.equal(targetWriter({}, {}), null);
  assert.equal(targetWriter({}, { ax: -1 }), null);
  assert.equal(targetWriter({ ax: {} }, { ax: 1 }), null);
  assert.equal(targetWriter({ ax: { setValue: async () => {} } }, { ax: 1, method: 'typeText' }), null);
});

test('a code fills an array of box locators one character each, clearing without Backspace', async () => {
  const code = '407193';
  const boxes = Array.from(code, () => typingLocator());
  await codeWriter({}, boxes, quiet)(code);
  boxes.forEach((box, i) => assert.deepEqual(box.calls, [['fill', ''], ['pressSequentially', code[i]]], `box ${i}`));
  assert.equal(boxes.map(box => box.value).join(''), code);
});

test('a code fills an array of AX boxes with setValue to clear, then typeText', async () => {
  const calls = [];
  const tab = { playwright: { evaluate: async () => null },
    ax: { pressKey: async (ax, key) => calls.push(['pressKey', ax, key]), typeText: async (ax, text) => calls.push(['typeText', ax, text]),
      setValue: async (ax, value) => calls.push(['setValue', ax, value]) } };
  await codeWriter(tab, [{ ax: 1 }, { ax: 2 }, { ax: 3 }], quiet)('123');
  assert.deepEqual(calls, [['setValue', 3, ''], ['setValue', 2, ''], ['setValue', 1, ''],
    ['typeText', 1, '1'], ['typeText', 2, '2'], ['typeText', 3, '3']]);
});

test('every box runs its own checks, and a failing check stops at that box', async () => {
  const boxes = Array.from('123456', () => typingLocator());
  let checks = 0;
  await assert.rejects(codeWriter({}, boxes, { ...quiet, check: async () => {
    if (++checks === 4) throw new Error('page changed');
  } })('123456'), /page changed/);
  assert.deepEqual(boxes[0].calls, [['fill', ''], ['pressSequentially', '1']]);
  for (const box of boxes.slice(1)) assert.deepEqual(box.calls, [['fill', '']]);
});

test('a box count that does not match the code types nothing', async () => {
  const boxes = Array.from('12345', () => typingLocator());
  await assert.rejects(codeWriter({}, boxes, quiet)('123456'), error => {
    assert.ok(error instanceof BoxCountMismatch);
    assert.ok(!error.message.includes('123456'));
    return true;
  });
  await assert.rejects(codeWriter({}, boxes, quiet)('12\n45'), TypingRefused);
  assert.ok(boxes.every(box => !box.calls.length));
});

test('a multi-character code in one single-character box is refused before clearing or typing', async () => {
  const field = typingLocator();
  field.evaluate = async fn => fn({ maxLength: 1, getBoundingClientRect: () => ({ width: 30 }) });
  await assert.rejects(codeWriter({}, field, quiet)('123456'), BoxCountMismatch);
  assert.deepEqual(field.calls, []);
});

test('a single code target types like targetWriter; bad box arrays return null', async () => {
  const field = typingLocator();
  await codeWriter({}, field, quiet)('123456');
  assert.deepEqual(field.calls, [['press', 'ControlOrMeta+a'], ['press', 'Backspace'], ['pressSequentially', '123456']]);
  assert.equal(codeWriter({}, [typingLocator()], quiet), null);
  assert.equal(codeWriter({}, Array.from({ length: 13 }, () => typingLocator()), quiet), null);
  assert.equal(codeWriter({}, [typingLocator(), null], quiet), null);
  assert.equal(codeWriter({}, [typingLocator(), { fill: async () => {} }], quiet), null);
  assert.equal(codeWriter({}, [typingLocator(), , typingLocator()], quiet), null);
});

test('only codeWriter takes arrays', () => {
  assert.equal(targetWriter({}, [typingLocator(), typingLocator()], quiet), null);
});

test('the shared plugin mouse is best effort', async () => {
  assert.equal(typeof pluginMouse.moveTo, 'function');
  assert.equal(await pluginMouse.moveTo({ id: 'no-mouse' }, typingLocator()), null);
});
