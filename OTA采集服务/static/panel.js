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
  }
  document.addEventListener('input', e => {
    if (e.target.matches('[data-search]')) filterList(e.target.dataset.search);
  });
  document.addEventListener('change', e => {
    if (e.target.matches('[data-status-filter]')) filterList('tasks');
  });
  document.addEventListener('click', e => {
    const metric = e.target.closest('[data-run-filter]');
    if (metric) {
      document.querySelector('[data-search="tasks"]').value = '';
      document.querySelector('[data-status-filter]').value = 'run-' + metric.dataset.runFilter;
    }
    const tab = metric ? document.querySelector('[data-platform-filter=""]') : e.target.closest('[data-platform-filter]');
    if (tab) {
      for (const button of tab.parentElement.querySelectorAll('button')) {
        button.setAttribute('aria-pressed', String(button === tab));
      }
      filterList('tasks');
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
  window.addEventListener('pageshow', () => document.querySelectorAll('[data-list]').forEach(el => filterList(el.dataset.list)));
})();
