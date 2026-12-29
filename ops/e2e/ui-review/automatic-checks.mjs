import {readFileSync} from 'node:fs';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {join} from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import {CHECK_EXCEPTIONS} from './check-exceptions.mjs';

const require = createRequire(import.meta.url);
const AXE_INJECT_SCRIPT = readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8')
  + ";window.axe.configure({allowedOrigins:['<same_origin>'],branding:{application:'playwright'}});";

// The rules every application suite audits: everything axe-core tags for WCAG 2.0, 2.1 and 2.2 at
// levels A and AA, which includes colour contrast and the 24-pixel target size, plus the experimental
// rule that a control's visible label is part of its accessible name.
const AXE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
const LABEL_IN_NAME = 'label-content-name-mismatch';
// A state's axe run takes a second or two; one far beyond that is stuck, not slow.
const CHECK_SECONDS = 60;

/**
 * Check the rendered page as it stands, without moving the pointer, focus or scroll position, so the
 * next interaction starts from the state the evidence shows. Each violation names its rule, the
 * element it concerns and what was measured.
 */
// A frame from another origin is not CEDAR's interface either. CEE's static YouTube field embeds
// YouTube's player, and axe would otherwise judge the player's own markup. Such a frame sits in a
// shadow root, which a plain selector does not reach, so the frame and each shadow host on its path
// are marked for axe to leave out, and the marks come off once the check ends.
const FOREIGN_MARK = 'data-ui-review-foreign';
export async function markForeignFrames(page) {
  return page.evaluate(mark => {
    const paths = [], ids = new Map();
    const select = element => {
      if (!ids.has(element)) {ids.set(element, String(ids.size)); element.setAttribute(mark, ids.get(element));}
      return `[${mark}="${ids.get(element)}"]`;
    };
    const walk = (root, hosts) => {
      for (const element of root.querySelectorAll('*')) {
        if (element.localName === 'iframe' && element.src) {
          const address = new URL(element.src, location.href);
          if (/^https?:$/.test(address.protocol) && address.origin !== location.origin) paths.push([...hosts, element].map(select));
        }
        if (element.shadowRoot) walk(element.shadowRoot, [...hosts, element]);
      }
    };
    walk(document, []);
    return paths;
  }, FOREIGN_MARK);
}
async function clearForeignFrameMarks(page) {
  await page.evaluate(mark => {
    const walk = root => {
      for (const element of root.querySelectorAll('*')) {
        element.removeAttribute(mark);
        if (element.shadowRoot) walk(element.shadowRoot);
      }
    };
    walk(document);
  }, FOREIGN_MARK).catch(() => {});
}

export async function automaticChecks(page, {settled = false} = {}) {
  if (!settled) await settleAnimations(page);
  // Inject axe once per main-frame document and run in-page when no non-excluded child frames
  // exist (the common case for CEDAR apps), avoiding per-state 1.2MB script re-injection and
  // blank-tab round-trips while keeping AxeBuilder for multi-frame pages. Keycloak's hidden
  // sign-in frames and marked cross-origin iframes are left out, and a stalled check times out.
  let timer;
  const limit = new Promise((_, reject) => {timer = setTimeout(() => reject(new Error(`Automatic checks did not finish within ${CHECK_SECONDS} seconds`)), CHECK_SECONDS * 1000);});
  const foreignPaths = await markForeignFrames(page);
  const exclude = ['iframe[src*="/protocol/openid-connect/"]',
    ...foreignPaths.map(path => path.length === 1 ? path[0] : {fromShadowDom: path})];
  const options = {
    runOnly: {type: 'tag', values: AXE_TAGS},
    rules: {[LABEL_IN_NAME]: {enabled: true}},
    resultTypes: ['violations'],
  };
  const run = (async () => {
    if (!await page.evaluate(() => typeof window.axe?.run === 'function')) {
      // Pass a script string so Playwright executes via Runtime.evaluate and bypasses strict CSP.
      await page.evaluate(AXE_INJECT_SCRIPT);
    }
    const frameContexts = await page.evaluate(context => window.axe.utils.getFrameContexts(context), {exclude});
    if (frameContexts.length === 0) {
      return page.evaluate(({context, opts}) => window.axe.run(context, opts).then(r => ({violations: r.violations})), {context: {exclude}, opts: options});
    }
    const builder = new AxeBuilder({page}).exclude('iframe[src*="/protocol/openid-connect/"]')
      .options({rules: {[LABEL_IN_NAME]: {enabled: true}}, resultTypes: ['violations']}).withTags(AXE_TAGS);
    for (const path of foreignPaths) builder.exclude(path.length === 1 ? path[0] : {fromShadowDom: path});
    return builder.analyze();
  })();
  run.catch(() => {});
  const axe = await Promise.race([run, limit]).finally(async () => {clearTimeout(timer); if (foreignPaths.length) await clearForeignFrameMarks(page);});
  const fromAxe = axe.violations.flatMap(rule => rule.nodes.map(node => ({source: 'axe', rule: rule.id, impact: rule.impact,
    target: node.target.flat(Infinity).join(' >>> '), detail: (node.failureSummary ?? rule.help).replace(/\s+/g, ' ').trim().slice(0, 300)})));
  return [...fromAxe, ...await page.evaluate(layoutViolations)];
}

