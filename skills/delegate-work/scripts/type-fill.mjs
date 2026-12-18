/*
 * Shared writer for credential and code fills (vault-login, email-code,
 * sms-code, vault-save). Fills type with real key events by default: bank
 * logins behind bot sensors (Akamai on a business bank, 2026-12-03)
 * reject a value injected with no keystrokes.
 *
 * Targets:
 * - { ax, method?: 'typeText' | 'setValue' }: typeText (default) first clears
 *   the field with ctrl+a (Cmd+A on macOS) and BackSpace, because typeText
 *   inserts at the caret without clearing. setValue injects the value; use it
 *   only when asked to, or when a site's typing breaks the value.
 * - A tab.playwright locator: pressSequentially after ControlOrMeta+A and
 *   Backspace, when the locator has them; a plain fill() otherwise, or when
 *   the field is still empty after typing.
 * The clearing keys never carry the value. Typing takes several browser
 * commands and the plugin resolves the target again for each, so the caller's
 * async check (the page is still the one it authorized) runs before the
 * clearing keys and before every chunk; a throw stops typing at once.
 * Typed values may not contain control characters: a line break or tab would
 * press Enter or Tab mid-value. Those throw TypingRefused before any key.
 * Like a person, and for bot sensors (human-input.mjs): the first fill on a
 * document waits for its load, then 1-2 s (the plugin's evaluate scope can't
 * tell a document's age), later fills on it pause 150-500 ms, and before typing into a locator the mouse
 * moves onto it along a curve (AX indices have no coordinates, so AX fills
 * skip the move). check() runs again after each pause or move.
 * Returns null for a bad target.
 *
 * Code fills (codeWriter) also take an ordered array of box targets for a code
 * entered one character per box: typing the whole code at the first box left
 * one digit on a government sign-in, as typing can refocus that box for each key.
 * Code widgets read any clearing, even an empty fill, as Backspace, which in an
 * empty box means "go back" and clears the box before it: clearing each box
 * just before typing it left only the last digit on a government sign-in. So
 * the boxes clear first, last to first, and only those holding a character
 * (AX boxes can't be read, so all of them); then each box types with no clearing.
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

// For other typing routes (agent-chrome) that must refuse before any key.
export function assertTypeable(value) {
  if (typeof value !== 'string' || CONTROL.test(value)) throw new TypingRefused();
}

export function targetWriter(tab, target, { check = async () => {}, pace = sharedPacer, mouse = sharedMouse, clear = true, refill = true } = {}) {
  // Pacing keys are per tab: in the plugin's evaluate scope a document is
  // known only by its URL. AX targets read the top document's state.
  const keyed = state => (typeof state?.key === 'string' ? { ...state, key: `${tab?.id ?? ''}|${state.key}` } : null);
  const paceTop = () => pace(async () => keyed(await tab.playwright.evaluate(readLoadState)));
  // An array has Array.prototype.fill; only codeWriter takes arrays.
  if (Array.isArray(target)) return null;
  if (target && typeof target.fill === 'function') {
    // agent-chrome's fill target paces, moves and types by itself.
    if (typeof target.pressSequentially !== 'function') return value => target.fill(value);
    return async value => {
      assertTypeable(value);
      await pace(async () => keyed(await target.evaluate(readLoadState)));
      await check();
      if (await mouse.moveTo(tab, target)) await check();
      if (!clear) { /* codeWriter cleared the boxes */ }
      else if (typeof target.press === 'function') {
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
      // Some fields drop every key the plugin types (a sign-up page);
      // injecting the value is then the only way in. Not for codes (codeWriter):
      // a code field can submit itself and empty or redraw, and a refill would resend it.
      if (refill && value && await target.evaluate(el => el.value === '').catch(() => false)) {
        await check();
        await target.fill(value);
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
        if (clear) {
          await ax.pressKey(target.ax, 'ctrl+a');
          await ax.pressKey(target.ax, 'BackSpace');
          await check();
        }
        await ax.typeText(target.ax, value);
      };
  }
  return null;
}

// For codes only: a single target as targetWriter, or an ordered array of
// 2-12 box targets that each get one character, with every box's own checks.
// A single locator that looks like one digit box (maxlength 1, or at most 64 px
// wide) refuses a longer code before typing, so the caller passes every box and
// the code isn't spent: typing it there left one digit on Microsoft (2026-12-09).
// agent-chrome's targets (no pressSequentially) split boxes themselves.
export function codeWriter(tab, target, options = {}) {
  options = { ...options, refill: false };
  if (!Array.isArray(target)) {
    const write = targetWriter(tab, target, options);
    if (!write || typeof target.pressSequentially !== 'function' || typeof target.evaluate !== 'function') return write;
    return async value => {
      if (Array.from(value).length > 1 && await target.evaluate(el => {
        const width = el.getBoundingClientRect().width;
        return el.maxLength === 1 || (width > 0 && width <= 64);
      })) throw new BoxCountMismatch();
      await write(value);
    };
  }
  if (target.length < 2 || target.length > 12) return null;
  // Boxes must be locators or AX targets, which get pacing and checks; holes refuse.
  const writers = Array.from(target, box => box && (typeof box.pressSequentially === 'function' || 'ax' in box)
    ? targetWriter(tab, box, { ...options, clear: false }) : null);
  if (writers.some(write => !write)) return null;
  // Clearing carries no value. setValue boxes replace their value when they type.
  const clear = async box => {
    if (!('ax' in box)) {
      if (await box.evaluate(el => el.value)) await box.fill('');
    } else if (box.method === 'setValue') { /* nothing to clear */ }
    else if (typeof tab.ax.setValue === 'function') await tab.ax.setValue(box.ax, '');
    else {
      await tab.ax.pressKey(box.ax, 'ctrl+a');
      await tab.ax.pressKey(box.ax, 'BackSpace');
    }
  };
  return async value => {
    assertTypeable(value);
    const chars = Array.from(value);
    if (chars.length !== writers.length) throw new BoxCountMismatch();
    await options.check?.();
    for (const box of Array.from(target).reverse()) await clear(box);
    for (const [index, write] of writers.entries()) await write(chars[index]);
  };
}
