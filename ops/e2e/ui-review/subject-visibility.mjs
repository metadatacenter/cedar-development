// Resolve and inspect in one browser call per locator, without waiting for a match
// or asking Playwright to bring anything into view.
export function measureSubjects(page, subjects) {
  return Promise.all(subjects.map(async ({locator, expectedValue}) => {
    try {
      if (locator.page() !== page) return {reason: 'subject belongs to another page'};
      return await locator.evaluateAll(measure, expectedValue);
    } catch {
      // Playwright errors can include selectors and excerpts of the page.
      return {reason: 'could not evaluate subject locator'};
    }
  }));
}

function measure(matches, expectedValue) {
  if (matches.length !== 1) return {reason: `expected one match, found ${matches.length}`};
  if (window !== window.top) return {reason: 'cannot verify frame visibility in the page viewport'};
  const [target] = matches;
  const parent = node => node.assignedSlot || node.parentElement || node.getRootNode().host;
  const box = target.getBoundingClientRect();
  const {x, y, width, height} = box;
  const result = {box: {x, y, width, height}};
  const fail = reason => ({...result, reason});
  if (expectedValue !== undefined && target.value !== expectedValue)
    return fail('unexpected control value');
  const bounds = {left: 0, top: 0, right: innerWidth, bottom: innerHeight};
  // Client dimensions round to CSS pixels. Allow only subpixel edge differences.
  const outside = () => box.left < bounds.left - 0.5 || box.top < bounds.top - 0.5 ||
    box.right > bounds.right + 0.5 || box.bottom > bounds.bottom + 0.5;
  if (outside()) return {...fail('outside viewport'), bounds};
  // A modal or open popover is painted in the browser's top layer. Its own
  // scrollport still clips descendants, but the DOM behind it cannot clip it.
  let inTopLayer = false;
  for (let node = target; node; node = parent(node)) {
    if (inTopLayer) break;
    inTopLayer = node.matches(':modal, :popover-open');
    const css = getComputedStyle(node);
    if (css.display === 'none' || css.visibility !== 'visible' || css.contentVisibility === 'hidden')
      return fail('hidden subject or ancestor');
    if (Number(css.opacity) === 0 || /opacity\(0%?\)/.test(css.filter))
      return fail('transparent subject or ancestor');
    if (node === target || node === document.documentElement || css.display === 'contents' ||
        css.display === 'inline' || (css.overflowX === 'visible' && css.overflowY === 'visible')) continue;
    const rect = node.getBoundingClientRect();
    if (css.overflowX !== 'visible') {
      const left = rect.left + node.clientLeft;
      bounds.left = Math.max(bounds.left, left);
      bounds.right = Math.min(bounds.right, left + node.clientWidth);
    }
    if (css.overflowY !== 'visible') {
      const top = rect.top + node.clientTop;
      bounds.top = Math.max(bounds.top, top);
      bounds.bottom = Math.min(bounds.bottom, top + node.clientHeight);
    }
    if (outside()) return {...fail('clipped by ancestor overflow'), bounds};
  }
  if (!width || !height) return fail('empty subject box');

  const belongs = (x, y) => {
    let hit = document.elementFromPoint(x, y);
    const seen = new Set();
    while (hit?.shadowRoot && !seen.has(hit)) {
      seen.add(hit);
      const inner = hit.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === hit) break;
      hit = inner;
    }
    for (let node = hit; node; node = parent(node)) if (node === target) return true;
    return false;
  };

  // A wrapped inline's bounding box can include blank space between fragments.
  const hits = result.hits = {matched: 0, sampled: 0};
  const points = [0.5, 0.15, 0.85];
  for (const rect of target.getClientRects()) {
    if (!rect.width || !rect.height) continue;
    for (const u of points) for (const v of points) {
      const x = rect.left + rect.width * u, y = rect.top + rect.height * v;
      hits.sampled++;
      if (belongs(x, y)) hits.matched++;
      else hits.firstMiss ??= {x, y};
    }
  }
  if (!hits.sampled) return fail('no rendered fragments');
  return hits.firstMiss ? fail('obstructed at sampled point') : result;
}
