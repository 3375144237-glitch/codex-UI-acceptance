// Read rendered fonts from the existing tab. Never modify the document.
export function textInventory({ component, deadline }) {
  const root = component ? document.querySelector(component) : document.body;
  if (!root?.isConnected || (component && document.querySelectorAll(component).length !== 1)) return null;
  const rows = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
  for (let element = root; element; element = walker.nextNode()) {
    if (Date.now() >= deadline) return null;
    if (element.matches('script, style, template, noscript')) continue;
    const textNodes = [...element.childNodes].filter(node => node.nodeType === Node.TEXT_NODE && node.data.trim());
    if (!textNodes.length) continue;
    if (typeof element.checkVisibility === 'function' &&
        !element.checkVisibility({ opacityProperty: true, visibilityProperty: true, checkOpacity: true, checkVisibilityCSS: true })) {
      continue;
    }
    const style = getComputedStyle(element);
    if (style.visibility !== 'visible' || Number(style.opacity) === 0) continue;
    const bounds = [];
    for (const node of textNodes) {
      const range = new Range();
      range.selectNodeContents(node);
      for (const rect of range.getClientRects()) {
        if (rect.width > 0 && rect.height > 0) bounds.push(rect);
      }
    }
    if (!bounds.length) continue;
    const x = Math.min(...bounds.map(rect => rect.left)), y = Math.min(...bounds.map(rect => rect.top));
    const right = Math.max(...bounds.map(rect => rect.right)), bottom = Math.max(...bounds.map(rect => rect.bottom));
    const path = [];
    for (let current = element; current; current = current.parentElement) {
      let position = 1;
      for (let sibling = current.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
        if (sibling.localName === current.localName) position++;
      }
      path.unshift(`${CSS.escape(current.localName)}:nth-of-type(${position})`);
    }
    rows.push({
      selector: path.join(' > '),
      node_id: element.getAttribute('data-node-id')?.trim() || null,
      box: [x + scrollX, y + scrollY, right - x, bottom - y],
      text: textNodes.map(node => node.data).join('').trim(),
      computed: Object.fromEntries(['fontFamily', 'fontWeight', 'fontStyle', 'fontSize', 'lineHeight', 'letterSpacing']
        .map(key => [key, style[key]])),
      // CDP reports glyph use per queried node, which can aggregate descendants or generated text.
      direct_text_only: !element.children.length &&
        ['::before', '::after'].every(part => ['none', 'normal'].includes(getComputedStyle(element, part).content)),
    });
  }
  return rows;
}

export async function collectRenderedFonts(page, before, component, url, budgetMs = 4000) {
  const deadline = Date.now() + budgetMs;
  const unavailable = reason => ({ status: 'unavailable', reason, rows: [] });
  let session;
  let timer;
  let expired = false;
  const query = async () => {
    if (before == null) return unavailable('截图前未取得可用的文字清单。');
    const current = await page.evaluate(textInventory, { component, deadline });
    if (JSON.stringify(current) !== JSON.stringify(before) || page.url() !== url) {
      return unavailable('截图前后文字或布局有变化，字体取证留待核对。');
    }
    if (!current.length) return { status: 'no_text', reason: '当前范围未定位到可采集的 DOM 文字。', rows: [] };
    session = await page.context().newCDPSession(page);
    if (expired) {
      void session.detach().catch(() => {});
      return unavailable('浏览器字体取证超时。');
    }
    try {
      await session.send('DOM.enable');
      await session.send('CSS.enable');
      const { root } = await session.send('DOM.getDocument', { depth: 0 });
      const rows = [];
      for (let index = 0; index < current.length; index += 12) {
        if (expired) return unavailable('浏览器字体取证超时。');
        const batch = await Promise.all(current.slice(index, index + 12).map(async row => {
          let fonts = [];
          try {
            const { nodeId } = await session.send('DOM.querySelector', { nodeId: root.nodeId, selector: row.selector });
            if (nodeId) ({ fonts } = await session.send('CSS.getPlatformFontsForNode', { nodeId }));
          } catch {
            // A missing or replaced node does not invalidate the screenshot.
          }
          fonts = fonts.filter(font => font.glyphCount > 0);
          return { ...row, fonts, status: fonts.length ? 'available' : 'unavailable' };
        }));
        rows.push(...batch);
      }
      const final = await page.evaluate(textInventory, { component, deadline });
      if (JSON.stringify(final) !== JSON.stringify(current) || page.url() !== url) {
        return unavailable('字体取证期间文字或布局有变化，保留原截图进行视觉核对。');
      }
      return { status: rows.every(row => row.status === 'available') ? 'available' : 'partial', rows };
    } catch {
      return { status: 'unavailable', reason: '浏览器未提供实际字形所用字体。', rows: current };
    }
  };
  try {
    return await Promise.race([
      query(),
      new Promise(resolve => {
        timer = setTimeout(() => {
          expired = true;
          resolve(unavailable('浏览器字体取证超时。'));
        }, budgetMs);
      }),
    ]);
  } catch {
    return unavailable('浏览器未提供实际字形所用字体。');
  } finally {
    clearTimeout(timer);
    if (session) void session.detach().catch(() => {});
  }
}
