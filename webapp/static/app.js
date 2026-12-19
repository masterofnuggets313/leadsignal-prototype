/* LeadSignal — интерфейс: три блока (что ищем → настройки → прогресс),
   карточки лидов как в маркетплейсе, детальная карточка в модальном окне,
   светлая и тёмная темы. */

(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const state = {
    run: null,
    leads: [],
    tier: 'all',
    q: '',
    source: 'msp',
    listFile: '',
    pollTimer: null,
  };

  const COUNTS = [10, 20, 50, 70, 100, 200];

  const CH_LABEL = {
    telegram: 'Telegram', whatsapp: 'WhatsApp', phone: 'Телефон', email: 'Email',
    vk: 'ВКонтакте', max: 'MAX', github: 'GitHub', habr: 'Хабр', tenchat: 'TenChat',
    linkedin: 'LinkedIn', x: 'X', ok: 'Одноклассники', dzen: 'Дзен', site: 'Сайт',
  };

  const TIER_CLASS = { hot: 'tier-hot', warm: 'tier-warm', cold: 'tier-cold', empty: 'tier-empty' };
  const TIER_LABEL = { hot: 'Горячий', warm: 'Тёплый', cold: 'Холодный', empty: 'Нет данных' };

  // ------------------------------------------------------------ утилиты

  function esc(v) {
    return String(v === null || v === undefined ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function plural(n, one, few, many) {
    const a = Math.abs(n) % 100;
    const b = a % 10;
    if (a > 10 && a < 20) return many;
    if (b > 1 && b < 5) return few;
    if (b === 1) return one;
    return many;
  }

  function fmtPhone(v) {
    const d = String(v || '').replace(/\D/g, '');
    if (d.length === 11 && d[0] === '7') {
      return '+7 ' + d.slice(1, 4) + ' ' + d.slice(4, 7) + '-' + d.slice(7, 9) + '-' + d.slice(9);
    }
    if (d.length === 11 && d[0] === '8') {
      return '+7 ' + d.slice(1, 4) + ' ' + d.slice(4, 7) + '-' + d.slice(7, 9) + '-' + d.slice(9);
    }
    return String(v || '');
  }

  function initials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return '—';
    return (parts[0][0] + (parts[1] ? parts[1][0] : '')).toUpperCase();
  }

  async function api(path, options) {
    const res = await fetch(path, Object.assign({ credentials: 'same-origin' }, options || {}));
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
    if (!res.ok) {
      const detail = (data && (data.detail || data.error)) || text || ('HTTP ' + res.status);
      throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    }
    return data;
  }

  // ------------------------------------------------------------ тема

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem('ls_theme', theme); } catch (e) { /* ignore */ }
  }

  (function initTheme() {
    let saved = 'light';
    try { saved = localStorage.getItem('ls_theme') || 'light'; } catch (e) { /* ignore */ }
    if (saved !== 'dark' && saved !== 'light') saved = 'light';
    applyTheme(saved);
    $('themeToggle').addEventListener('click', () => {
      applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
    });
  })();

  // ------------------------------------------------------------ гео

  async function loadGeo() {
    try {
      const geo = await api('/api/geo');
      const region = $('region');
      const city = $('city');
      (geo.regions || []).forEach((r) => {
        const o = document.createElement('option');
        o.value = r; o.textContent = r;
        region.appendChild(o);
      });
      const fillCities = () => {
        const r = region.value;
        const list = (geo.cities && geo.cities[r]) || [];
        city.innerHTML = '<option value="">Все города</option>';
        list.forEach((c) => {
          const o = document.createElement('option');
          o.value = c; o.textContent = c;
          city.appendChild(o);
        });
        city.disabled = !list.length;
      };
      region.addEventListener('change', fillCities);
      fillCities();
    } catch (e) { /* гео не критично */ }
  }

  // ------------------------------------------------------------ настройки

  function initSettings() {
    // источник — один из чипов
    const chips = $('sourceChips');
    chips.addEventListener('click', (e) => {
      const btn = e.target.closest('.chip-btn');
      if (!btn) return;
      const was = btn.classList.contains('active');
      chips.querySelectorAll('.chip-btn').forEach((b) => b.classList.remove('active'));
      if (!was) {
        btn.classList.add('active');
        state.source = btn.dataset.source;
      } else {
        state.source = '';
      }
    });

    // ползунок «сколько компаний»
    const range = $('countRange');
    const out = $('countValue');
    const syncRange = () => {
      const v = COUNTS[Number(range.value)] || 50;
      out.textContent = v;
      const pct = (Number(range.value) / (COUNTS.length - 1)) * 100;
      range.style.setProperty('--fill', pct + '%');
    };
    range.addEventListener('input', syncRange);
    syncRange();

    // «что собирать» — чисто визуально, полный сбор и так идёт
    $('collectChips').addEventListener('change', (e) => {
      const label = e.target.closest('.chip-check');
      if (label) label.classList.toggle('active', e.target.checked);
    });

    // загрузка CSV
    const fileInput = $('fileInput');
    $('fileBtn').addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', () => uploadFile(fileInput.files[0]));

    const drop = document.querySelector('.upload-row');
    if (drop) {
      ['dragover', 'dragenter'].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault(); drop.classList.add('is-dragover');
      }));
      ['dragleave', 'drop'].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault(); drop.classList.remove('is-dragover');
      }));
      drop.addEventListener('drop', (e) => {
        const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (f) uploadFile(f);
      });
    }

    // ICP
    $('icpBtn').addEventListener('click', async () => {
      const text = $('icpText').value.trim();
      const box = $('icpOut');
      if (!text) { box.classList.remove('hidden'); box.textContent = 'Опишите продукт парой предложений.'; return; }
      box.classList.remove('hidden');
      box.textContent = 'Разбираю…';
      try {
        const view = await api('/api/icp', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text }),
        });
        const parts = [];
        if ((view.industries || []).length) parts.push('<b>Отрасли</b>' + esc(view.industries.join(', ')));
        if ((view.roles || []).length) parts.push('<b>Роли</b>' + esc(view.roles.join(', ')));
        if ((view.triggers || []).length) parts.push('<b>Поводы</b>' + esc(view.triggers.join(', ')));
        if ((view.terms || []).length) parts.push('<b>Слова для поиска</b>' + esc(view.terms.join(', ')));
        box.innerHTML = parts.join('<br>') || 'Ничего не разобрал — попробуйте описать конкретнее.';
        const apply = $('icpApply');
        const term = (view.terms && view.terms[0]) || (view.industries && view.industries[0]) || '';
        if (term) {
          apply.classList.remove('hidden');
          apply.onclick = () => { $('query').value = term; $('query').focus(); };
        }
      } catch (err) {
        box.textContent = 'Не получилось разобрать: ' + err.message;
      }
    });
  }

  let pendingImportFile = null;

  async function uploadFile(file) {
    if (!file) return;
    const status = $('fileStatus');
    status.className = 'file-status';
    status.textContent = 'Читаю файл…';
    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await fetch('/api/import/preview', { method: 'POST', body: fd, credentials: 'same-origin' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'ошибка чтения файла');
      pendingImportFile = file;
      status.textContent = '✓ ' + file.name + ' — ' + data.rows + ' ' + plural(data.rows, 'строка', 'строки', 'строк') + ', колонок: ' + data.columns.length;
      openImportModal(data);
    } catch (err) {
      status.className = 'file-status err';
      status.textContent = '✕ ' + err.message;
      state.listFile = '';
    }
  }

  function openImportModal(data) {
    const modal = $('modal');
    const body = $('modalBody');
    const fields = data.fields || {};
    const cols = data.columns || [];
    const mapping = data.mapping || {};
    const fieldKeys = Object.keys(fields).sort((a, b) => (a === 'name' ? -1 : b === 'name' ? 1 : 0));

    let mapHtml = '<div class="import-map">';
    fieldKeys.forEach((f) => {
      const opts = ['<option value="">— не выбрано —</option>'].concat(
        cols.map((c) => '<option value="' + esc(c) + '"' + (mapping[f] === c ? ' selected' : '') + '>' + esc(c) + '</option>')
      ).join('');
      mapHtml += '<label class="import-field' + (f === 'name' ? ' req' : '') + '">'
        + '<span>' + esc(fields[f]) + (f === 'name' ? ' *' : '') + '</span>'
        + '<select data-field="' + esc(f) + '">' + opts + '</select></label>';
    });
    mapHtml += '</div>';

    const previewCols = cols.slice(0, 8);
    const prevHtml = '<div class="import-preview"><table><thead><tr>'
      + previewCols.map((c) => '<th>' + esc(c) + '</th>').join('')
      + '</tr></thead><tbody>'
      + (data.preview || []).map((row) => '<tr>' + previewCols.map((c) => '<td>' + esc(String(row[c] || '').slice(0, 40)) + '</td>').join('') + '</tr>').join('')
      + '</tbody></table></div>';

    body.innerHTML = ''
      + '<button type="button" class="modal-close" aria-label="Закрыть">×</button>'
      + '<div class="sec-label">Импорт базы</div>'
      + '<div class="import-head">' + esc(pendingImportFile ? pendingImportFile.name : '') + ' · строк: ' + esc(data.rows) + ' · формат: ' + esc(data.format) + '</div>'
      + '<div class="sec-label" style="margin-top:18px">Сопоставление колонок</div>'
      + mapHtml
      + '<div class="sec-label" style="margin-top:18px">Предпросмотр (первые 5 строк)</div>'
      + prevHtml
      + '<div class="import-actions"><button type="button" class="btn-primary" id="importRunBtn">Импортировать</button>'
      + '<span id="importResult" class="import-result"></span></div>';

    modal.classList.remove('hidden');
    modal.setAttribute('aria-hidden', 'false');
    document.body.style.overflow = 'hidden';
    body.querySelector('.modal-close').addEventListener('click', closeModal);
    body.querySelector('#importRunBtn').addEventListener('click', runImport);
  }

  async function runImport() {
    const btn = $('importRunBtn');
    const out = $('importResult');
    const mapping = {};
    document.querySelectorAll('#modalBody select[data-field]').forEach((sel) => {
      if (sel.value) mapping[sel.dataset.field] = sel.value;
    });
    if (!mapping.name) { out.textContent = 'Выберите колонку с названием компании'; return; }
    btn.disabled = true;
    out.textContent = 'Импортирую…';
    try {
      const fd = new FormData();
      fd.append('file', pendingImportFile);
      fd.append('mapping', JSON.stringify(mapping));
      const res = await fetch('/api/import/run', { method: 'POST', body: fd, credentials: 'same-origin' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'ошибка импорта');
      let html = '<b>Готово:</b> загружено ' + data.loaded + ' · дублей ' + data.duplicates + ' · ошибок ' + data.errors;
      if (data.report && data.report.length) {
        html += '<div class="import-errors"><table><thead><tr><th>стр.</th><th>компания</th><th>причина</th></tr></thead><tbody>'
          + data.report.slice(0, 8).map((r) => '<tr><td>' + esc(r.row) + '</td><td>' + esc(r.company) + '</td><td>' + esc(r.reason) + '</td></tr>').join('')
          + '</tbody></table></div>';
      }
      html += '<div class="import-actions2"><a class="btn-ghost btn-sm" href="' + esc(data.report_url) + '" target="_blank" rel="noopener">Скачать отчёт об ошибках</a> '
        + '<button type="button" class="btn-primary btn-sm" id="importUseBtn">Использовать базу</button></div>';
      out.innerHTML = html;
      out.querySelector('#importUseBtn').addEventListener('click', () => {
        state.listFile = data.file;
        closeModal();
        const status = $('fileStatus');
        status.className = 'file-status';
        status.textContent = '✓ ' + (pendingImportFile ? pendingImportFile.name : '') + ' — ' + data.loaded + ' ' + plural(data.loaded, 'компания', 'компании', 'компаний') + ' загружено';
        const chips = $('sourceChips');
        chips.querySelectorAll('.chip-btn').forEach((b) => b.classList.toggle('active', b.dataset.source === 'list'));
        state.source = 'list';
      });
    } catch (err) {
      out.textContent = '✕ ' + err.message;
    } finally {
      btn.disabled = false;
    }
  }

  // Верхняя плашка: человеку важен запрос и источник, а не внутренний номер
  // прогона. Номер остаётся в API и ссылках — в интерфейсе он только мешает.
  const RUN_SOURCE_LABEL = {
    msp: 'Реестр ФНС',
    list: 'Список компаний',
    tenders: 'Закупки ЕИС',
    hh: 'Вакансии hh',
  };

  function runCaption(run) {
    const source = RUN_SOURCE_LABEL[run.source] || 'Поиск';
    const query = (run.query || '').trim();
    return query ? source + ' · ' + query : source;
  }

  // ------------------------------------------------------------ прогон

  async function startRun(e) {
    e.preventDefault();
    if (state.pollTimer) return;
    const body = {
      query: $('query').value.trim(),
      area: $('area').value,
      pages: Number($('pages').value) || 3,
      min_strength: $('strength').value,
      limit: Number($('countValue').textContent) || 50,
      mode: $('mode').value,
      source: state.source,
      region: $('region').value,
      city: $('city').value,
      list_file: state.source === 'list' ? state.listFile : '',
    };
    $('runBtn').disabled = true;
    setProgress('running', 0, 'Запускаю прогон…', 'подготовка');
    try {
      const res = await api('/api/runs', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      pollRun(res.run_id);
    } catch (err) {
      $('runBtn').disabled = false;
      setProgress('error', 0, err.message, 'ошибка');
    }
  }

  function setProgress(status, pct, text, meta) {
    const panel = $('panelProgress');
    panel.classList.toggle('is-running', status === 'running');
    $('progressFill').style.width = Math.max(0, Math.min(100, pct)) + '%';
    $('progressPct').textContent = Math.round(pct) + '%';
    $('progressText').textContent = text || '—';
    if (meta !== undefined) $('progressMeta').textContent = meta;
    if (status === 'error') $('progressText').classList.add('accent');
    else $('progressText').classList.remove('accent');
  }

  function parseProgress(note) {
    const m = /\[(\d+)\/(\d+)\]/.exec(note || '');
    if (m) return Math.round((Number(m[1]) / Math.max(1, Number(m[2]))) * 100);
    if (/Найдено компаний/.test(note || '')) return 4;
    if (/Считаю общий найм/.test(note || '')) return 8;
    if (/Проверяю мобильные/.test(note || '')) return 95;
    return null;
  }

  async function pollRun(runId) {
    try {
      const data = await api('/api/runs/' + runId);
      const run = data.run;
      state.run = run;
      $('runLabel').textContent = runCaption(run);
      if (run.status === 'running') {
        const pct = parseProgress(run.note);
        setProgress('running', pct === null ? 6 : pct, run.note || '…', 'идёт прогон');
        state.pollTimer = setTimeout(() => pollRun(runId), 2500);
        return;
      }
      if (run.status === 'error') {
        setProgress('error', 100, run.note || 'прогон упал', 'ошибка');
        $('runBtn').disabled = false;
        return;
      }
      // done
      setProgress('done', 100, run.note || 'готово', 'завершён');
      $('runBtn').disabled = false;
      state.pollTimer = null;
      await loadLeads(run.id);
    } catch (err) {
      state.pollTimer = null;
      $('runBtn').disabled = false;
      setProgress('error', 0, err.message, 'ошибка');
    }
  }

  // ------------------------------------------------------------ результаты

  async function loadLeads(runId) {
    try {
      state.leads = await api('/api/runs/' + runId + '/leads');
    } catch (err) {
      state.leads = [];
    }
    renderCards();
  }

  function triggerOf(row) {
    if (row.trigger_type === 'tender') {
      const parts = ['закупка'];
      if (row.niche) parts.push(row.niche);
      if (row.deadline) parts.push('до ' + row.deadline);
      return { text: 'Повод: ' + parts.join(' · '), cls: 'tender' };
    }
    if (row.trigger_type === 'news') {
      const parts = [];
      if (row.trigger_title) parts.push(row.trigger_title);
      if (row.trigger_date) parts.push('· ' + row.trigger_date);
      return { text: 'Повод: новость' + (parts.length ? ' — ' + parts.join(' ') : ''), cls: 'news' };
    }
    if (row.trigger_type === 'hh') {
      const parts = [];
      if (row.trigger_vacancies) parts.push(row.trigger_vacancies + ' ' + plural(row.trigger_vacancies, 'вакансия', 'вакансии', 'вакансий'));
      const roles = String(row.roles || '').split(';').map((s) => s.trim()).filter(Boolean);
      if (roles.length) parts.push(roles[0].toLowerCase());
      if (row.trigger_date) parts.push('от ' + row.trigger_date);
      return { text: 'Повод: ' + (parts.join(' · ') || 'вакансии'), cls: '' };
    }
    return { text: 'Повод: не найден', cls: 'none' };
  }

  function cardChannels(row) {
    const out = [];
    const seen = new Set();
    const add = (kind, value) => {
      if (!value) return;
      let label;
      if (kind === 'telegram') label = 'TG @' + String(value).replace(/^@/, '');
      else if (kind === 'whatsapp') label = 'WA ' + fmtPhone(value);
      else if (kind === 'phone') label = fmtPhone(value);
      else label = String(value);
      const key = label.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(label);
    };
    const chans = Array.isArray(row.channels) ? row.channels : [];
    chans.forEach((c) => add(c.kind, c.value));
    if (!out.length) {
      const comp = Array.isArray(row.company_channels) ? row.company_channels : [];
      comp.forEach((c) => add(c.kind, c.value));
    }
    if (!out.length && row.best_kind && row.best_value) add(row.best_kind, row.best_value);
    if (!out.length && row.phone) add('phone', row.phone_pretty || row.phone);
    return out;
  }

  function cardHtml(row) {
    const tier = row.tier || 'empty';
    const tierCls = TIER_CLASS[tier] || 'tier-empty';
    const tierLabel = row.tier_label || TIER_LABEL[tier] || 'Нет данных';
    const hasScore = row.score !== null && row.score !== undefined && row.score !== '';
    const score = hasScore ? Math.round(Number(row.score) * 100) : null;
    const scoreHtml = score === null ? '<div class="score"><b>—</b></div>' : '<div class="score"><b>' + score + '</b><span>/100</span></div>';
    const sub = [row.industry, row.city || row.region].filter(Boolean).join(' · ');
    const chans = cardChannels(row);
    const trig = triggerOf(row);
    const chHtml = chans.length
      ? chans.slice(0, 3).map((c) => '<span class="chan" title="' + esc(c) + '">' + esc(c) + '</span>').join('')
      : '<span class="chan chan-company">каналов нет</span>';
    const personHtml = row.person
      ? '<div class="card-person">'
        + '<span class="avatar">' + esc(initials(row.person)) + '</span>'
        + '<div><div class="pname">' + esc(row.person) + '</div>'
        + '<div class="prole">' + esc(row.role || 'роль не указана') + '</div></div></div>'
      : '<div class="card-person"><span class="avatar">—</span><div><div class="pname">ЛПР не найден</div>'
        + '<div class="prole">' + esc(row.tier_hint || 'контакты компании') + '</div></div></div>';
    return '<article class="card" data-id="' + row.id + '">'
      + '<div class="card-top"><span class="tier ' + tierCls + '">' + esc(tierLabel) + '</span>'
      + scoreHtml + '</div>'
      + '<h3 class="card-name">' + esc(row.name) + '</h3>'
      + (sub ? '<div class="card-sub">' + esc(sub) + '</div>' : '')
      + '<div class="card-line"></div>'
      + personHtml
      + '<div class="card-channels">' + chHtml + '</div>'
      + '<div class="card-trigger ' + trig.cls + '">' + esc(trig.text) + '</div>'
      + '<div class="card-foot"><span class="more-link">Подробнее →</span>'
      + '<span class="prio">приоритет ' + esc(row.priority || '—') + '</span></div>'
      + '</article>';
  }

  function renderCards() {
    const box = $('cards');
    const empty = $('empty');
    const all = state.leads || [];
    let rows = all.slice();
    if (state.tier !== 'all') rows = rows.filter((r) => (r.tier || 'empty') === state.tier);
    const q = state.q.trim().toLowerCase();
    if (q) {
      rows = rows.filter((r) => [r.name, r.person, r.role, r.industry, r.city].some((v) => String(v || '').toLowerCase().includes(q)));
    }
    const hot = all.filter((r) => r.tier === 'hot').length;
    const warm = all.filter((r) => r.tier === 'warm').length;
    const withCh = all.filter((r) => r.telegram || r.whatsapp || r.phone || r.email).length;

    $('resultsTitle').textContent = all.length
      ? 'Найдено ' + all.length + ' ' + plural(all.length, 'лид', 'лида', 'лидов')
      : 'Результаты';
    $('resultsSummary').textContent = all.length
      ? withCh + ' с каналом · ' + hot + ' горячих · ' + warm + ' тёплых' : '';

    if (!rows.length) {
      box.innerHTML = '';
      empty.classList.remove('hidden');
      empty.innerHTML = all.length
        ? '<b>Ничего не найдено по фильтру</b>Сбросьте фильтр или измените запрос.'
        : '<b>Пока пусто</b>Опишите нишу в блоке 1 и нажмите «Найти» — или загрузите свою базу.';
      return;
    }
    empty.classList.add('hidden');
    box.innerHTML = rows.map(cardHtml).join('');
    box.querySelectorAll('.card').forEach((el) => {
      el.addEventListener('click', () => openLead(Number(el.dataset.id)));
    });
  }

  // ------------------------------------------------------------ карточка лида

  function statusOf(ch) {
    const label = ch.status_label || (ch.is_valid ? 'подтверждён' : 'не проверен');
    if (ch.guessed) return { cls: 'st-wait', label: 'гипотеза' };
    if (ch.status === 'verified' || (ch.is_valid && !ch.guessed)) return { cls: 'st-ok', label };
    return { cls: 'st-wait', label };
  }

  const SOURCE_LABEL = {
    userbot: 'Telegram userbot: найден по ФИО',
    reverse_phone: 'обратный поиск по номеру телефона',
    reverse_email: 'совпадение ФИО в адресе почты',
    phone: 'номер телефона → аккаунт',
    website: 'сайт компании',
    email_pattern: 'шаблон почты домена (гипотеза)',
    import: 'исходные данные из загруженной базы',
    tenders: 'извещение ЕИС',
    egrul: 'ЕГРЮЛ / DaData',
    vk: 'VK',
    social: 'соцсеть',
    maigret: 'Maigret через немецкий сервер (принадлежность не подтверждена)',
  };

  function channelRowHtml(ch) {
    const st = statusOf(ch);
    const label = CH_LABEL[ch.kind] || ch.kind;
    const val = ch.kind === 'phone' ? fmtPhone(ch.value) : String(ch.value || '');
    const cls = (ch.kind === 'telegram' || ch.kind === 'email') ? 'tg mail' : '';
    const href = ch.source_url ? ' href="' + esc(ch.source_url) + '" target="_blank" rel="noopener"' : '';
    const valHtml = ch.source_url
      ? '<a class="chan-val ' + cls + '"' + href + '>' + esc(val) + '</a>'
      : '<span class="chan-val ' + cls + '">' + esc(val) + '</span>';
    const src = SOURCE_LABEL[ch.source_kind] || (ch.source_kind ? 'источник: ' + ch.source_kind : 'источник не указан');
    // Если канал найден по номеру — показываем сам номер рядом с Telegram.
    const via = ch.source_value
      ? '<span class="chan-via">· по номеру ' + esc(fmtPhone(ch.source_value)) + '</span>'
      : '';
    const srcHtml = '<div class="chan-source">Откуда: <b>' + esc(src) + '</b>' + via + '</div>';
    const staleBadge = (ch.is_stale || ch.freshness_status === 'stale')
      ? '<span class="chan-status st-stale" title="Срок актуальности истёк">устарел</span>'
      : '';
    const conflictBadge = (ch.has_conflict || ch.ownership_status === 'conflict' || ch.check_status === 'conflict')
      ? '<span class="chan-status st-conflict" title="' + esc(ch.conflict_note || 'Противоречие между источниками') + '">противоречие</span>'
      : '';
    return '<div class="chan-row">'
      + '<span class="chan-kind">' + esc(label) + '</span>'
      + valHtml
      + '<span class="chan-status ' + st.cls + '">' + esc(st.label) + '</span>'
      + staleBadge
      + conflictBadge
      + '</div>'
      + srcHtml
      + (ch.conflict_note ? '<div class="chan-note" style="color:#b91c1c">' + esc(ch.conflict_note) + '</div>' : '')
      + (ch.check_note ? '<div class="chan-note">' + esc(ch.check_note) + '</div>' : '');
  }

  function financeChart(fins) {
    const rows = (fins || []).slice(-6);
    const max = Math.max(1, ...rows.flatMap((f) => [Math.abs(f.revenue || 0), Math.abs(f.profit || 0)]));
    const w = 320, h = 112, pad = 10;
    let bars = '';
    rows.forEach((f, i) => {
      const slot = (w - 2 * pad) / rows.length;
      const x = pad + i * slot;
      const bw = Math.max(4, slot / 2 - 2);
      const rh = Math.max(2, Math.abs(f.revenue || 0) / max * (h - 32));
      const ph = Math.max(2, Math.abs(f.profit || 0) / max * (h - 32));
      bars += '<rect class="fin-rev" x="' + x + '" y="' + (h - 22 - rh) + '" width="' + bw + '" height="' + rh + '" rx="2"/>'
        + '<rect class="fin-profit" x="' + (x + bw + 2) + '" y="' + (h - 22 - ph) + '" width="' + bw + '" height="' + ph + '" rx="2"/>'
        + '<text x="' + (x + bw) + '" y="' + (h - 5) + '" font-size="10" fill="var(--muted)">' + esc(f.year) + '</text>';
    });
    return '<div class="fin-chart"><svg viewBox="0 0 ' + w + ' ' + h + '">' + bars + '</svg>'
      + '<div class="chan-note">Выручка и прибыль по годам; источник: '
      + esc((fins[0] || {}).source || 'не указан') + '</div></div>';
  }

  function factRow(k, v) {
    if (v === null || v === undefined || v === '') return '';
    return '<div class="fact-row"><span class="fk">' + esc(k) + '</span><span class="fv">' + esc(v) + '</span></div>';
  }

  async function openLead(id) {
    const modal = $('modal');
    const body = $('modalBody');
    body.innerHTML = '<div class="empty">Загружаю карточку…</div>';
    modal.classList.remove('hidden');
    modal.setAttribute('aria-hidden', 'false');
    document.body.style.overflow = 'hidden';
    try {
      const d = await api('/api/leads/' + id);
      body.innerHTML = modalHtml(d);
      body.querySelector('.modal-close').addEventListener('click', closeModal);
      body.querySelectorAll('.vbtn').forEach((b) => b.addEventListener('click', () => markVerdict(b, d)));
    } catch (err) {
      body.innerHTML = '<div class="empty">Не удалось открыть карточку: ' + esc(err.message) + '</div>';
    }
  }

  function closeModal() {
    $('modal').classList.add('hidden');
    $('modal').setAttribute('aria-hidden', 'true');
    document.body.style.overflow = '';
  }

  function modalHtml(d) {
    const tier = d.tier || 'empty';
    const tierCls = TIER_CLASS[tier] || 'tier-empty';
    const tierLabel = d.tier_label || TIER_LABEL[tier] || 'Нет данных';
    const hasScore = d.score !== null && d.score !== undefined && d.score !== '';
    const score = hasScore ? Math.round(Number(d.score) * 100) : null;
    const scoreHtml = score === null ? '<div class="score" style="margin:6px 0 0 10px"><b>—</b></div>' : '<div class="score" style="margin:6px 0 0 10px"><b>' + score + '</b><span>/100</span></div>';
    const people = d.people || [];
    const compCh = d.company_channels || [];

    let left = '<div class="sec-label">Кому звонить</div>';
    if (!people.length) {
      left += '<div class="chan-note">ЛПР не найден — ниже контакты компании.</div>';
    }
    people.forEach((p) => {
      const linkBadge = p.link_status === 'conflict'
        ? ' <span class="chan-status st-conflict">противоречие связи</span>'
        : (p.link_status === 'stale' ? ' <span class="chan-status st-stale">связь устарела</span>' : '');
      left += '<div class="person-head"><span class="avatar">' + esc(initials(p.full_name)) + '</span>'
        + '<div><div class="pname">' + esc(p.full_name) + linkBadge + '</div>'
        + '<div class="prole">' + esc(p.role || 'должность не указана') + '</div></div></div>';
      (p.channels || []).forEach((ch) => { left += channelRowHtml(ch); });
      const reasons = String(p.reasons || '').split(';').map((s) => s.trim()).filter(Boolean);
      reasons.slice(0, 4).forEach((r) => { left += '<div class="reason">' + esc(r) + '</div>'; });
    });

    if (compCh.length) {
      left += '<div class="sec-label" style="margin-top:26px">Контакты компании</div>';
      compCh.slice(0, 8).forEach((ch) => { left += channelRowHtml(ch); });
    }

    let right = '<div class="sec-label">Компания</div><div class="fact-box">'
      + factRow('Юрлицо', d.legal_name)
      + factRow('ИНН', d.inn)
      + factRow('ОГРН', d.ogrn)
      + factRow('ОКВЭД', d.okved)
      + factRow('Численность', d.employees)
      + factRow('Отрасль', d.industry)
      + factRow('Город', d.city || d.region)
      + factRow('Директор', d.director_name)
      + '</div>';

    // Повод: что именно произошло и почему звонок уместен. Активность (hh-маркер) —
    // отдельный блок ниже, не дублируем её в поводе.
    let trigTitle = 'Повод не найден';
    const trigLines = [];
    let trigLink = '';
    if (d.trigger_type === 'tender') {
      trigTitle = 'Повод: закупка ЕИС';
      if (d.niche) trigLines.push('Ниша: ' + d.niche);
      if (d.deadline) trigLines.push('Срок подачи: ' + d.deadline);
      if (d.price) trigLines.push('Цена закупки: ' + d.price);
      if (d.vacancy_url) trigLink = d.vacancy_url;
    } else if (d.trigger_type === 'hh') {
      trigTitle = 'Повод: вакансия — компания нанимает';
      const roles = String(d.roles || '').split(';').map((x) => x.trim()).filter(Boolean);
      const parts = [];
      if (d.trigger_vacancies) parts.push(d.trigger_vacancies + ' ' + plural(d.trigger_vacancies, 'вакансия', 'вакансии', 'вакансий'));
      if (roles.length) parts.push('ищет: ' + roles.slice(0, 4).join(', '));
      if (parts.length) trigLines.push(parts.join(' · '));
      if (d.total_open) trigLines.push('Всего открыто: ' + d.total_open);
      if (d.trigger_date) trigLines.push('Дата публикации: ' + d.trigger_date);
      if (d.vacancy_url) trigLink = d.vacancy_url;
    } else if (d.trigger_type === 'news') {
      trigTitle = 'Повод: новость';
      if (d.trigger_title) trigLines.push(d.trigger_title);
      if (d.trigger_date) trigLines.push('Дата: ' + d.trigger_date);
      if (d.trigger_url) trigLink = d.trigger_url;
    } else {
      trigLines.push('Новости по компании не нашлись, закупок и вакансий нет — повода для звонка пока нет.');
    }
    right += '<div class="sec-label" style="margin-top:26px">Повод</div>'
      + '<div class="trigger-box"><div class="tt">' + esc(trigTitle) + '</div>'
      + trigLines.map((l) => '<div class="ts">' + esc(l) + '</div>').join('')
      + (trigLink ? '<a href="' + esc(trigLink) + '" target="_blank" rel="noopener">Открыть источник →</a>' : '')
      + '</div>'
      + (d.activity ? '<div class="sec-label" style="margin-top:26px">Что происходит в компании</div><div class="activity-box">' + esc(d.activity) + '</div>' : '');

    // действия: позвонить / написать
    const person = people[0] || {};
    const pCh = person.channels || [];
    const phoneCh = pCh.find((c) => c.kind === 'phone') || compCh.find((c) => c.kind === 'phone');
    const tgCh = pCh.find((c) => c.kind === 'telegram') || compCh.find((c) => c.kind === 'telegram');
    const waCh = pCh.find((c) => c.kind === 'whatsapp') || compCh.find((c) => c.kind === 'whatsapp');
    const mailCh = pCh.find((c) => c.kind === 'email') || compCh.find((c) => c.kind === 'email');

    let actions = '';
    if (phoneCh) actions += '<a class="btn-primary" style="display:inline-flex;align-items:center;text-decoration:none" href="tel:' + esc(phoneCh.value) + '">Позвонить</a>';
    if (tgCh && tgCh.value) {
      const tgUrl = /^https?:/.test(tgCh.value) ? tgCh.value : 'https://t.me/' + String(tgCh.value).replace(/^@/, '');
      actions += '<a class="btn-ghost" href="' + esc(tgUrl) + '" target="_blank" rel="noopener">Написать в Telegram</a>';
    }
    if (waCh) actions += '<a class="btn-ghost" href="https://wa.me/' + esc(String(waCh.value).replace(/\D/g, '')) + '" target="_blank" rel="noopener">Написать в WhatsApp</a>';
    if (mailCh) actions += '<a class="btn-ghost" href="mailto:' + esc(mailCh.value) + '">Написать на почту</a>';
    actions += '<span class="spacer"></span><button type="button" class="btn-ghost" id="modalExportBtn">Выгрузить CSV</button>';

    const verdict = '<div class="sec-label" style="margin-top:26px">Это тот человек?</div>'
      + '<div class="verdict-row">'
      + '<button type="button" class="vbtn" data-verdict="yes" data-kind="' + esc((tgCh || phoneCh || mailCh || {}).kind || '') + '" data-value="' + esc((tgCh || phoneCh || mailCh || {}).value || '') + '">Да, тот — поднять</button>'
      + '<button type="button" class="vbtn" data-verdict="no" data-kind="' + esc((tgCh || phoneCh || mailCh || {}).kind || '') + '" data-value="' + esc((tgCh || phoneCh || mailCh || {}).value || '') + '">Нет, не тот</button>'
      + '</div>';

    // История приходит из observations: когда впервые увидели и когда видели
    // последний раз. Без неё непонятно, свежий ли контакт в карточке.
    const obs = d.observations || [];
    const finances = d.finances || [];
    const financeTab = '<details class="obs-details">'
      + '<summary>Финансы и партнёр' + (finances.length ? ' (' + finances.length + ')' : '') + '</summary>'
      + (finances.length ? financeChart(finances)
        : '<div class="chan-note">Нет данных. Финансовый провайдер не подключён: выручка, прибыль '
          + 'и динамика появятся после подключения DaData «Расширенный» или Контур.Фокус.</div>')
      + '</details>';

    const history = obs.length
      ? '<details class="obs-details">'
        + '<summary>История наблюдений (' + esc(obs.length) + ')</summary>'
        + '<div class="obs-list">' + obs.map((o) =>
            '<div class="obs-row"><span class="fk">' + esc(o.kind) + ': ' + esc(o.value) + '</span>'
            + '<span class="fv">' + esc(String(o.first_seen || '').slice(0, 10))
            + ' — ' + esc(String(o.last_seen || '').slice(0, 10)) + '</span></div>'
          ).join('') + '</div>'
        + '</details>'
      : '';

    const compEvs = d.company_evidences || [];
    const evidencesTab = compEvs.length
      ? '<details class="obs-details">'
        + '<summary>Доказательства компании (' + esc(compEvs.length) + ')</summary>'
        + '<div class="obs-list">' + compEvs.map((e) =>
            '<div class="obs-row"><span class="fk">' + esc(e.fact || 'факт') + ' · ' + esc(e.source_name || '') + '</span>'
            + '<span class="fv">' + esc(e.quote || e.context || '')
            + (e.url ? ' <a href="' + esc(e.url) + '" target="_blank" rel="noopener">источник →</a>' : '')
            + '</span></div>'
          ).join('') + '</div>'
        + '</details>'
      : '';

    return '<div class="modal-head"><div><h2>' + esc(d.name) + '</h2>'
      + '<div class="modal-sub">' + esc([
        d.legal_name, d.inn ? 'ИНН ' + d.inn : '', d.ogrn ? 'ОГРН ' + d.ogrn : '', d.industry, d.city || d.region,
      ].filter(Boolean).join(' · ')) + '</div></div>'
      + '<span class="tier ' + tierCls + '" style="margin-top:6px">' + esc(tierLabel) + '</span>'
      + scoreHtml
      + '<button type="button" class="modal-close" aria-label="Закрыть">×</button></div>'
      + '<div class="modal-line"></div>'
      + '<div class="modal-grid"><div>' + left + '</div><div>' + right + verdict + evidencesTab + history + financeTab + '</div></div>'
      + '<div class="modal-line"></div>'
      + '<div class="modal-actions">' + actions + '</div>';
  }

  async function markVerdict(btn, d) {
    const kind = btn.dataset.kind;
    const value = btn.dataset.value;
    if (!kind || !value) return;
    try {
      await api('/api/verdicts', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          kind, value, verdict: btn.dataset.verdict,
          person_name: (d.people && d.people[0] && d.people[0].full_name) || '',
          company: d.name || '', company_id: d.id,
        }),
      });
      btn.closest('.verdict-row').querySelectorAll('.vbtn').forEach((b) => b.classList.remove('on', 'off'));
      btn.classList.add(btn.dataset.verdict === 'yes' ? 'on' : 'off');
    } catch (err) {
      alert('Не удалось сохранить: ' + err.message);
    }
  }

  // ------------------------------------------------------------ экспорт и поиск

  function exportCsv() {
    if (!state.run) return;
    window.location.href = '/api/export?run_id=' + state.run.id;
  }

  function exportXlsx() {
    if (!state.run) return;
    window.location.href = '/api/export/xlsx?run_id=' + state.run.id;
  }



  async function openSources() {
    const modal = $('modal');
    const body = $('modalBody');
    body.innerHTML = '<div class="empty">Загружаю источники…</div>';
    modal.classList.remove('hidden');
    modal.setAttribute('aria-hidden', 'false');
    document.body.style.overflow = 'hidden';
    try {
      const res = await fetch('/api/sources', { credentials: 'same-origin' });
      const data = await res.json();
      if (!res.ok) throw new Error('ошибка загрузки');
      renderSourcesModal(Array.isArray(data) ? data : []);
    } catch (err) {
      body.innerHTML = '<button type="button" class="modal-close" aria-label="Закрыть">×</button>'
        + '<div class="empty">Не удалось загрузить источники: ' + esc(err.message) + '</div>';
      body.querySelector('.modal-close').addEventListener('click', closeModal);
    }
  }

  function renderSourcesModal(items) {
    const body = $('modalBody');
    const statusCls = { ok: 'ok', needs_key: 'key', limited: 'limited', unavailable: 'off' };
    const statusLabel = { ok: 'Работает', needs_key: 'Нужен ключ', limited: 'Ограничен', unavailable: 'Недоступен' };
    const order = { ok: 0, limited: 1, needs_key: 2, unavailable: 3 };
    const rows = (items || []).slice().sort((a, b) =>
      (order[a.status] ?? 9) - (order[b.status] ?? 9) || String(a.name).localeCompare(String(b.name))
    );
    const badges = (items || []).reduce((acc, x) => {
      acc[x.status] = (acc[x.status] || 0) + 1;
      return acc;
    }, {});

    let html = '<button type="button" class="modal-close" aria-label="Закрыть">×</button>'
      + '<div class="sec-label">Источники</div>'
      + '<div class="import-head">' + esc((items || []).length) + ' источников · '
      + Object.entries(badges).map(([k, n]) => esc(statusLabel[k] || k) + ': ' + n).join(' · ')
      + '</div>'
      + '<div class="import-head" style="margin-top:6px">Статус «Нужен ключ» означает: интеграция подготовлена, '
      + 'но платный провайдер не подключён — данные не выдумываются.</div>'
      + '<div class="src-table-wrap"><table class="src-table"><thead><tr>'
      + '<th>Источник</th><th>Статус</th><th>Тип</th><th>Ограничения</th><th>Стоимость</th>'
      + '<th>Вызовы</th><th>Ошибки</th><th>Время, мс</th><th>Примечание</th>'
      + '</tr></thead><tbody>';
    rows.forEach((s) => {
      const st = s.status || 'ok';
      html += '<tr>'
        + '<td><b>' + esc(s.name) + '</b></td>'
        + '<td><span class="src-badge ' + esc(statusCls[st] || 'limited') + '">' + esc(statusLabel[st] || st) + '</span></td>'
        + '<td>' + esc(s.kind || '—') + '</td>'
        + '<td>' + esc(s.limits || '—') + '</td>'
        + '<td>' + esc(s.cost || '—') + '</td>'
        + '<td>' + esc(s.calls || 0) + (s.ok_calls ? ' (' + esc(s.ok_calls) + ' ok)' : '') + '</td>'
        + '<td>' + esc(s.errors || 0) + '</td>'
        + '<td>' + esc(s.total_ms || 0) + '</td>'
        + '<td>' + esc(s.note || '') + '</td>'
        + '</tr>';
    });
    html += '</tbody></table></div>'
      + '<div class="import-actions2"><button type="button" class="btn-ghost btn-sm" id="sourcesRefresh">Обновить</button></div>';
    body.innerHTML = html;
    body.querySelector('.modal-close').addEventListener('click', closeModal);
    body.querySelector('#sourcesRefresh').addEventListener('click', openSources);
  }

  function initEvents() {
    $('searchForm').addEventListener('submit', startRun);
    $('exportBtn').addEventListener('click', exportCsv);
    $('exportXlsxBtn').addEventListener('click', exportXlsx);
    $('sourcesBtn').addEventListener('click', openSources);
    $('modalBackdrop').addEventListener('click', closeModal);
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

    $('tierChips').addEventListener('click', (e) => {
      const btn = e.target.closest('.chip-btn');
      if (!btn) return;
      $('tierChips').querySelectorAll('.chip-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      state.tier = btn.dataset.tier;
      renderCards();
    });
    $('searchBox').addEventListener('input', (e) => {
      state.q = e.target.value;
      renderCards();
    });
  }

  // ------------------------------------------------------------ старт

  async function init() {
    initEvents();
    initSettings();
    loadGeo();
    try {
      const latest = await api('/api/runs/latest');
      if (latest && latest.run) {
        const run = latest.run;
        state.run = run;
        $('runLabel').textContent = runCaption(run);
        if (run.status === 'running') {
          setProgress('running', parseProgress(run.note) || 6, run.note || '…', 'идёт прогон');
          pollRun(run.id);
        } else if (run.status === 'done') {
          setProgress('done', 100, run.note || 'готово', 'завершён');
          await loadLeads(run.id);
        } else {
          setProgress('error', 0, run.note || 'ошибка', 'ошибка');
        }
      } else {
        renderCards();
      }
    } catch (err) {
      renderCards();
    }
  }

  init();
})();
