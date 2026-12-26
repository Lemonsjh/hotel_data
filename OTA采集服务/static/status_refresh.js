(() => {
  const root = document.getElementById('collection-status');
  if (!root) return;
  let timer, active;

  // 只修改有变化的节点；不重建整页，也不覆盖用户展开的子采集详情。
  function sync(current, fresh) {
    if (current.nodeType !== fresh.nodeType || current.nodeName !== fresh.nodeName) {
      current.replaceWith(fresh.cloneNode(true));
      return;
    }
    if (current.nodeType === Node.TEXT_NODE) {
      if (current.data !== fresh.data) current.data = fresh.data;
      return;
    }
    if (current.nodeType !== Node.ELEMENT_NODE) return;
    // 筛选工具栏只属于当前浏览器，不使用服务端初始值覆盖。
    if (current.hasAttribute('data-local') && fresh.hasAttribute('data-local')) return;
    const keepOpen = current.tagName === 'DETAILS';
    for (const attribute of [...current.attributes]) {
      if (keepOpen && attribute.name === 'open') continue;
      if (attribute.name === 'hidden' && current.hasAttribute('data-row')) continue;
      if (!fresh.hasAttribute(attribute.name)) current.removeAttribute(attribute.name);
    }
    for (const attribute of fresh.attributes) {
      if (keepOpen && attribute.name === 'open') continue;
      if (current.getAttribute(attribute.name) !== attribute.value) current.setAttribute(attribute.name, attribute.value);
    }
    for (let i = 0; i < fresh.childNodes.length; i++) {
      if (current.childNodes[i]) sync(current.childNodes[i], fresh.childNodes[i]);
      else current.appendChild(fresh.childNodes[i].cloneNode(true));
    }
    while (current.childNodes.length > fresh.childNodes.length) current.lastChild.remove();
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (delay > 0) timer = setTimeout(poll, delay);
  }

  async function poll(form) {
    if (!form && active) return;
    if (!form && document.hidden) { schedule(15000); return; }
    // 开关提交时丢弃在途的旧快照，避免上次轮询把开关拨回去。
    active?.abort();
    let delay = 5000;
    const controller = new AbortController();
    active = controller;
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(form ? form.action : '/?partial=1', {
        method: form ? 'POST' : 'GET', cache: 'no-store', signal: controller.signal
      });
      if (!response.ok) throw new Error('status unavailable');
      const documentCopy = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (active !== controller) return;
      const fresh = documentCopy.getElementById('collection-status');
      if (!fresh) throw new Error('status missing');
      const x = window.scrollX, y = window.scrollY;
      sync(root, fresh);
      document.dispatchEvent(new Event('status-refreshed'));
      if (window.scrollX !== x || window.scrollY !== y) window.scrollTo(x, y);
      delay = Number(root.dataset.refreshMs) || 0;
    } catch (_) {
      // 只重查状态，不重复提交开启或暂停。
      if (form) {
        const label = form.closest('.schedule').querySelector('[role="status"]');
        label.textContent = '操作未确认，正在核对';
        label.className = 'pill danger';
      }
    } finally {
      clearTimeout(timeout);
      if (active === controller) {
        active = null;
        schedule(delay);
      }
    }
  }

  root.addEventListener('submit', event => {
    const form = event.target;
    if (!form.matches('.schedule form')) return;
    event.preventDefault();
    const button = form.querySelector('.switch');
    if (button.disabled) return;
    const starting = form.action.endsWith('/start');
    const label = form.closest('.schedule').querySelector('[role="status"]');
    label.textContent = starting ? '正在启动' : '正在暂停';
    label.className = 'pill warn';
    button.setAttribute('aria-checked', String(starting));
    button.setAttribute('aria-busy', 'true');
    // 仅在提交配置期间串行操作，返回后由各调度器独立确认状态。
    for (const item of root.querySelectorAll('.schedule .switch')) item.disabled = true;
    poll(form);
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { clearTimeout(timer); poll(); }
  });
  schedule(Number(root.dataset.refreshMs) || 0);
})();
