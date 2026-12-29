import {writeFile, rename} from 'node:fs/promises';
import {join} from 'node:path';
import {inflateSync, deflateSync} from 'node:zlib';
import {automaticChecks, settleAnimations} from './automatic-checks.mjs';
import {measureSubjects} from './subject-visibility.mjs';

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buffers) {
  let c = 0xffffffff;
  for (const buf of buffers) {
    for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const len = Buffer.allocUnsafe(4);
  len.writeUInt32BE(data.length, 0);
  const typeBuf = Buffer.from(type, 'ascii');
  const crc = Buffer.allocUnsafe(4);
  crc.writeUInt32BE(crc32([typeBuf, data]), 0);
  return Buffer.concat([len, typeBuf, data, crc]);
}

function decodePng(buf) {
  if (!buf || buf.length < 33 || buf.readUInt32BE(0) !== 0x89504e47 || buf.readUInt32BE(4) !== 0x0d0a1a0a) return null;
  let width = 0, height = 0, bitDepth = 0, colorType = 0, interlace = 0;
  const idat = [];
  for (let offset = 8; offset + 8 <= buf.length;) {
    const length = buf.readUInt32BE(offset);
    const type = buf.toString('ascii', offset + 4, offset + 8);
    const start = offset + 8, end = start + length;
    if (end + 4 > buf.length) return null;
    if (type === 'IHDR') {
      width = buf.readUInt32BE(start);
      height = buf.readUInt32BE(start + 4);
      bitDepth = buf[start + 8];
      colorType = buf[start + 9];
      interlace = buf[start + 12];
    } else if (type === 'IDAT') idat.push(buf.subarray(start, end));
    else if (type === 'IEND') break;
    offset = end + 4;
  }
  if (bitDepth !== 8 || interlace !== 0 || (colorType !== 2 && colorType !== 6) || !width || !height) return null;
  const bpp = colorType === 6 ? 4 : 3;
  const stride = width * bpp;
  const raw = inflateSync(Buffer.concat(idat));
  if (raw.length < height * (stride + 1)) return null;
  const data = Buffer.allocUnsafe(height * stride);
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)];
    const src = y * (stride + 1) + 1;
    const dst = y * stride;
    const prev = (y - 1) * stride;
    if (filter === 0) raw.copy(data, dst, src, src + stride);
    else if (filter === 1) {
      for (let i = 0; i < stride; i++) data[dst + i] = (raw[src + i] + (i >= bpp ? data[dst + i - bpp] : 0)) & 255;
    } else if (filter === 2) {
      for (let i = 0; i < stride; i++) data[dst + i] = (raw[src + i] + (y > 0 ? data[prev + i] : 0)) & 255;
    } else if (filter === 3) {
      for (let i = 0; i < stride; i++) {
        const a = i >= bpp ? data[dst + i - bpp] : 0;
        const b = y > 0 ? data[prev + i] : 0;
        data[dst + i] = (raw[src + i] + ((a + b) >> 1)) & 255;
      }
    } else if (filter === 4) {
      for (let i = 0; i < stride; i++) {
        const a = i >= bpp ? data[dst + i - bpp] : 0;
        const b = y > 0 ? data[prev + i] : 0;
        const c = y > 0 && i >= bpp ? data[prev + i - bpp] : 0;
        const p = a + b - c;
        const pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
        const pr = pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
        data[dst + i] = (raw[src + i] + pr) & 255;
      }
    } else return null;
  }
  return {width, height, colorType, bpp, data};
}

function cropDecodedPng(decoded, x, y, w, h) {
  const x0 = Math.round(x), y0 = Math.round(y), cw = Math.round(w), ch = Math.round(h);
  if (cw <= 0 || ch <= 0 || x0 < 0 || y0 < 0 || x0 + cw > decoded.width || y0 + ch > decoded.height) return null;
  const {bpp, width, colorType, data} = decoded;
  const srcStride = width * bpp, dstStride = cw * bpp;
  const out = Buffer.allocUnsafe(ch * (dstStride + 1));
  for (let row = 0; row < ch; row++) {
    const outOff = row * (dstStride + 1);
    out[outOff] = 0; // None filter: fastest encode & exact lossless pixels
    const srcOff = ((y0 + row) * srcStride) + x0 * bpp;
    data.copy(out, outOff + 1, srcOff, srcOff + dstStride);
  }
  const ihdr = Buffer.allocUnsafe(13);
  ihdr.writeUInt32BE(cw, 0);
  ihdr.writeUInt32BE(ch, 4);
  ihdr[8] = 8; ihdr[9] = colorType; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;
  const sig = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  return Buffer.concat([sig, pngChunk('IHDR', ihdr), pngChunk('IDAT', deflateSync(out, {level: 1})), pngChunk('IEND', Buffer.alloc(0))]);
}