/**
 * Let finite animations finish, so a tooltip or message still fading in is neither photographed nor
 * measured at a contrast it never settles at. An endless animation, such as a spinner, keeps running,
 * and no wait lasts longer than 1.5 seconds. Each shadow root keeps its own animations, so every one
 * is asked, after two frames in which a just-triggered animation can start.
 */
export async function settleAnimations(page) {
  await page.evaluate(async () => {
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const roots = [];
    const walk = root => {roots.push(root); for (const node of root.querySelectorAll('*')) if (node.shadowRoot) walk(node.shadowRoot);};
    walk(document);
    const finite = roots.flatMap(root => root.getAnimations?.() ?? [])
      .filter(animation => animation.effect?.getComputedTiming().endTime !== Infinity);
    if (!finite.length) return;
    await Promise.race([Promise.all(finite.map(animation => animation.finished.catch(() => {}))),
      new Promise(resolve => setTimeout(resolve, 1500))]);
  });
}

/**
 * Runs in the page. Reports layout a person would see as broken and axe does not test: a page that
 * scrolls sideways, text its own box cuts off without an ellipsis, a control the viewport cuts off,
 * and text drawn over other text.
 */
export function layoutViolations() {
  const found = [], roots = [];
  const walk = root => {roots.push(root); for (const node of root.querySelectorAll('*')) if (node.shadowRoot) walk(node.shadowRoot);};
  walk(document);
  const parentOf = node => node.parentElement ?? node.getRootNode()?.host ?? null;
  const contains = (outer, inner) => {for (let node = inner; node; node = parentOf(node)) if (node === outer) return true; return false;};
  const receiverAt = (x, y) => {
    let node = document.elementFromPoint(x, y);
    while (node?.shadowRoot) {const inner = node.shadowRoot.elementFromPoint(x, y); if (!inner || inner === node) break; node = inner;}
    return node;
  };
  const styleCache = new Map();
  const cssOf = el => {let s = styleCache.get(el); if (!s) {s = getComputedStyle(el); styleCache.set(el, s);} return s;};
  const rectCache = new Map();
  const rectOf = el => {let r = rectCache.get(el); if (!r) {r = el.getBoundingClientRect(); rectCache.set(el, r);} return r;};
  const shownCache = new Map();
  const shown = el => {
    let v = shownCache.get(el);
    if (v === undefined) {
      const box = rectOf(el);
      v = box.width > 0 && box.height > 0 && (el.checkVisibility?.({opacityProperty: true, visibilityProperty: true}) ?? true);
      shownCache.set(el, v);
    }
    return v;
  };
  const TRANSIENT = /^(ng-|cdk-(focused|mouse-focused|keyboard-focused|program-focused|touch-focused)$|mat-focused$|mdc-ripple)/;
  const selector = el => {
    const parts = [];
    for (let node = el; node?.nodeType === 1 && node !== document.body && node !== document.documentElement && parts.length < 4; node = parentOf(node)) {
      let part = node.tagName.toLowerCase();
      if (node.id) {parts.unshift(part + '#' + node.id); break;}
      const classes = [...node.classList].filter(name => !TRANSIENT.test(name)).slice(0, 2);
      if (classes.length) part += '.' + classes.join('.');
      parts.unshift(part);
    }
    return parts.join(' > ');
  };
  const add = (rule, target, detail) => found.push({source: 'layout', rule, target, detail});
  const width = document.documentElement.clientWidth;
  const FORM = /^(INPUT|TEXTAREA|SELECT|OPTION)$/;
  const elements = roots.flatMap(root => [...root.querySelectorAll('*')]);
  const page = document.scrollingElement ?? document.documentElement;
  if (page.scrollWidth > page.clientWidth + 1)
    add('horizontal-page-overflow', 'document', `The page is ${page.scrollWidth}px wide in a ${page.clientWidth}px viewport.`);
  // Visually hidden text keeps a one-pixel box or a clip, and a form control scrolls its own value.
  const hiddenText = (el, css, box) => box.width <= 2 || box.height <= 2 || css.clip !== 'auto' || css.clipPath !== 'none';
  for (const el of elements) {
    if (FORM.test(el.tagName) || !shown(el) || ![...el.childNodes].some(node => node.nodeType === 3 && node.textContent.trim())) continue;
    const css = cssOf(el), box = rectOf(el);
    if (hiddenText(el, css, box) || [...el.children].some(child => !/^inline/.test(cssOf(child).display))) continue;
    // An ellipsis or a line clamp says the text continues; a hard cut does not.
    const across = /hidden|clip/.test(css.overflowX) && css.textOverflow !== 'ellipsis' && el.scrollWidth > el.clientWidth + 1;
    const down = /hidden|clip/.test(css.overflowY) && (css.webkitLineClamp ?? 'none') === 'none' && el.scrollHeight > el.clientHeight + 2;
    if (across || down) add('clipped-text', selector(el), `"${el.textContent.trim().slice(0, 60)}" needs ${el.scrollWidth}×${el.scrollHeight}px and shows ${el.clientWidth}×${el.clientHeight}px.`);
  }
  // A control in a region that scrolls sideways can be scrolled into view; a control cut off entirely
  // is usually a skip link or an off-canvas panel waiting to slide in.
  const scrollsAcross = el => {for (let node = parentOf(el); node && node !== document.body && node !== document.documentElement; node = parentOf(node)) if (/auto|scroll/.test(cssOf(node).overflowX)) return true; return false;};
  const CONTROL = 'button,a[href],input:not([type=hidden]),select,textarea,[role=button],[role=tab],[role=checkbox],[role=radio],[role=switch],[role=menuitem],[role=link],[role=combobox],[role=option]';
  for (const el of roots.flatMap(root => [...root.querySelectorAll(CONTROL)])) {
    if (!shown(el)) continue;
    const box = rectOf(el);
    if (((box.left < -1 && box.right > 0) || (box.right > width + 1 && box.left < width)) && !scrollsAcross(el))
      add('control-outside-viewport', selector(el), `Spans ${Math.round(box.left)} to ${Math.round(box.right)}px of a ${width}px viewport.`);
  }
  // While a dialog, menu or other overlay is open, only its own text is compared: the page behind it
  // is covered on purpose.
  const layers = roots.flatMap(root => [...root.querySelectorAll('[aria-modal="true"],dialog[open],.cdk-overlay-pane')]).filter(shown);
  // A text range reports the whole run, including what an ellipsis or an overflowing ancestor hides,
  // so each line is first cut to the boxes that clip it.
  const clips = new Map();
  const clipFor = el => {
    if (clips.has(el)) return clips.get(el);
    const clip = {left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity};
    for (let node = el; node?.nodeType === 1; node = parentOf(node)) {
      const css = cssOf(node);
      if (css.overflowX === 'visible' && css.overflowY === 'visible') continue;
      const box = rectOf(node);
      if (css.overflowX !== 'visible') {clip.left = Math.max(clip.left, box.left); clip.right = Math.min(clip.right, box.right);}
      if (css.overflowY !== 'visible') {clip.top = Math.max(clip.top, box.top); clip.bottom = Math.min(clip.bottom, box.bottom);}
    }
    clips.set(el, clip);
    return clip;
  };
  const lines = [];
  for (const root of roots) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const el = node.parentElement;
      if (!el || !node.textContent.trim() || FORM.test(el.tagName) || !shown(el)) continue;
      const css = cssOf(el);
      if (hiddenText(el, css, rectOf(el)) || (layers.length && !layers.some(layer => contains(layer, el)))) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      const clip = clipFor(el);
      for (const whole of range.getClientRects()) {
        const left = Math.max(whole.left, clip.left), right = Math.min(whole.right, clip.right);
        const top = Math.max(whole.top, clip.top), bottom = Math.min(whole.bottom, clip.bottom);
        if (right - left > 1 && bottom - top > 1) lines.push({node, el, rect: {left, right, top, bottom, height: bottom - top}});
      }
    }
  }
  // Text boxes follow the font's ascent and descent, so lines set tighter than that touch without their
  // glyphs meeting. Only a substantial overlap that nothing opaque hides counts.
  const opaque = el => {const css = cssOf(el); return css.backgroundImage !== 'none' || Number((css.backgroundColor.match(/[\d.]+/g) ?? [0, 0, 0, 0])[3] ?? 1) > 0.5;};
  const reported = new Set();
  for (let i = 0; i < lines.length; i++) for (let j = i + 1; j < lines.length; j++) {
    const a = lines[i], b = lines[j];
    if (a.node === b.node) continue;
    const left = Math.max(a.rect.left, b.rect.left), right = Math.min(a.rect.right, b.rect.right);
    const top = Math.max(a.rect.top, b.rect.top), bottom = Math.min(a.rect.bottom, b.rect.bottom);
    if (right - left < 3 || bottom - top < 0.5 * Math.min(a.rect.height, b.rect.height)) continue;
    const hit = receiverAt((left + right) / 2, (top + bottom) / 2);
    const upper = hit && contains(a.el, hit) ? a : hit && contains(b.el, hit) ? b : null;
    if (!upper) continue;
    const lower = upper === a ? b : a;
    let hidden = false;
    for (let node = hit; node && !contains(node, lower.el); node = parentOf(node)) if (opaque(node)) {hidden = true; break;}
    const target = `${selector(lower.el)} under ${selector(upper.el)}`;
    if (hidden || reported.has(target)) continue;
    reported.add(target);
    add('overlapping-text', target, `"${lower.node.textContent.trim().slice(0, 40)}" lies under "${upper.node.textContent.trim().slice(0, 40)}".`);
  }
  // The Designer's own boxes and header lines, which a model reading a reduced screenshot misses by a
  // few pixels. Each Designer root is measured; other applications keep their own layouts.
  const designerRoots = roots.filter(root => root instanceof ShadowRoot && /^cedar-embeddable-(field-)?designer$/i.test(root.host.localName));
  const BOX = 'input:not([type=checkbox]):not([type=radio]):not([type=hidden]),select:not([multiple]):not([size]),textarea';
  // A drawn box holding one line. A one-row text area holds one while it has not grown past its
  // minimum height and its text does not overflow it.
  const oneLineBox = box => {
    const css = getComputedStyle(box), height = box.getBoundingClientRect().height;
    if (!(parseFloat(css.borderTopWidth) > 0)) return null;
    if (box.localName === 'textarea' && (box.rows !== 1 || height > (parseFloat(css.minHeight) || 0) + 1 || box.scrollHeight > box.clientHeight + 1)) return null;
    return {css, line: parseFloat(css.lineHeight), height};
  };
  const textCentre = el => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const box = range.getClientRects()[0];
    return box ? (box.top + box.bottom) / 2 : null;
  };
  for (const root of designerRoots) {
    // An input or a select centres its one line; a text area sets its line at its top unless its padding centres it.
    for (const box of root.querySelectorAll('textarea')) {
      const measured = shown(box) && oneLineBox(box);
      if (!measured) continue;
      const offset = parseFloat(measured.css.borderTopWidth) + parseFloat(measured.css.paddingTop) + measured.line / 2 - measured.height / 2;
      if (Math.abs(offset) > 1) add('text-area-line-off-centre', selector(box), `Its one line sits ${offset.toFixed(1)}px from the centre of its ${Math.round(measured.height)}px box.`);
    }
    // The boxes of one settings tab take one height.
    for (const panel of root.querySelectorAll('[role=tabpanel]')) {
      if (!shown(panel)) continue;
      const heights = new Set();
      for (const box of panel.querySelectorAll(BOX)) {
        const measured = shown(box) && oneLineBox(box);
        if (measured) heights.add(Math.round(measured.height));
      }
      if (heights.size > 1) add('unequal-box-heights', selector(panel), `Its one-line boxes are ${[...heights].sort((a, b) => a - b).join(', ')}px tall.`);
    }
    // A header's type stands on the line of the labels or the name beside it.
    for (const header of root.querySelectorAll('.template-header-card')) {
      const type = header.querySelector('.container-type-label');
      if (!type || !shown(type) || getComputedStyle(type).position !== 'absolute') continue;
      const lines = [type, header.querySelector('.template-field-label'), header.querySelector('.version-group .template-field-label')]
        .filter(el => el && shown(el)).map(textCentre).filter(centre => centre !== null);
      if (lines.length > 1 && Math.max(...lines) - Math.min(...lines) > 1)
        add('header-line-misaligned', selector(type), `The type and the labels beside it lie ${(Math.max(...lines) - Math.min(...lines)).toFixed(1)}px apart.`);
    }
    for (const header of root.querySelectorAll('.field-header')) {
      const type = header.querySelector(':scope > .field-type-label'), name = header.querySelector('.field-name');
      if (!type || !name || !shown(type) || getComputedStyle(header).gridTemplateAreas.includes('type type')) continue;
      const css = getComputedStyle(name), typeLine = textCentre(type);
      const nameLine = name.getBoundingClientRect().top + parseFloat(css.borderTopWidth) + parseFloat(css.paddingTop) + parseFloat(css.lineHeight) / 2;
      if (typeLine !== null && Math.abs(typeLine - nameLine) > 1)
        add('header-line-misaligned', selector(type), `The type lies ${(typeLine - nameLine).toFixed(1)}px from the name's first line.`);
    }
  }
  return found;
}

/** The exception that accepts a violation, if any, and why. */
export function exceptionFor(app, violation, exceptions = CHECK_EXCEPTIONS) {
  return exceptions.find(entry => entry.app === app && entry.rule === violation.rule &&
    (entry.target instanceof RegExp ? entry.target.test(violation.target) : entry.target === violation.target)) ?? null;
}

/**
 * The capture's violations, grouped by rule and element across states: the same defect seen at three
 * widths is one problem to fix, not three.
 */
export async function summarizeChecks(directory, app, states, exceptions = CHECK_EXCEPTIONS) {
  const groups = new Map();
  let violations = 0;
  for (const state of states) {
    if (!state.checks) continue;
    for (const violation of JSON.parse(await readFile(join(directory, state.checks), 'utf8'))) {
      violations++;
      const key = `${violation.source}|${violation.rule}|${violation.target}`;
      if (!groups.has(key)) {
        const exception = exceptionFor(app, violation, exceptions);
        groups.set(key, {source: violation.source, rule: violation.rule, target: violation.target, impact: violation.impact ?? null,
          detail: violation.detail, states: [], exception: exception?.reason ?? null});
      }
      groups.get(key).states.push(state.id);
    }
  }
  return {violations, groups: [...groups.values()]};
}
