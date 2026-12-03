import {writeFile, rename} from 'node:fs/promises';
import {join} from 'node:path';
import {automaticChecks, settleAnimations} from './automatic-checks.mjs';
export async function captureState({page,directory,states,actions,flush,regions,pendingCrops=[],fullPage=true,scenario}, id, note = '') {
    if (!/^[a-z0-9-]+$/.test(id) || states.some(s => s.id === id)) throw new Error('Invalid or duplicate state ID');
    // Authentication checkpoints must never persist a credential in metrics or accessibility
    // evidence, including a failed checkpoint's diagnostic screenshot. Check before any file write.
    if(await page.locator('input[type="password"],input[autocomplete="current-password"],input[autocomplete="new-password"],input#password')
      .evaluateAll(inputs=>inputs.some(input=>input.value)))throw new Error('Refusing capture with a nonempty password control');
    // Preserve hover/focus: moving the pointer for a screenshot can hide the very action
    // under review and make a subsequent click appear broken.
    await settleAnimations(page);
    const screenshot = `${id}.png`, aria = `${id}.aria.yml`, metrics = `${id}.json`;
    await page.screenshot({path: join(directory, screenshot), fullPage});
    await writeFile(join(directory, aria), await page.locator('body').ariaSnapshot());
    const geometry = await page.evaluate(regionSelectors => {
      const roots = [], walk = root => {roots.push(root); for (const node of root.querySelectorAll('*')) if (node.shadowRoot) walk(node.shadowRoot);};
      walk(document);
      const receiverAt = (x,y) => {let node=document.elementFromPoint(x,y);const seen=new Set();while(node?.shadowRoot&&!seen.has(node)){seen.add(node);const inner=node.shadowRoot.elementFromPoint(x,y);if(!inner||inner===node)break;node=inner;}return node;};
      const contains = (parent,child) => {for(let node=child;node;node=node.parentNode||node.getRootNode()?.host)if(node===parent)return true;return false;};
      const describe = el => {
        const box = el.getBoundingClientRect(), css = getComputedStyle(el);
        const text = 'value' in el ? String(el.value) : el.textContent?.trim() || '';
        const canvas = document.createElement('canvas'), context = canvas.getContext('2d');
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
      return {viewport: {width: innerWidth, height: innerHeight, devicePixelRatio},
        controls: roots.flatMap(root => [...root.querySelectorAll('button,input,textarea,select,a[href],label,[role="tab"],[role="separator"]')].map(describe)),
        regions: regionSelectors.flatMap(selector => roots.flatMap(root =>
          [...root.querySelectorAll(selector)].map(el => ({selector, ...describe(el)}))))};
    }, regions);
    await writeFile(join(directory, metrics), JSON.stringify(geometry, null, 2));
    const crops = [], cropBounds = [];
    const cards = page.locator('app-field-card');
    const cardCount = await cards.count();
    for (let i = 0; i < cardCount && crops.length < 3; i++) {
      if (!await cards.nth(i).isVisible()) continue;
      // Locator screenshots scroll their target into view. Crop the current viewport instead:
      // evidence collection must not change scroll/hover preconditions for the next interaction.
      const clip = await cards.nth(i).evaluate(card => {
        const box = card.getBoundingClientRect();
        let left = Math.max(0, box.left), top = Math.max(0, box.top);
        let right = Math.min(innerWidth, box.right), bottom = Math.min(innerHeight, box.bottom);
        // A card can intersect the browser viewport while being wholly outside its
        // scrolling pane. Cross shadow hosts as well as ordinary DOM ancestors.
        const parent = node => node.parentElement || node.getRootNode().host;
        for (let node = parent(card); node; node = parent(node)) {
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
        return right > left && bottom > top ? {x: left, y: top, width: right - left, height: bottom - top} : null;
      });
      if (!clip) continue;
      const file = `${id}-card-${i + 1}.png`;
      // A viewport screenshot takes its clip in viewport coordinates, the frame boundingBox reports.
      await page.screenshot({path: join(directory, file), clip});
      crops.push(file);
      cropBounds.push({file, cardIndex: i, clip, scope: 'Only the card portion visible inside its scrolling ancestors; not a full-card screenshot.'});
    }
    // Focus crops taken while reaching this state are named after it, in traversal order.
    for (const [index, file] of pendingCrops.entries()) {
      const name = `${id}-focus-${index + 1}.png`;
      await rename(join(directory, file), join(directory, name));
      crops.push(name);
    }
    pendingCrops.length = 0;
    // Checked last, once the evidence above is on disk; the checks move neither pointer nor focus.
    const checks = `${id}.checks.json`, violations = await automaticChecks(page);
    await writeFile(join(directory, checks), JSON.stringify(violations, null, 2));
    const regionsMatched = [...new Set(geometry.regions.map(region => region.selector))];
    states.push({id, ...(scenario ? {title:scenario.title,description:scenario.description,category:scenario.category} : {}), note, screenshot, aria, metrics, checks, checkViolations: violations.length, crops, cropBounds, regionsMatched, cropCoverage: 'Visible viewport only; scroll explicitly to inspect below-fold content.', viewport: page.viewportSize(), actionCount: actions.length});
    await flush();
  }