async function guardCredentials(page) {
  if (await page.locator('input[type="password"],input[autocomplete="current-password"],input[autocomplete="new-password"],input#password')
    .evaluateAll(inputs => inputs.some(input => input.value))) throw new Error('Refusing capture with a nonempty password control');
}

async function primaryScreenshot(page, directory, id, fullPage, subjects) {
  const screenshot = `${id}.png`, path = join(directory, screenshot);
  if (!subjects.length) return {screenshot, shotBuffer: await page.screenshot({path, fullPage})};

  const measurements = subjects.map(({label}) => ({label}));
  const verify = async phase => {
    const results = await measureSubjects(page, subjects);
    results.forEach((result, i) => {
      const entry = measurements[i];
      if (phase === 'after' && !result.reason &&
          Object.keys(result.box).some(key => Math.abs(entry.before.box[key] - result.box[key]) > 0.5))
        result.reason = 'subject moved during capture';
      entry[phase] = result;
    });
    const failed = measurements.find(entry => entry[phase].reason);
    if (!failed) return;
    const report = {id, phase, subjects: measurements};
    await writeFile(join(directory, `${id}.subjects.json`), JSON.stringify(report, null, 2));
    throw new Error(`${id} ${phase} screenshot: ${failed.label} — ${failed[phase].reason}`);
  };

  // Settlement can change the page. Keep the PNG in memory until both checks pass.
  await guardCredentials(page);
  await verify('before');
  const shotBuffer = await page.screenshot({fullPage});
  await verify('after');
  await guardCredentials(page);
  await writeFile(path, shotBuffer);
  return {screenshot, shotBuffer, measurements};
}

