import { createRequire } from 'node:module';
import { readFile } from 'node:fs/promises';
import { stdin } from 'node:process';
import { text } from 'node:stream/consumers';
import { collectRenderedFonts, textInventory } from './review_fonts.mjs';

function readPage({ selectors, inventory }) {
  const images = [...document.images];
  const imageIndices = new Map(images.map((image, index) => [image, index + 1]));

  function resolve(selector) {
    let matches;
    try {
      matches = document.querySelectorAll(selector);
    } catch {
      return { reason: '无效的 CSS 选择器。' };
    }
    if (matches.length !== 1) return { reason: `选择器匹配 ${matches.length} 个元素，须唯一。` };
    const element = matches[0];
    return { element_key: elementPath(element), ...measure(element) };
  }

  function measure(element) {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    if (!rect.width || !rect.height || style.visibility !== 'visible') {
      return { reason: '元素不可见或没有布局框。' };
    }
    for (let ancestor = element; ancestor; ancestor = ancestor.parentElement) {
      const current = getComputedStyle(ancestor);
      if (Number(current.opacity) === 0 || current.contentVisibility === 'hidden') {
        return { reason: '元素或祖先未显示。' };
      }
      const matrix = current.transform === 'none' ? null : new DOMMatrixReadOnly(current.transform);
      const translated = !matrix || (matrix.is2D && matrix.a === 1 && matrix.d === 1 && matrix.b === 0 && matrix.c === 0);
      if (!translated || current.scale !== 'none' || current.rotate !== 'none' ||
          current.perspective !== 'none' || !['normal', '1'].includes(current.zoom)) {
        return { reason: '元素或祖先存在缩放、旋转、透视或 CSS zoom，无法直接核对布局框。' };
      }
    }
    if (element.getClientRects().length !== 1) return { reason: '元素有多个布局片段。' };
    const result = { box: [rect.x + scrollX, rect.y + scrollY, rect.width, rect.height] };
    if (imageIndices.has(element)) result.image_index = imageIndices.get(element);
    if (element instanceof HTMLImageElement && element.currentSrc && element.complete && element.naturalWidth && element.naturalHeight) {
      const inset = (...sides) => sides.reduce((sum, side) =>
        sum + parseFloat(style[`padding${side}`]) + parseFloat(style[`border${side}Width`]), 0);
      result.image = {
        intrinsic: [element.naturalWidth, element.naturalHeight],
        content: [rect.width - inset('Left', 'Right'), rect.height - inset('Top', 'Bottom')],
        object_fit: style.objectFit,
        source: element.currentSrc,
      };
    }
    return result;
  }

  function elementPath(element) {
    const tags = [];
    for (let current = element; current; current = current.parentElement) {
      let n = 1;
      for (let sibling = current.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
        if (sibling.localName === current.localName) n++;
      }
      tags.unshift(`${CSS.escape(current.localName)}:nth-of-type(${n})`);
    }
    return tags.join(' > ');
  }

  const root = document.documentElement;
  const body = document.body;
  const tagged = inventory ? Array.from(document.querySelectorAll('[data-node-id]'), element => ({
    node_id: element.getAttribute('data-node-id').trim(),
    selector: elementPath(element),
    ...measure(element),
  })) : null;
  return {
    css_size: [
      Math.max(body.scrollWidth, root.scrollWidth, body.offsetWidth, root.offsetWidth, body.clientWidth, root.clientWidth),
      Math.max(body.scrollHeight, root.scrollHeight, body.offsetHeight, root.offsetHeight, body.clientHeight, root.clientHeight),
    ],
    viewport: [innerWidth, innerHeight],
    scroll: [scrollX, scrollY],
    visual_viewport_scale: visualViewport?.scale,
    device_pixel_ratio: devicePixelRatio,
    nodes: Object.fromEntries(selectors.map(selector => [selector, resolve(selector)])),
    images: images.map(image => ({ selector: elementPath(image), ...measure(image) })),
    ...(inventory ? { tagged } : {}),
  };
}

