/*
 * Shared writer for filling form fields key by key. Bot-detection sensors on
 * sign-in, bank, government and payment forms often reject a value that was
 * set programmatically with no key events, so fills type with real key
 * presses by default.
 *
 * Targets:
 * - { ax, method?: 'typeText' | 'setValue' }: typeText (default) first clears
 *   the field with ctrl+a and BackSpace, because typeText inserts at the
 *   caret without clearing. setValue injects the value; use it only when
 *   asked to, or when a site's typing breaks the value (a mask that
 *   reformats each key).
 * - A tab.playwright locator: pressSequentially after ControlOrMeta+A and
 *   Backspace, when the locator has them; a plain fill() otherwise.
 * The clearing keys never carry the value. Typing takes several browser
 * commands and the plugin resolves the target again for each, so the caller's
 * async check (for example, that the page is still the expected one) runs
 * before the clearing keys and before every chunk; a throw stops typing at once.
 * Typed values may not contain control characters: a line break or tab would
 * press Enter or Tab mid-value. Those throw TypingRefused before any key.
 * Like a person (human-input.mjs): the first fill on a document waits for its
 * load, then 1-2 s (the plugin's evaluate scope can't tell a document's age),
 * later fills on it pause 150-500 ms, and before typing into a locator the
 * mouse moves onto it along a curve (AX indices have no coordinates, so AX
 * fills skip the move). check() runs again after each pause or move.
 * Returns null for a bad target.
 *
 * Code fills (codeWriter) also take an ordered array of box targets for a code
 * entered one character per box: typing the whole code at the first box can
 * leave a single character, because typing may refocus that box for each key.
 * Each box clears with an empty fill or setValue rather than Backspace, which
 * code widgets read as "go back" and may use to clear the previous box.
 */
import { createPacer, createPluginMouse, readLoadState } from './human-input.mjs';

// One per module, so pacing spans helpers and fills on the same page.
const sharedPacer = createPacer();
const sharedMouse = createPluginMouse();
export const pluginMouse = sharedMouse;
const CHUNK = 16;
const CONTROL = /[\u0000-\u001f\u007f]/;

export class BoxCountMismatch extends Error {
  constructor() {
    super('The number of box targets does not match the length of the code. Nothing was typed.');
    this.name = 'BoxCountMismatch';
  }
}

export class TypingRefused extends Error {
  constructor() {
    super('The value contains a line break, tab or other control character, which typing would send as a key press. Nothing was typed.');
    this.name = 'TypingRefused';
  }
}

// For other typing routes that must refuse before any key.
export function assertTypeable(value) {
  if (typeof value !== 'string' || CONTROL.test(value)) throw new TypingRefused();
}

export function targetWriter(tab, target, { check = async () => {}, pace = sharedPacer, mouse = sharedMouse, quietClear = false } = {}) {
  // Pacing keys are per tab: in the plugin's evaluate scope a document is
  // known only by its URL. AX targets read the top document's state.
  const keyed = state => (typeof state?.key === 'string' ? { ...state, key: `${tab?.id ?? ''}|${state.key}` } : null);
  const paceTop = () => pace(async () => keyed(await tab.playwright.evaluate(readLoadState)));
  // An array has Array.prototype.fill; only codeWriter takes arrays.
  if (Array.isArray(target)) return null;
  if (target && typeof target.fill === 'function') {
    // A target without pressSequentially types by its own means.
    if (typeof target.pressSequentially !== 'function') return value => target.fill(value);
    return async value => {
      assertTypeable(value);
      await pace(async () => keyed(await target.evaluate(readLoadState)));
      await check();
      if (await mouse.moveTo(tab, target)) await check();
      if (!quietClear && typeof target.press === 'function') {
        await target.press('ControlOrMeta+a');
        await target.press('Backspace');
      } else await target.fill('');
      // The plugin caps one pressSequentially call at 5 s (50 ms per key), so
      // long values go in chunks; the caret stays in the focused field.
      const chars = Array.from(value);
      for (let i = 0; i < chars.length; i += CHUNK) {
        await check();
        await target.pressSequentially(chars.slice(i, i + CHUNK).join(''));
      }
    };
  }
  if (target && Number.isSafeInteger(target.ax) && target.ax >= 0) {
    const method = target.method ?? 'typeText';
    const ax = tab?.ax;
    if (method === 'setValue' && typeof ax?.setValue === 'function')
      return async value => {
        await paceTop();
        await check();
        await ax.setValue(target.ax, value);
      };
    if (method === 'typeText' && typeof ax?.typeText === 'function' && typeof ax.pressKey === 'function')
      return async value => {
        assertTypeable(value);
        await paceTop();
        await check();
        if (quietClear && typeof ax.setValue === 'function') await ax.setValue(target.ax, '');
        else {
          await ax.pressKey(target.ax, 'ctrl+a');
          await ax.pressKey(target.ax, 'BackSpace');
        }
        await check();
        await ax.typeText(target.ax, value);
      };
  }
  return null;
}

// For codes only: a single target as targetWriter, or an ordered array of
// 2-12 box targets that each get one character, with every box's own checks.
export function codeWriter(tab, target, options = {}) {
  if (!Array.isArray(target)) {
    const write = targetWriter(tab, target, options);
    if (!write || typeof target.evaluate !== 'function') return write;
    return async value => {
      assertTypeable(value);
      if (Array.from(value).length > 1 && await target.evaluate(el => el.maxLength === 1))
        throw new BoxCountMismatch();
      await write(value);
    };
  }
  if (target.length < 2 || target.length > 12) return null;
  // Boxes must be locators or AX targets, which get pacing and checks; holes refuse.
  const writers = Array.from(target, box => box && (typeof box.pressSequentially === 'function' || 'ax' in box)
    ? targetWriter(tab, box, { ...options, quietClear: true }) : null);
  if (writers.some(write => !write)) return null;
  return async value => {
    assertTypeable(value);
    const chars = Array.from(value);
    if (chars.length !== writers.length) throw new BoxCountMismatch();
    for (const [index, write] of writers.entries()) await write(chars[index]);
  };
}