export async function captureState({page,directory,states,actions,flush,regions,pendingCrops=[],fullPage=true,scenario,subjects=[]}, id, note = '') {
    if (!/^[a-z0-9-]+$/.test(id) || states.some(s => s.id === id)) throw new Error('Invalid or duplicate state ID');
    // Check before any file write, including a failed checkpoint's diagnostic capture.
    await guardCredentials(page);
    // Preserve hover/focus: moving the pointer for a screenshot can hide the very action
    // under review and make a subsequent click appear broken.
    await settleAnimations(page);
    const aria = `${id}.aria.yml`, metrics = `${id}.json`;
    const {screenshot, shotBuffer, measurements} = await primaryScreenshot(page, directory, id, fullPage, subjects);
    const ariaText = await page.locator('body').ariaSnapshot();
    const {geometry, cardClips, scrollOffset} = await page.evaluate(regionSelectors => {
      const roots = [], walk = root => {roots.push(root); for (const node of root.querySelectorAll('*')) if (node.shadowRoot) walk(node.shadowRoot);};
      walk(document);
      const receiverAt = (x,y) => {let node=document.elementFromPoint(x,y);const seen=new Set();while(node?.shadowRoot&&!seen.has(node)){seen.add(node);const inner=node.shadowRoot.elementFromPoint(x,y);if(!inner||inner===node)break;node=inner;}return node;};
      const contains = (parent,child) => {for(let node=child;node;node=node.parentNode||node.getRootNode()?.host)if(node===parent)return true;return false;};
      // Reuse one canvas across all elements in this capture pass.
      const canvas = document.createElement('canvas'), context = canvas.getContext('2d');
      const describe = el => {
        const box = el.getBoundingClientRect(), css = getComputedStyle(el);
        const text = 'value' in el ? String(el.value) : el.textContent?.trim() || '';
        context.font = css.font;
        const intrinsicTextWidth = context.measureText(text).width +
          Math.max(0, text.length - 1) * (parseFloat(css.letterSpacing) || 0);
        const x=box.x+box.width/2,y=box.y+box.height/2;
        const hit=x>=0&&y>=0&&x<innerWidth&&y<innerHeight?receiverAt(x,y):null;
        return {pointerTarget:hit?{x,y,belongsToControl:contains(el,hit),tag:hit.tagName,label:hit.getAttribute('aria-label')||hit.textContent?.trim().slice(0,100)}:null,tag: el.tagName.toLowerCase(), className: el.getAttribute('class'), role: el.getAttribute('role'), id: el.id,
          label: el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent?.trim().slice(0, 120),
          expanded: el.getAttribute('aria-expanded'), controls: el.getAttribute('aria-controls'),
          disabled: Boolean(el.disabled), value: 'value' in el ? el.value : undefined,
          visible: box.width > 0 && box.height > 0 && css.visibility !== 'hidden' && css.display !== 'none',
          x: box.x, y: box.y, width: box.width, height: box.height,
          intrinsicTextWidth, paddingInline: [css.paddingLeft, css.paddingRight], gap: css.gap};
      };
      // Compute up to 3 visible app-field-card clips in this same pass without scrolling any ancestor.
      const parentOf = node => node.parentElement || node.getRootNode().host;
      const cards = roots.flatMap(root => [...root.querySelectorAll('app-field-card')]);
      const cardClips = [];
      for (let i = 0; i < cards.length && cardClips.length < 3; i++) {
        const card = cards[i];
        const css = getComputedStyle(card), box = card.getBoundingClientRect();
        if (!(box.width > 0 && box.height > 0 && css.visibility !== 'hidden' && css.display !== 'none')) continue;
        let left = Math.max(0, box.left), top = Math.max(0, box.top);
        let right = Math.min(innerWidth, box.right), bottom = Math.min(innerHeight, box.bottom);
        for (let node = parentOf(card); node; node = parentOf(node)) {
          const style = getComputedStyle(node), bounds = node.getBoundingClientRect();
          if (/(auto|scroll|hidden|clip)/.test(style.overflowX)) {
            left = Math.max(left, bounds.left + node.clientLeft);
            right = Math.min(right, bounds.left + node.clientLeft + node.clientWidth);
          }
          if (/(auto|scroll|hidden|clip)/.test(style.overflowY)) {
            top = Math.max(top, bounds.top + node.clientTop);
            bottom = Math.min(bottom, bounds.top + node.clientTop + node.clientHeight);
          }
        }
        if (right > left && bottom > top) {
          cardClips.push({cardIndex: i, clip: {x: left, y: top, width: right - left, height: bottom - top}});
        }
      }
      return {
        geometry: {
          viewport: {width: innerWidth, height: innerHeight, devicePixelRatio},
          controls: roots.flatMap(root => [...root.querySelectorAll('button,input,textarea,select,a[href],label,[role="tab"],[role="separator"]')].map(describe)),
          regions: regionSelectors.flatMap(selector => roots.flatMap(root =>
            [...root.querySelectorAll(selector)].map(el => ({selector, ...describe(el)})))),
        },
        cardClips,
        scrollOffset: {x: window.scrollX, y: window.scrollY, dpr: window.devicePixelRatio || 1},
      };
    }, regions);
    if (measurements) geometry.subjects = measurements;
    const writes = [
      writeFile(join(directory, aria), ariaText),
      writeFile(join(directory, metrics), JSON.stringify(geometry, null, 2)),
    ];
    const crops = [], cropBounds = [];
    const decoded = cardClips.length ? decodePng(shotBuffer) : null;
    for (const {cardIndex: i, clip} of cardClips) {
      const file = `${id}-card-${i + 1}.png`;
      const dpr = scrollOffset.dpr;
      const ox = fullPage ? scrollOffset.x : 0;
      const oy = fullPage ? scrollOffset.y : 0;
      const cropped = decoded
        ? cropDecodedPng(decoded, (clip.x + ox) * dpr, (clip.y + oy) * dpr, clip.width * dpr, clip.height * dpr)
        : null;
      if (cropped) writes.push(writeFile(join(directory, file), cropped));
      else await page.screenshot({path: join(directory, file), clip});
      crops.push(file);
      cropBounds.push({file, cardIndex: i, clip, scope: 'Only the card portion visible inside its scrolling ancestors; not a full-card screenshot.'});
    }
    // Focus crops taken while reaching this state are named after it, in traversal order.
    for (const [index, file] of pendingCrops.entries()) {
      const name = `${id}-focus-${index + 1}.png`;
      writes.push(rename(join(directory, file), join(directory, name)));
      crops.push(name);
    }
    pendingCrops.length = 0;
    // Checked last, once the state is already settled above; the checks move neither pointer nor focus.
    const checks = `${id}.checks.json`, violations = await automaticChecks(page, {settled: true});
    writes.push(writeFile(join(directory, checks), JSON.stringify(violations, null, 2)));
    await Promise.all(writes);
    const regionsMatched = [...new Set(geometry.regions.map(region => region.selector))];
    states.push({id, ...(scenario ? {title:scenario.title,description:scenario.description,category:scenario.category} : {}), note, screenshot, aria, metrics, checks, checkViolations: violations.length, crops, cropBounds, regionsMatched, cropCoverage: 'Visible viewport only; scroll explicitly to inspect below-fold content.', viewport: page.viewportSize(), actionCount: actions.length});
    await flush(false);
  }