async function run() {
  const config = JSON.parse(await text(stdin));
  const require = createRequire(import.meta.url);
  let playwright;
  try {
    playwright = require(process.env.UI_REVIEW_PLAYWRIGHT || 'playwright');
  } catch {
    throw new Error('缺少 Playwright。请在项目内安装 playwright，或设置 UI_REVIEW_PLAYWRIGHT 为模块绝对路径。');
  }
  const browser = await playwright.chromium.launch(
    config.browser === 'chrome' ? { channel: 'chrome' } : {},
  );
  try {
    const page = await browser.newPage({ viewport: config.viewport, deviceScaleFactor: config.dpr });
    const imageTypes = new Map();
    page.on('response', response => {
      if (response.request().resourceType() === 'image' && response.ok()) {
        imageTypes.set(response.url(), response.headers()['content-type']?.split(';')[0]?.toLowerCase().trim());
      }
    });
    page.setDefaultTimeout(20000);
    const response = await page.goto(config.url, { waitUntil: 'load' });
    if (!response?.ok()) throw new Error(`网页加载失败，HTTP ${response?.status() ?? '未知'}。`);
    if (new URL(page.url()).origin !== new URL(config.url).origin) {
      throw new Error('页面跳转到其他站点，未采集，请核对链接或访问状态。');
    }
    if (config.ready) await page.locator(config.ready).waitFor({ state: 'visible' });
    await page.evaluate(async () => {
      await document.fonts.ready;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });

    const read = async () => {
      const state = await page.evaluate(readPage, { selectors: config.selectors, inventory: config.inventory });
      for (const node of state.tagged ?? []) delete node.image;
      for (const node of [...Object.values(state.nodes), ...state.images]) {
        if (!node.image) continue;
        const source = node.image.source;
        const inline = source.startsWith('data:');
        node.image.mime_type = (inline ? /^data:([^;,]+)/i.exec(source)?.[1]?.toLowerCase() : imageTypes.get(source)) ?? null;
        if (inline) node.image.source = 'inline data URL';
      }
      return state;
    };

    const url = page.url();
    if (new URL(url).origin !== new URL(config.url).origin) {
      throw new Error('页面跳转到其他站点，未采集，请核对链接或访问状态。');
    }
    const before = await read();
    if (before.scroll.some(Boolean) || before.viewport[0] !== config.viewport.width ||
        before.viewport[1] !== config.viewport.height || before.visual_viewport_scale !== 1) {
      throw new Error('页面的起始滚动位置或视口缩放不符合配置，未生成候选。');
    }
    if (before.css_size[0] !== config.viewport.width) {
      throw new Error('页面有横向溢出，无法按指定视口宽度归一。请先核对视口，并单独保留溢出证据。');
    }
    const fontInput = await page.evaluate(textInventory, {
      component: config.component, deadline: Date.now() + 750,
    }).catch(() => null);
    await page.screenshot({ path: config.png, fullPage: true, scale: 'device' });
    const after = await read();
    if (JSON.stringify(before) !== JSON.stringify(after) || page.url() !== url) {
      throw new Error('采集前后页面位置、尺寸或所测节点发生变化。请指定能代表页面就绪的 --ready 选择器后重试。');
    }
    const time = new Date().toISOString();
    const png = await readFile(config.png);
    const rendered_fonts = await collectRenderedFonts(page, fontInput, config.component, url);
    return {
      ...after,
      screenshot_size: [png.readUInt32BE(16), png.readUInt32BE(20)],
      requested_url: config.url,
      url,
      time,
      rendered_fonts,
      browser: `Chrome ${browser.version()} (${config.browser})`,
      user_agent: await page.evaluate(() => navigator.userAgent),
    };
  } finally {
    await browser.close();
  }
}

try {
  process.stdout.write(JSON.stringify(await run()));
} catch (error) {
  process.stderr.write(error.message + '\n');
  process.exitCode = 1;
}
