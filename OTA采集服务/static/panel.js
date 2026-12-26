(() => {
  const toggle = document.querySelector('.collapse-nav');
  function setNav(compact) {
    document.body.classList.toggle('compact-nav', compact);
    toggle.setAttribute('aria-expanded', String(!compact));
    toggle.title = compact ? '展开侧栏' : '收起侧栏';
    toggle.setAttribute('aria-label', toggle.title);
  }
  try { setNav(localStorage.getItem('panel.compact') === '1'); } catch {}
  toggle.addEventListener('click', () => {
    setNav(!document.body.classList.contains('compact-nav'));
    try { localStorage.setItem('panel.compact', document.body.classList.contains('compact-nav') ? '1' : '0'); } catch {}
  });

  // 窄屏按记录展示，字段名沿用表头，兼容不同平台的列数。
  for (const table of document.querySelectorAll('.table-wrap table')) {
    const headings = Array.from(table.rows[0]?.cells || [], cell => cell.textContent);
    for (const cell of table.querySelectorAll('td:not([colspan])')) {
      cell.dataset.label = headings[cell.cellIndex];
    }
    table.classList.add('responsive-table');
  }

  function syncRunMetricPressed() {
    const state = document.querySelector('[data-list="tasks"] [data-status-filter]')?.value || '';
    for (const btn of document.querySelectorAll('[data-run-filter]')) {
      btn.setAttribute('aria-pressed', String(state === 'run-' + btn.dataset.runFilter));
    }
  }

  // 仅筛选当前页内容，不更改平台、调度或任务启用范围。
  function filterList(group) {
    const list = document.querySelector('[data-list="' + group + '"]');
    if (!list) return;
    const query = document.querySelector('[data-search="' + group + '"]')?.value.trim().toLowerCase() || '';
    const platform = list.querySelector('[data-platform-filter][aria-pressed="true"]')?.dataset.platformFilter;
    const state = list.querySelector('[data-status-filter]')?.value || '';
    const currentRun = state.startsWith('run-');
    const statuses = state === 'run-failed' ? ['failed', 'partial_failed'] : state.replace(/^run-/, '').split(',');
    let visible = 0;
    for (const row of list.querySelectorAll('[data-row]')) {
      row.hidden = Boolean((platform && platform !== row.dataset.platform) ||
        (currentRun && !row.hasAttribute('data-in-run')) || (state && !statuses.includes(row.dataset.state)) ||
        (query && !(row.dataset.row || row.textContent).toLowerCase().includes(query)));
      if (!row.hidden) visible++;
    }
    const empty = list.querySelector('[data-empty]');
    if (empty) empty.hidden = visible > 0;
    if (group === 'tasks') syncRunMetricPressed();
  }

  function syncConfirmGate(input) {
    const form = input.closest('form');
    const btn = form?.querySelector('[data-confirm-submit]');
    if (!btn) return;
    const expected = (input.dataset.confirmWord || '').trim();
    btn.disabled = Boolean(expected) && input.value.trim() !== expected;
  }
  function syncAllConfirmGates() {
    for (const input of document.querySelectorAll('[data-confirm-word]')) syncConfirmGate(input);
  }
  function syncTaskGroupCount(groupEl) {
    if (!groupEl) return;
    const boxes = groupEl.querySelectorAll('input[type="checkbox"]');
    const checked = groupEl.querySelectorAll('input[type="checkbox"]:checked').length;
    const badge = groupEl.querySelector('[data-group-count]');
    if (badge) badge.textContent = checked + ' / ' + boxes.length + ' 已启用';
  }
  syncAllConfirmGates();

  document.addEventListener('input', e => {
    if (e.target.matches('[data-search]')) filterList(e.target.dataset.search);
    if (e.target.matches('[data-confirm-word]')) syncConfirmGate(e.target);
  });
  document.addEventListener('change', e => {
    if (e.target.matches('[data-status-filter]')) filterList('tasks');
    const groupEl = e.target.closest('[data-task-group]');
    if (groupEl && e.target.matches('input[type="checkbox"]')) syncTaskGroupCount(groupEl);
  });
  document.addEventListener('click', e => {
    const groupToggle = e.target.closest('[data-group-toggle]');
    if (groupToggle) {
      const groupEl = groupToggle.closest('[data-task-group]');
      const enable = groupToggle.dataset.groupToggle === 'all';
      for (const box of groupEl?.querySelectorAll('input[type="checkbox"]') || []) box.checked = enable;
      syncTaskGroupCount(groupEl);
      return;
    }
    const copyBtn = e.target.closest('[data-copy-log]');
    if (copyBtn) {
      const text = document.getElementById('log-content')?.textContent || '';
      const done = () => {
        const prev = copyBtn.dataset.origLabel || copyBtn.textContent;
        copyBtn.dataset.origLabel = prev;
        copyBtn.textContent = '已复制';
        clearTimeout(copyBtn._t);
        copyBtn._t = setTimeout(() => { copyBtn.textContent = prev; }, 1800);
      };
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => {});
      } else {
        const area = document.createElement('textarea');
        area.value = text;
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        try { document.execCommand('copy'); done(); } catch {}
        area.remove();
      }
      return;
    }
    const metric = e.target.closest('[data-run-filter]');
    if (metric) {
      const select = document.querySelector('[data-status-filter]');
      const target = 'run-' + metric.dataset.runFilter;
      document.querySelector('[data-search="tasks"]').value = '';
      select.value = select.value === target ? '' : target;
    }
    const tab = metric ? document.querySelector('[data-list="tasks"] [data-platform-filter=""]') : e.target.closest('[data-platform-filter]');
    if (tab) {
      for (const button of tab.parentElement.querySelectorAll('button')) {
        button.setAttribute('aria-pressed', String(button === tab));
      }
      const list = tab.closest('[data-list]');
      filterList(list?.dataset.list || 'tasks');
      if (metric) {
        document.querySelector('#task-list').scrollIntoView({block: 'nearest'});
        document.querySelector('[data-status-filter]').focus({preventScroll: true});
      }
    }
    if (!e.target.closest('.ota-scope')) document.querySelector('.ota-scope[open]')?.removeAttribute('open');
  });
  document.addEventListener('keydown', e => {
    const scope = document.querySelector('.ota-scope[open]');
    if (e.key === 'Escape' && scope) {
      scope.open = false;
      scope.querySelector('summary').focus();
    }
  });
  document.addEventListener('status-refreshed', () => filterList('tasks'));
  window.addEventListener('pageshow', () => {
    document.querySelectorAll('[data-list]').forEach(el => filterList(el.dataset.list));
    syncAllConfirmGates();
  });
})();
