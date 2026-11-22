const $ = (id) => document.getElementById(id);

const STRENGTH_LABEL = {
  hot: "горячий",
  warm: "тёплый",
  unverified: "не проверить",
  weak: "слабый",
  micro: "микро",
  enterprise: "корпорация",
  agency: "агентство",
  // Компании из готового списка: сигнала найма у них нет, но показывать
  // сырое «list» в колонке «Сигнал» бессмысленно.
  list: "список",
  // Заказчик из извещения ЕИС: сигнал не найм, а бюджет и названное ЛПР.
  tender: "закупка",
  // Компания из реестра ФНС или МСП: сигнала найма нет, компания взята по
  // виду деятельности и региону. Без этой строки в колонке стояло сырое
  // «registry», и человек не понимал, откуда взялась строка.
  registry: "реестр",
  "?": "?",
};

/* Подсказка к чипу сигнала. Без нее «закупка» в колонке «Сигнал» выглядит как
   непонятная пометка: человек не знает ни откуда строка, ни что с ней делать. */
const STRENGTH_HINT = {
  hot: "много вакансий по роли-триггеру: команда растет, порядок отстает",
  warm: "есть вакансии по роли-триггеру",
  unverified: "вакансии есть, но проверить компанию не удалось",
  weak: "единичные сигналы найма",
  micro: "микрокомпания",
  enterprise: "крупная компания",
  agency: "агентство, а не работодатель",
  list: "компания из готового списка, сигнала найма нет",
  tender: "заказчик из извещения ЕИС: бюджет опубликован, контакты открыты",
  registry: "компания из реестра по виду деятельности и региону: найма нет, есть ИНН и директор",
};

const state = {
  runId: null,
  leads: [],
  labels: {},
  pollTimer: null,
  // Ручные решения по каналам: ключ "тип|значение" → "yes" | "no".
  verdicts: {},
  // Что показывать. Клиент приходит не за «всеми строками», а за ответом
  // «с кого начинать», поэтому фильтр по потенциалу — главный. Регион и
  // текстовый поиск добавлены потому, что база закупок собирается по всей
  // стране, и обзвон всегда идет по территориям, а не целиком.
  filters: { tier: "all", kind: "all", confirmed: false, multi: false, region: "all", text: "" },
  // Что клиент заказал собрать. Влияет на колонки таблицы и на выгрузку:
  // если телефоны не нужны, колонка не мозолит глаза.
  collect: { person: true, email: true, phone: true, messenger: true, deal: true },
  // Строка поиска подставляется один раз, по загруженному прогону.
  querySynced: false,
  // Прогон по закупкам: считается по-другому и подписывается иначе.
  isTender: false,
  // Выбранный источник и справочник регионов для формы.
  source: "tenders",
  geo: { regions: [], cities: {} },
  lastRun: null,
  lastStats: null,
  // Разобранный портрет клиента. Нужен кнопке «Подставить отрасль».
  icp: null,
};

/* Температура лида. Подписи совпадают с leadgen/tier.py: если разойдутся,
   клиент увидит «Горячий» в списке и «Теплый» в карточке. */
const TIER_META = {
  hot: { label: "Горячий", hint: "есть личный канал ЛПР — можно писать или звонить" },
  warm: { label: "Теплый", hint: "ЛПР найден, канал только корпоративный" },
  cold: { label: "Холодный", hint: "ЛПР найден, контактов нет" },
  empty: { label: "Нет данных", hint: "ЛПР не найден" },
};

const TIER_ORDER = ["hot", "warm", "cold", "empty"];

/* Статус контакта. Это ответ на вопрос «реальный контакт или догадка»,
   и он должен читаться без подсказки. */
const STATUS_META = {
  verified: { cls: "ok", mark: "✓", label: "подтверждён" },
  probable: { cls: "guess", mark: "≈", label: "вероятно" },
  unverified: { cls: "bad", mark: "·", label: "не проверен" },
  rejected: { cls: "bad", mark: "✕", label: "отклонён" },
};

const fmt = (n) => (n === null || n === undefined || n === "" ? "—" : String(n));
const pct = (v) =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`;

function scoreClass(score) {
  if (score >= 0.7) return "hi";
  if (score >= 0.4) return "mid";
  return "";
}

/* ---------------- загрузка ---------------- */

async function api(path, options) {
  // Заголовок ставится здесь, а не в каждом вызове. Без него FastAPI отвечает
  // 422 на любой POST с JSON-телом, и кнопка в интерфейсе молча не срабатывает:
  // запрос уходит, ответ — ошибка, а пользователь видит только alert.
  const opts = { ...(options || {}) };
  if (opts.body && !(opts.headers || {})["Content-Type"]) {
    opts.headers = { ...(opts.headers || {}), "Content-Type": "application/json" };
  }
  const res = await fetch(path, opts);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text.slice(0, 200)}`);
  }
  return res.json();
}

/* Регионы и города для формы. Список отдает сервер по собранным извещениям:
   показывать субъекты, которых в базе нет, значит обещать пустой результат. */
async function loadGeo() {
  const region = $("region");
  if (!region) return;
  try {
    state.geo = await api("/api/geo");
  } catch (e) {
    return;
  }
  const keep = region.value;
  region.innerHTML =
    '<option value="">Все регионы</option>' +
    state.geo.regions
      .map((r) => `<option value="${escapeHtml(r)}">${escapeHtml(r)}</option>`)
      .join("");
  if (keep && state.geo.regions.includes(keep)) region.value = keep;
  fillCities();
}

function fillCities() {
  const region = $("region");
  const city = $("city");
  if (!city) return;
  const list = (state.geo.cities || {})[region ? region.value : ""] || [];
  const keep = city.value;
  city.innerHTML =
    '<option value="">Все города</option>' +
    list.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
  city.disabled = !list.length;
  if (keep && list.includes(keep)) city.value = keep;
}

// hh понимает только «Москва или вся Россия», поэтому для него выбор региона
// сводится к этим двум. Для закупок регион и город уходят отдельными полями.
function syncAreaFromRegion() {
  const region = $("region");
  const area = $("area");
  if (!area) return;
  const value = region ? region.value : "";
  const moscow = value === "Москва" || value === "Московская область";
  area.value = moscow ? "msk" : "ru";
}

function applyCollect() {
  const table = $("leadsTable");
  if (!table) return;
  const c = state.collect;
  table.classList.toggle("hide-person", !c.person);
  table.classList.toggle("hide-channel", !c.email && !c.phone && !c.messenger);
  table.classList.toggle("hide-deal", !c.deal);
}

async function init() {
  try {
    state.labels = await api("/api/labels");
  } catch (e) {
    state.labels = {};
  }
  await loadVerdicts();
  await loadBaseInfo();
  // Ссылка на конкретный прогон: ?run=36. Нужна, чтобы показать выбранный
  // прогон на встрече, не листая список, и чтобы снимок экрана снимался с
  // того прогона, о котором идет речь.
  const wanted = new URLSearchParams(location.search).get("run");
  try {
    const data = wanted ? await api(`/api/runs/${encodeURIComponent(wanted)}`) : await api("/api/runs/latest");
    if (!data.run) {
      renderEmpty(
        "Данных пока нет",
        "Запустите первый сбор: приложение обойдёт hh.ru, найдёт компании с активным наймом нужной роли, определит домен и попробует найти решающего человека на их сайте. Это занимает одну–три минуты."
      );
      $("runLabel").textContent = "прогонов ещё не было";
      return;
    }
    state.runId = data.run.id;
    renderRun(data.run, data.stats);
    // Источник прогона важнее выбранного по умолчанию: иначе при открытии
    // выдачи из закупок подсвечен реестр ФНС, и подсказка под полем говорит
    // не про тот источник, которым собирали.
    if (data.run.source) setSource(data.run.source);
    if (data.run.status === "running") {
      startPolling(data.run.id);
    } else {
      await loadLeads(data.run.id);
    }
  } catch (e) {
    renderEmpty("Не удалось загрузить данные", String(e.message));
  }
}

function verdictKey(kind, value) {
  return `${String(kind || "").toLowerCase()}|${String(value || "").replace(/^@/, "").toLowerCase()}`;
}

/* Сколько уже накоплено в базе. Показывается до запуска: это ответ на вопрос
   «зачем гонять с нуля, если контакты уже есть». */
async function loadBaseInfo() {
  const box = $("baseInfo");
  if (!box) return;
  // Строка «в базе» считает доменную базу переиспользования. У заказчиков из
  // извещений домена нет, они в неё не попадают, и рядом с таблицей на 96 строк
  // «18 компаний» выглядит как ошибка счёта.
  if (state.isTender) {
    box.classList.add("hidden");
    return;
  }
  try {
    const b = await api("/api/base");
    if (!b.domains) {
      box.classList.add("hidden");
      return;
    }
    const ttl = b.ttl_days > 0 ? `свежих (≤${b.ttl_days} дн.): ${b.domains_fresh}` : "переиспользование выключено";
    // Все три числа считаются по всей базе, без фильтров. Раньше компании
    // считались только по строкам с доменом, а люди по всем подряд, и рядом
    // с «18 компаний» стояло «540 человек». Разные основания в одной строке
    // читаются как ошибка счёта.
    box.innerHTML =
      `<span class="base-label">в базе</span>` +
      `<span><b>${b.companies}</b> компаний</span>` +
      `<span><b>${b.people}</b> человек</span>` +
      `<span><b>${b.contacts}</b> подтверждённых контактов</span>` +
      (b.contacts_probable
        ? `<span class="base-dim">${b.contacts_probable} вероятных</span>`
        : "") +
      `<span class="base-dim">${b.domains} доменов для повторного сбора · ${ttl}</span>`;
    box.classList.remove("hidden");
  } catch (e) {
    box.classList.add("hidden");
  }
}

async function loadVerdicts() {
  try {
    const data = await api("/api/verdicts");
    state.verdicts = {};
    for (const item of data.items || []) {
      state.verdicts[verdictKey(item.kind, item.value)] = item.verdict;
    }
    renderPrecision(data.precision || [], data);
  } catch (e) {
    state.verdicts = {};
    renderPrecision([]);
  }
}

/* Источники называются человеческими словами: «userbot» в отчёте о точности
   ничего не говорит тому, кто будет по нему решать, что масштабировать. */
const SOURCE_LABEL = {
  userbot: "юзербот по ФИО",
  phone: "телефон → Telegram",
  website: "сайт компании",
  pattern: "адрес по шаблону",
  email_pattern: "адрес по шаблону",
  websearch: "поиск в вебе",
  egrul: "ЕГРЮЛ",
  social: "соцсети",
  hh: "hh.ru",
};

/* Меньше пяти решений — это не точность, а один случай. 100% на одной отметке
   читаются как «источник идеальный» и уводят не туда, поэтому такая строка
   честно пишет «мало данных», а не процент. */
const PRECISION_MIN = 5;

/* Доказательство без цитаты — это ссылка, а не доказательство. И ссылка должна
   вести туда, где данные правда видны: карточки компании по ИНН у DaData нет,
   `https://dadata.ru/<ИНН>` отдает 404. Для ЕГРЮЛ ведем в сервис ФНС, где ИНН
   из цитаты вставляется в поле поиска. */
const EVIDENCE_LABEL = {
  egrul: "ЕГРЮЛ",
  userbot: "Telegram",
  website: "сайт компании",
  websearch: "поиск в вебе",
  social: "соцсеть",
  hh: "hh.ru",
  email: "почта",
  phone: "телефон",
};

function evidenceItem(ev) {
  const kind = EVIDENCE_LABEL[ev.source_kind] || ev.source_kind || "источник";
  const quote = (ev.quote || "").trim();
  const url = ev.url || "";
  const isRegistry = ev.source_kind === "egrul";
  const linkText = isRegistry ? "проверить в ФНС" : url.replace(/^https?:\/\//, "");
  const link = url
    ? `<a class="ev-link" href="${escapeHtml(url)}" target="_blank" rel="noopener">${escapeHtml(linkText)}</a>`
    : "";
  return `<li class="ev-item">
    <span class="ev-kind">${escapeHtml(kind)}</span>
    ${quote ? `<span class="ev-quote">${escapeHtml(quote)}</span>` : ""}
    ${link}
  </li>`;
}

/* Точность по источникам — то, ради чего петля и делалась. Пока отметок нет,
   блок скрыт: пустая таблица выглядит как поломка.

   Считается по каналам, а не по компаниям: одна компания дает пять каналов,
   и «тот» на одном из них ничего не говорит про остальные четыре. Поэтому в
   шапке стоит знаменатель, а рядом с процентом — предупреждение о маленькой
   выборке: без них цифра выглядит надежнее, чем есть. */
function renderPrecision(rows, summary) {
  const box = $("precision");
  if (!box) return;
  // Точность по источникам считается по отметкам «тот или не тот» для почты и
  // профилей. В прогоне по закупкам этих отметок нет, и блок показывал бы
  // «адрес по шаблону 1» рядом с официальными извещениями.
  if (state.isTender) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  if (!rows.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const body = rows
    .map((r) => {
      const total = r.total || (r.yes + r.no) || 0;
      const enough = total >= PRECISION_MIN;
      const prec = enough
        ? `${Math.round(r.precision * 100)}%`
        : '<span class="prec-thin">мало данных</span>';
      return `
      <tr>
        <td>${escapeHtml(SOURCE_LABEL[r.source] || r.source)}</td>
        <td class="num ok">${r.yes}</td>
        <td class="num bad">${r.no}</td>
        <td class="num muted">${total}</td>
        <td class="num prec">${prec}</td>
      </tr>`;
    })
    .join("");

  const marked = summary && summary.total ? summary.total : rows.reduce((s, r) => s + r.yes + r.no, 0);
  box.innerHTML = `
    <h3>Точность по источникам
      <span class="muted">— по вашим отметкам, вся база</span></h3>
    <table class="prec-table">
      <thead>
        <tr><th>Источник</th><th>тот</th><th>не тот</th><th>всего</th><th>precision</th></tr>
      </thead>
      <tbody>${body}</tbody>
    </table>
    <p class="prec-note">Решений по каналам: ${marked}. Считается по всей базе,
      включая прошлые прогоны, а не по компаниям на экране. Процент появляется
      с ${PRECISION_MIN} решений по источнику.</p>`;
  box.classList.remove("hidden");
}

/* Кнопки «тот / не тот». Решение сохраняется на сервере и переиспользуется
   в следующих прогонах: «не тот» больше не появится, «тот» станет
   подтверждённым. Без этого одну и ту же работу пришлось бы делать каждый раз. */
function verdictControls(ch, personName) {
  if (ch.guessed) return "";
  const key = verdictKey(ch.kind, ch.value);
  const current = state.verdicts[key];
  if (current === "yes") return '<span class="vd-state ok">подтверждён</span>';
  const attrs = `data-kind="${escapeHtml(ch.kind)}" data-value="${escapeHtml(ch.value)}" data-person="${escapeHtml(personName || "")}"`;
  return `<span class="vd">
      <button class="vd-btn vd-yes" ${attrs} data-verdict="yes" title="Это тот человек — поднять до подтверждённого">тот</button>
      <button class="vd-btn vd-no" ${attrs} data-verdict="no" title="Не тот — больше не показывать">не тот</button>
    </span>`;
}

async function markVerdict(button) {
  const { kind, value, person, verdict } = button.dataset;
  button.disabled = true;
  try {
    await api("/api/verdicts", {
      method: "POST",
      body: JSON.stringify({
        kind,
        value,
        verdict,
        person_name: person || "",
        company: $("dName").textContent || "",
        company_id: state.currentCompanyId,
      }),
    });
    state.verdicts[verdictKey(kind, value)] = verdict;
    if (verdict === "no") {
      button.closest(".ch-row, .ch-item")?.remove();
    }
    // Пересобираем и карточку, и список: решение меняет силу канала, а от нее
    // зависит потенциал компании. Оставить строку в списке с прежним цветом
    // значит показать две разные оценки одного и того же лида.
    await openLead(state.currentCompanyId);
    if (state.runId) await loadLeads(state.runId);
    await refreshStats();
    await loadVerdicts();
  } catch (e) {
    button.disabled = false;
    alert("Не удалось сохранить решение: " + e.message);
  }
}

/* Счётчик «размечено вручную» считается по базе, поэтому после каждого
   решения его надо перечитать: иначе цифра отстаёт от того, что видно
   в карточке, и доверия к ней нет. */
async function refreshStats() {
  if (!state.runId) return;
  try {
    const data = await api(`/api/runs/${state.runId}`);
    if (data.run) renderRun(data.run, data.stats);
  } catch (e) {
    /* счётчик не важнее самого решения — оставляем прежний */
  }
}

async function loadLeads(runId) {
  state.leads = await api(`/api/runs/${runId}/leads`);
  // Признак закупок известен только по строкам: в самом прогоне источника нет.
  // Запоминаем и перерисовываем верхнюю часть, иначе карточки статистики
  // останутся от общего шаблона.
  const tender = state.leads.some((lead) => (lead.strength || "") === "tender");
  if ($("query")) {
    $("query").placeholder = tender
      ? "Ниша: клининг, мебель, охрана"
      : "Кого ищем — роль, функция, боль";
  }
  if (tender) {
    const base = $("baseInfo");
    if (base) base.classList.add("hidden");
  }
  if (tender !== state.isTender) {
    state.isTender = tender;
    // Форма сбора должна показывать то, что реально открыто на экране. Иначе
    // вверху стоит «Москва», а в таблице заказчики из 43 регионов, и это
    // выглядит как сломанный фильтр.
    if (tender) setSource("tenders");
    else applySourceToForm(false);
    if (state.lastRun) renderRun(state.lastRun, state.lastStats);
    if (tender) {
      const box = $("precision");
      if (box) {
        box.classList.add("hidden");
        box.innerHTML = "";
      }
    }
  }
  renderTable();
}

/* Счётчики под закупки: что реально есть в извещениях. */
function tenderStats(stats) {
  const leads = state.leads || [];
  const count = (test) => leads.filter(test).length;
  const withEmail = count((lead) => (lead.notice || {}).email);
  const withPhone = count((lead) => (lead.notice || {}).phone);
  const withBoth = count((lead) => (lead.notice || {}).email && (lead.notice || {}).phone);
  const niches = new Set(leads.map((lead) => (lead.notice || {}).niche).filter(Boolean));
  const total = fmt(stats.companies);
  const part = (value) => `${fmt(value)}<small> / ${total}</small>`;
  return [
    ["Заказчиков в прогоне", total],
    ["С ФИО", part(stats.people)],
    ["С почтой", leads.length ? part(withEmail) : "…"],
    ["С телефоном", leads.length ? part(withPhone) : "…"],
    ["Почта и телефон", leads.length ? part(withBoth) : "…"],
    ["Ниш в прогоне", leads.length ? fmt(niches.size) : "…"],
    ["Канал ЛПР ✓", fmt(stats.channels_confirmed)],
    ["ЛПР с личным каналом", fmt(stats.confirmed_leads)],
  ];
}

/* ---------------- отрисовка ---------------- */

function renderRun(run, stats) {
  state.lastRun = run;
  state.lastStats = stats;
  const when = (run.created_at || "").replace("T", " ");
  // Пустой запрос это не «ничего», а «все ниши»: у закупок так и собирают.
  const scope = run.query || "все ниши";
  $("runLabel").textContent = ["прогон #" + run.id, scope, when].filter(Boolean).join(" · ");

  // Показываем в строке поиска то, по чему собран этот прогон. Без этого поле
  // оставалось с текстом по умолчанию, а в таблице лежала выдача другого
  // прогона: человек читал «руководитель отдела продаж» и видел закупки.
  // Синхронизация только при первом показе, чтобы не затирать ввод.
  if (!state.querySynced) {
    state.querySynced = true;
    if ($("query")) $("query").value = run.query || "";
  }

  // Закупки считаются по-другому. «С доменом 0 из 96» и «юрлицо по ИНН 0 из
  // 96» для заказчиков из извещений читаются как провал, хотя домена у них нет
  // по природе. Зато есть почта, телефон и ниша, и именно они тут важны.
  const tender = !!state.isTender;
  const tenderCells = tender ? tenderStats(stats) : null;

  const cells = tenderCells || [
    ["Компаний с сигналом", fmt(stats.companies)],
    ["С доменом", `${fmt(stats.with_domain)}<small> / ${fmt(stats.companies)}</small>`],
    ["Юрлицо по ИНН", `${fmt(stats.entity_confirmed)}<small> / ${fmt(stats.companies)}</small>`],
    ["Найдено людей", fmt(stats.people)],
    // Это score выше порога, а не чья-то проверка. Раньше клетка называлась
    // «ЛПР подтверждён», и цифра читалась как результат проверки, хотя за ней
    // стоит только формула. Подтверждает человек, и это видно в «Размечено
    // вручную».
    ["ЛПР с личным каналом", fmt(stats.confirmed_leads)],
    ["Канал ЛПР ✓", fmt(stats.channels_confirmed)],
    ["Канал ЛПР ≈", fmt(stats.channels_probable)],
    ["Контакты компании", `${fmt(stats.company_tg)}<small> tg · ${fmt(stats.company_mail)} mail · ${fmt(stats.company_social)} соц</small>`],
    // Телефон отдельной клеткой: это главный контакт, и он не должен тонуть
    // в строке про почту и соцсети.
    [
      "С телефоном",
      `${fmt(stats.company_phone || 0)}<small> / ${fmt(stats.companies)}</small>`,
    ],
    ["Канал-гипотеза", fmt(stats.channels_guessed)],
    [
      "Размечено вручную",
      stats.marked_yes || stats.marked_no
        ? `${fmt(stats.marked_yes)}<small> тот · ${fmt(stats.marked_no)} не тот</small>`
        : "<small>пока ничего</small>",
    ],
  ];
  $("stats").innerHTML = cells
    .map(
      ([label, value]) => `
      <div class="stat">
        <div class="label">${label}</div>
        <div class="value">${value}</div>
      </div>`
    )
    .join("");
}

function renderEmpty(title, text) {
  $("empty").classList.remove("hidden");
  $("empty").innerHTML = `<h2>${title}</h2><p>${text}</p>`;
  $("leadsTable").classList.add("hidden");
  $("stats").innerHTML = "";
  const filters = $("filters");
  if (filters) filters.classList.add("hidden");
}

function channelCell(lead) {
  // Телефон отдельной строкой сверху: это первое, что нужно продавцу, и
  // единственное, без чего лид не работает. Раньше номер жил только в
  // карточке, и в списке его не было видно вообще.
  const phone = lead.phone
    ? `<div class="ch-phone">
         <a href="tel:${escapeHtml(lead.phone)}">${escapeHtml(
           lead.phone_pretty || lead.phone
         )}</a>
         <span class="ch-owner">${lead.phone_owner === "личный" ? "личный" : "компании"}</span>
       </div>`
    : `<div class="ch-phone is-missing" title="${escapeHtml(
        lead.egrul_note || "номер не опубликован ни на сайте, ни в карточке компании"
      )}">телефона нет</div>`;

  const extra = [];
  if (lead.company_tg) extra.push(`tg: @${escapeHtml(lead.company_tg)}`);
  if (lead.company_mail) extra.push(escapeHtml(lead.company_mail));
  if (lead.company_social) extra.push(`${escapeHtml(lead.company_social_kind || "")}: ${escapeHtml(lead.company_social)}`);
  const company = extra.length
    ? `<div class="channel-sub">компания: ${extra.join(" · ")}</div>`
    : "";

  let other = "";
  if (lead.channels_valid > 0) {
    other = `<span class="channel ok">${escapeHtml(lead.best_value || "")}</span>`;
  } else if (lead.channels_guess > 0) {
    other = `<span class="channel guess">${escapeHtml(lead.best_value || "")}</span>`;
  } else if (!lead.channels_total && !lead.phone) {
    // Почта и телеграм компании уже стоят строкой выше, повторять их здесь
    // незачем: один контакт должен занимать одну строку.
    other = `<span class="channel none">не найден</span>`;
  } else if (lead.channels_total) {
    other = `<span class="channel none">не прошёл проверку</span>`;
  }
  return `${phone}${other}${company}`;
}

/* ---------------- потенциал и фильтры ---------------- */

function tierOf(lead) {
  return TIER_META[lead.tier] ? lead.tier : "empty";
}

function countersOf(lead) {
  return lead.counters || {};
}

function hasKind(lead, kind) {
  const kinds = countersOf(lead).kinds || [];
  if (kinds.includes(kind)) return true;
  // Запасной путь для строк, собранных не через classify (старые прогоны).
  if (kind === "telegram") return Boolean(lead.company_tg || lead.best_kind === "telegram");
  if (kind === "email") return Boolean(lead.company_mail || lead.best_kind === "email");
  if (kind === "phone") {
    return Boolean(lead.phone_ready || lead.company_phone || lead.best_kind === "phone");
  }
  return false;
}

function regionOf(lead) {
  if (lead.notice && lead.notice.region) return lead.notice.region;
  return "";
}

function cityOf(lead) {
  if (lead.notice && lead.notice.city) return lead.notice.city;
  return "";
}

// Поиск по строке таблицы: компания, ФИО, должность, ниша, город, регион, ИНН.
// Клиент ищет «клининг Казань» и ждет ответа, а не пустой экран.
function matchesText(lead, needle) {
  if (!needle) return true;
  const parts = [
    lead.name,
    lead.person,
    lead.role,
    lead.inn,
    lead.legal_name,
    regionOf(lead),
    cityOf(lead),
    lead.notice ? lead.notice.niche : "",
    lead.notice ? lead.notice.subject : "",
    lead.notice ? lead.notice.customer_inn : "",
  ];
  return parts.filter(Boolean).join(" ").toLowerCase().includes(needle);
}

function visibleLeads() {
  const f = state.filters;
  const needle = (f.text || "").trim().toLowerCase();
  const rows = state.leads.filter((lead) => {
    if (f.tier !== "all" && tierOf(lead) !== f.tier) return false;
    if (f.confirmed && !countersOf(lead).personal_verified) return false;
    if (f.multi && (countersOf(lead).channel_kinds || 0) < 2) return false;
    if (f.kind !== "all" && !hasKind(lead, f.kind)) return false;
    if (f.region !== "all" && regionOf(lead) !== f.region) return false;
    if (!matchesText(lead, needle)) return false;
    return true;
  });
  // Сортировка по температуре, внутри — по приоритету. Это и есть
  // «выстроить приоритет», о котором просил клиент: список начинается
  // с тех, кому писать сегодня.
  rows.sort((a, b) => {
    const ta = TIER_ORDER.indexOf(tierOf(a));
    const tb = TIER_ORDER.indexOf(tierOf(b));
    if (ta !== tb) return ta - tb;
    // Внутри группы первыми идут те, кому можно позвонить. Лид без телефона
    // продавцу бесполезен, сколько бы каналов рядом ни нашлось.
    const pa = a.phone ? 1 : 0;
    const pb = b.phone ? 1 : 0;
    if (pa !== pb) return pb - pa;
    return (b.priority || 0) - (a.priority || 0);
  });
  return rows;
}

function renderFilters() {
  const box = $("filters");
  if (!box) return;
  if (!state.leads.length) {
    box.classList.add("hidden");
    return;
  }
  // Полосу перестраиваем только при смене набора строк. Иначе ввод в поле
  // поиска пересоздавал его на каждой букве, и курсор терялся.
  const key = `${(state.run && state.run.id) || state.runId}|${state.leads.length}`;
  if (state.filtersKey === key && box.querySelector("#fTotal")) {
    // Кнопки перерисовывать не надо, а подсветку активного выбора надо:
    // без этого клик по «Горячие» не виден до перезагрузки страницы.
    for (const button of box.querySelectorAll("[data-tier]")) {
      button.classList.toggle("active", state.filters.tier === button.dataset.tier);
    }
    for (const button of box.querySelectorAll("[data-kind]")) {
      button.classList.toggle("active", state.filters.kind === button.dataset.kind);
    }
    for (const button of box.querySelectorAll("[data-toggle]")) {
      button.classList.toggle("active", Boolean(state.filters[button.dataset.toggle]));
    }
    return;
  }
  state.filtersKey = key;
  const counts = { all: state.leads.length, hot: 0, warm: 0, cold: 0, empty: 0 };
  for (const lead of state.leads) counts[tierOf(lead)] += 1;

  const tierButton = (key, label) => `
    <button class="f-btn tier-btn tier-${key} ${state.filters.tier === key ? "active" : ""}"
            data-tier="${key}" title="${escapeHtml((TIER_META[key] || {}).hint || "")}">
      ${label}<span class="f-count">${counts[key] || 0}</span>
    </button>`;

  const kindButton = (key, label) => `
    <button class="f-btn ${state.filters.kind === key ? "active" : ""}"
            data-kind="${key}">${label}</button>`;

  const toggle = (key, label, title) => `
    <button class="f-btn toggle ${state.filters[key] ? "active" : ""}"
            data-toggle="${key}" title="${escapeHtml(title)}">${label}</button>`;

  // Регионы берем из самих строк: в закупках регион разобран из адреса
  // заказчика, и показывать список субъектов, которых в базе нет, незачем.
  const regions = [...new Set(state.leads.map(regionOf).filter(Boolean))].sort((a, b) =>
    a.localeCompare(b, "ru")
  );
  const regionSelect = regions.length
    ? `<select id="fRegion" class="f-select" title="Регион заказчика из адреса в извещении">
         <option value="all">Все регионы</option>
         ${regions
           .map(
             (r) =>
               `<option value="${escapeHtml(r)}" ${
                 state.filters.region === r ? "selected" : ""
               }>${escapeHtml(r)}</option>`
           )
           .join("")}
       </select>`
    : "";

  box.innerHTML = `
    <div class="f-group">
      ${tierButton("all", "Все")}
      ${tierButton("hot", "Горячие")}
      ${tierButton("warm", "Тёплые")}
      ${tierButton("cold", "Холодные")}
    </div>
    <div class="f-sep"></div>
    <div class="f-group">
      ${kindButton("all", "Любой канал")}
      ${kindButton("phone", "Телефон")}
      ${kindButton("email", "Email")}
      ${kindButton("telegram", "Telegram")}
    </div>
    <div class="f-sep"></div>
    <div class="f-group">
      <input type="search" id="fText" class="f-search" value="${escapeHtml(state.filters.text)}"
             placeholder="Компания, ФИО, ниша, город" autocomplete="off">
      ${regionSelect}
    </div>
    <div class="f-sep"></div>
    <div class="f-group">
      ${toggle("confirmed", "Только подтверждённые", "Скрыть строки без подтверждённого личного канала")}
      ${toggle("multi", "Несколько каналов", "Только те, до кого больше одного способа добраться")}
    </div>
    <div class="f-total" id="fTotal"></div>`;

  box.classList.remove("hidden");

  const textInput = $("fText");
  if (textInput) {
    textInput.addEventListener("input", () => {
      state.filters.text = textInput.value;
      renderTable();
    });
  }
  const regionBox = $("fRegion");
  if (regionBox) {
    regionBox.addEventListener("change", () => {
      state.filters.region = regionBox.value;
      renderTable();
    });
  }

  for (const button of box.querySelectorAll("[data-tier]")) {
    button.addEventListener("click", () => {
      state.filters.tier = button.dataset.tier;
      renderTable();
    });
  }
  for (const button of box.querySelectorAll("[data-kind]")) {
    button.addEventListener("click", () => {
      state.filters.kind = button.dataset.kind;
      renderTable();
    });
  }
  for (const button of box.querySelectorAll("[data-toggle]")) {
    button.addEventListener("click", () => {
      const key = button.dataset.toggle;
      state.filters[key] = !state.filters[key];
      renderTable();
    });
  }
}

function tierCell(lead) {
  const tier = tierOf(lead);
  const meta = TIER_META[tier];
  const priority = lead.priority || 0;
  return `
    <span class="tier tier-${tier}" title="${escapeHtml(lead.tier_hint || meta.hint)}">
      ${meta.label}
    </span>
    <div class="tier-prio" title="Приоритет: ${escapeHtml((lead.priority_reasons || []).join('; '))}">
      ${priority}
    </div>`;
}

function renderTable() {
  const body = $("leadsBody");
  if (!state.leads.length) {
    renderEmpty(
      "По этому запросу никого не нашли",
      "Попробуйте другую роль, регион Россия вместо Москвы или снизьте порог сигнала до «от weak»."
    );
    return;
  }
  $("empty").classList.add("hidden");
  $("leadsTable").classList.remove("hidden");

  renderFilters();
  const rows = visibleLeads();

  // Колонка «Найм» для закупок бессмысленна: у заказчика из извещения вакансий
  // нет, зато есть бюджет. Меняем заголовок и подпись под таблицей, чтобы
  // человек не искал, почему у всех прочерк.
  const tenderRun = state.leads.some((lead) => (lead.strength || "") === "tender");
  if ($("thHiring")) $("thHiring").textContent = tenderRun ? "Цена закупки" : "Найм";
  if ($("sourceNote")) {
    if (tenderRun) {
      $("sourceNote").textContent =
        "Источник: официальные извещения ЕИС по 44-ФЗ и 223-ФЗ. Заказчик сам публикует ответственное лицо, его почту и телефон. Найма в этих строках нет, поэтому вместо вакансий показана цена закупки.";
      $("sourceNote").classList.remove("hidden");
    } else {
      $("sourceNote").classList.add("hidden");
    }
  }

  const total = $("fTotal");
  if (total) {
    total.textContent = rows.length === state.leads.length
      ? `${rows.length} ${plural(rows.length, "компания", "компании", "компаний")}`
      : `${rows.length} из ${state.leads.length}`;
  }
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="8" class="f-none">
      Под этот фильтр не подошла ни одна компания. Это честный ответ:
      в базе нет строк с такими каналами, а не «мы их спрятали».</td></tr>`;
    return;
  }

  body.innerHTML = rows
    .map((lead) => {
      const share = lead.trigger_share;
      const strength = lead.strength || "?";
      // У компаний из списка и из закупок нет данных о найме. «0 / —» в этой
      // колонке читается как «вакансий нет», то есть как сигнал, которого не было.
      const hasHiring = strength !== "list" && strength !== "tender";
      const statusOptions = Object.entries(state.labels)
        .map(
          ([value, label]) =>
            `<option value="${value}" ${lead.status === value ? "selected" : ""}>${label}</option>`
        )
        .join("");

      return `
      <tr data-id="${lead.id}">
        <td class="tier-cell">${tierCell(lead)}</td>
        <td>
          <div class="co-name">${escapeHtml(lead.name)}${
            lead.reuse_note
              ? `<span class="tag reuse" title="${escapeHtml(lead.reuse_note)}">из базы</span>`
              : ""
          }</div>
          <div class="co-domain">${escapeHtml(
            strength === "tender" && lead.notice
              ? [
                  lead.notice.niche,
                  lead.notice.city || lead.notice.region,
                  lead.notice.customer_inn ? `ИНН ${lead.notice.customer_inn}` : "",
                ]
                  .filter(Boolean)
                  .join(" · ") || "заказчик ЕИС"
              // У компании из реестра домена нет по природе. Писать «домен не
              // найден» значит показывать нехватку вместо того, что есть:
              // ИНН это то, чем компания проверяется в сервисе ФНС.
              : lead.domain || (lead.inn ? `ИНН ${lead.inn}` : "домен не найден")
          )}</div>
        </td>
        <td><span class="chip ${strength}" title="${escapeHtml(
          strength === "tender"
            ? "заказчик из извещения ЕИС: бюджет опубликован, контакты ответственного лица открыты"
            : STRENGTH_HINT[strength] || ""
        )}">${STRENGTH_LABEL[strength] || strength}</span></td>
        <td class="num deal-cell">
          ${
            strength === "tender" && lead.notice
              ? `${moneyText(lead.notice.price)}<div class="sub">цена закупки</div>`
              : hasHiring
              ? `${fmt(lead.trigger_vacancies)} <span class="sub">/ ${fmt(lead.total_open)}</span>
                 <div class="sub">${share === null || share === undefined ? "" : pct(share)}</div>`
              : '<span class="muted" title="компании взяты из списка — данных о найме нет">—</span>'
          }
        </td>
        <td class="person-cell">
          ${lead.person ? escapeHtml(lead.person) : '<span class="muted">не найден</span>'}
          ${lead.egrul_evidence ? '<span class="tag">ЕГРЮЛ</span>' : ""}
          ${lead.arbiter_verdict
            ? `<span class="tag arbiter-tag ${lead.arbiter_verdict}">арбитр: ${lead.arbiter_verdict}</span>`
            : ""}
          <div class="co-domain">${escapeHtml(lead.role || "")}</div>
        </td>
        <td>
          ${lead.person
            ? `<div class="score-bar">
                 <div class="score-track">
                   <div class="score-fill ${scoreClass(lead.score || 0)}"
                        style="width:${Math.round((lead.score || 0) * 100)}%"></div>
                 </div>
                 <span class="num">${(lead.score || 0).toFixed(2)}</span>
               </div>`
            : '<span class="muted">—</span>'}
        </td>
        <td class="channel-cell">${channelCell(lead)}</td>
        <td>
          <select class="status-select" data-id="${lead.id}">${statusOptions}</select>
        </td>
      </tr>`;
    })
    .join("");

  body.querySelectorAll("tr").forEach((row) => {
    row.addEventListener("click", () => openLead(row.dataset.id));
  });
  body.querySelectorAll(".status-select").forEach((select) => {
    select.addEventListener("click", (e) => e.stopPropagation());
    select.addEventListener("change", async (e) => {
      e.stopPropagation();
      await api(`/api/leads/${select.dataset.id}/status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: select.value }),
      });
    });
  });
}

/* ---------------- деталь ---------------- */

/* Адреса профилей по сети. Сервер отдаёт только логин. */
const SOCIAL_URL = {
  vk: (h) => `https://vk.com/${h}`,
  github: (h) => `https://github.com/${h}`,
  habr: (h) => `https://habr.com/ru/users/${h}/`,
  linkedin: (h) => `https://www.linkedin.com/in/${h}`,
  tenchat: (h) => `https://tenchat.ru/${h}`,
  x: (h) => `https://x.com/${h}`,
  ok: (h) => `https://ok.ru/${h}`,
  dzen: (h) => `https://dzen.ru/${h}`,
};

function channelHref(ch) {
  if (ch.kind === "telegram") return `https://t.me/${encodeURIComponent(ch.value)}`;
  if (ch.kind === "email") return `mailto:${ch.value}`;
  const build = SOCIAL_URL[ch.kind];
  return build ? build(encodeURIComponent(ch.value)) : "";
}

function channelLabel(ch) {
  if (ch.kind === "telegram") return `@${ch.value}`;
  if (ch.kind === "email") return ch.value;
  return `${ch.kind}: ${ch.value}`;
}

function shortNote(channel) {
  const note = (channel.check_note || "").toLowerCase();
  // Подтверждение по тексту профиля важнее проверки существования.
  if (note.includes("названы человек и компания")) return "профиль ✓";
  if (note.includes("называет человека")) return "профиль";
  if (note.includes("человека не называет")) return "возможно, чужой";
  if (note.includes("mx есть") || note.includes("mx ок")) return "MX ок";
  if (note.includes("smtp")) return "SMTP ок";
  if (note.includes("userbot")) return "userbot";
  if (note.includes("профиль существует")) return "профиль";
  if (note.includes("недоступ") || note.includes("timeout")) return "сеть";
  if (note.includes("нет mx") || note.includes("mx не найден")) return "нет MX";
  if (note.includes("паттерн")) return "гипотеза";
  return "";
}

/* Короткая пометка для контактов компании: полный текст уходит в title. */
function shortCompanyNote(channel) {
  const note = (channel.check_note || "").toLowerCase();
  const parts = [];
  // Сомнение в принадлежности важнее остальных пометок.
  if (note.includes("не совпадает")) parts.push("проверить");
  if (note.includes("бот")) parts.push("бот");
  if (note.includes("сообщество")) parts.push("сообщество");
  else if (note.includes("упоминает компанию")) parts.push("профиль");
  else if (note.includes("каталог")) parts.push("каталог");
  else if (note.includes("профиль существует")) parts.push("проверен");
  else if (note.includes("опубликован на сайте")) parts.push("сайт");
  if (note.includes("mx есть")) parts.push("MX ок");
  if (note.includes("нет mx")) parts.push("нет MX");
  if (note.includes("не проверялось") && !parts.length) parts.push("не проверено");
  return parts.join(" · ");
}

const CHANNEL_LABEL = {
  telegram: "Telegram",
  phone: "Телефон",
  email: "Email",
  whatsapp: "WhatsApp",
  vk: "ВКонтакте",
  github: "GitHub",
  habr: "Хабр",
  tenchat: "TenChat",
  linkedin: "LinkedIn",
  x: "X",
  ok: "Одноклассники",
  dzen: "Дзен",
};

function shortUrl(url) {
  return String(url || "").replace(/^https?:\/\//, "").replace(/\/$/, "").slice(0, 46);
}

/* Блок «Контакты» — главный экран карточки.

   Порядок здесь не косметический: сначала потенциал и итог по статусам,
   потом люди с каналами, и только потом всё остальное. Клиент должен
   за один взгляд понять, есть ли к кому идти, и где догадка, а где факт. */
function contactsBlock(lead) {
  const people = lead.people || [];
  const companyChannels = lead.company_channels || [];

  if (!people.length && !companyChannels.length) {
    return `<div class="block"><h3>Контакты</h3>
      <div class="notice">Контактов нет. Обычно это значит, что сайт отдал пустой
      HTML, закрылся от бота или собран на SPA без серверного рендера.
      Компания осталась в списке, но заходить в неё пока некуда.</div></div>`;
  }

  const summary = { verified: 0, probable: 0, unverified: 0, rejected: 0 };
  for (const person of people) {
    for (const channel of person.channels) {
      summary[channel.status] = (summary[channel.status] || 0) + 1;
    }
  }
  for (const channel of companyChannels) {
    summary[channel.status] = (summary[channel.status] || 0) + 1;
  }

  const summaryLine = `
    <div class="ch-summary">
      <span class="ch-badge ok">✓ подтверждён ${summary.verified}</span>
      <span class="ch-badge guess">≈ вероятно ${summary.probable}</span>
      <span class="ch-badge bad">· не проверен ${summary.unverified}</span>
      ${summary.rejected ? `<span class="ch-badge bad">✕ отклонён ${summary.rejected}</span>` : ""}
    </div>`;

  const row = (channel, personName) => {
    const meta = STATUS_META[channel.status] || STATUS_META.unverified;
    const href = channelHref(channel);
    const label = channelLabel(channel);
    const date = (channel.last_checked_at || channel.found_at || "").slice(0, 10);
    const source = channel.source_url
      ? `<a class="ch-src" href="${escapeHtml(channel.source_url)}" target="_blank"
            rel="noopener">${escapeHtml(shortUrl(channel.source_url))}</a>`
      : "";
    const kindName = CHANNEL_LABEL[channel.kind] || channel.kind;
    const phoneKind = channel.phone_kind
      ? `<span class="ch-tag">${escapeHtml(channel.phone_kind)}</span>`
      : "";
    const body = href
      ? `<a class="ch-val" href="${escapeHtml(href)}" target="_blank"
            rel="noopener">${escapeHtml(label)}</a>`
      : `<span class="ch-val">${escapeHtml(label)}</span>`;
    return `<li class="ch-row status-${meta.cls}">
      <span class="ch-mark">${meta.mark}</span>
      <span class="ch-kind">${escapeHtml(kindName)}</span>
      ${body}${phoneKind}
      <span class="ch-status">${meta.label}</span>
      <div class="ch-why">${escapeHtml(channel.reason || "")}${
        date ? ` · проверено ${escapeHtml(date)}` : ""
      }${source ? ` · источник: ${source}` : ""}</div>
      ${verdictControls(channel, personName || "")}
    </li>`;
  };

  const personBlock = (person) => {
    const real = (person.channels || []).filter(
      (c) => !c.guessed && c.status !== "rejected"
    );
    const guessed = (person.channels || []).filter((c) => c.guessed);
    const rejected = (person.channels || []).filter((c) => c.status === "rejected");

    const guessedBlock = guessed.length
      ? `<details class="ch-guess">
          <summary>${guessed.length} ${plural(guessed.length, "вариант", "варианта", "вариантов")}
            адреса по шаблону</summary>
          <div class="ch-guess-note">Домен принимает почту, но существует ли
            конкретный ящик и принадлежит ли он этому человеку — не проверено.
            Это гипотеза, а не найденный контакт.</div>
          <ul class="ch-list">${guessed.map((c) => row(c, person.full_name)).join("")}</ul>
        </details>`
      : "";

    const rejectedBlock = rejected.length
      ? `<div class="ch-rejected">проверка отклонила: ${
          rejected.map((c) => escapeHtml(channelLabel(c))).join(", ")
        }</div>`
      : "";

    return `<div class="person-card">
      <div class="person-top">
        <span class="person-name">${escapeHtml(person.full_name)}</span>
        <span class="num">${(person.score || 0).toFixed(2)}</span>
      </div>
      <div class="person-role">${escapeHtml(person.role || "роль не определена")}${
        person.role_class === "decision_maker" ? ' · <span class="tag">ЛПР</span>' : ""
      }</div>
      ${
        real.length
          ? `<ul class="ch-list">${real.map((c) => row(c, person.full_name)).join("")}</ul>`
          : `<div class="person-role muted">Личных каналов не найдено.</div>`
      }
      ${guessedBlock}${rejectedBlock}
    </div>`;
  };

  const companyBlock = companyChannels.length
    ? `<div class="person-card company-card">
        <div class="person-top">
          <span class="person-name">Контакты компании</span>
          <span class="muted">не личный контакт ЛПР</span>
        </div>
        <div class="person-role">Опубликованы самой компанией. Годятся как вход
          в диалог, когда личного канала нет.</div>
        <ul class="ch-list">${companyChannels.map((c) => row(c, "")).join("")}</ul>
      </div>`
    : "";

  // Телефон отдельной строкой над всем остальным. Это не «еще один канал»:
  // без номера лид не продается, и клиент должен увидеть номер и его
  // принадлежность сразу, а не искать в списке каналов.
  const phoneOwner = lead.phone_owner || "";
  // У заказчика из извещения номер не «личный» в бытовом смысле: его
  // публикует сам заказчик как контакт ответственного лица. Называть его
  // личным значит обещать больше, чем есть.
  const tenderPhone = !!(lead.notice && lead.notice.reg_number);
  const phoneLabel = tenderPhone
    ? "телефон из извещения"
    : phoneOwner === "личный"
    ? "личный номер"
    : "номер компании";
  const phoneLine = lead.phone
    ? `<div class="phone-line${phoneOwner === "личный" && !tenderPhone ? " is-personal" : ""}">
        <span class="phone-cap">Телефон</span>
        <a class="phone-num" href="tel:${escapeHtml(lead.phone)}">${escapeHtml(
          lead.phone_pretty || lead.phone
        )}</a>
        <span class="phone-owner">${phoneLabel}</span>
      </div>`
    : `<div class="phone-line is-missing">
        <span class="phone-cap">Телефон</span>
        <span class="phone-num">нет</span>
        <span class="phone-owner">сначала добрать номер, иначе лид не готов</span>
      </div>`;

  return `<div class="block contacts-block">
    <h3>Контакты</h3>
    ${phoneLine}
    ${summaryLine}
    <div class="ch-legend">
      <span><b>✓ подтверждён</b> — проверка вернула «да»</span>
      <span><b>≈ вероятно</b> — совпало имя или домен принимает почту</span>
      <span><b>· не проверен</b> — нашли, но проверить нечем</span>
    </div>
    ${people.map(personBlock).join("")}
    ${companyBlock}
  </div>`;
}

async function openLead(companyId) {
  const lead = await api(`/api/leads/${companyId}`);
  $("dName").textContent = lead.name;
  $("dDomain").textContent =
    lead.notice && lead.notice.reg_number
      ? [lead.notice.niche, lead.notice.customer_inn ? `ИНН ${lead.notice.customer_inn}` : "заказчик ЕИС"]
          .filter(Boolean)
          .join(" · ")
      : lead.domain || "домен не найден";

  const parts = [];

  // Первое, что видит клиент. Не название компании и не score, а ответ на
  // вопрос «стоит ли сюда идти и почему именно столько».
  const tier = tierOf(lead);
  const tierMeta = TIER_META[tier];
  const reasons = (lead.priority_reasons || [])
    .map((r) => `<li>${escapeHtml(r)}</li>`)
    .join("");
  parts.push(`
    <div class="tier-banner tier-${tier}">
      <div class="tier-banner-main">
        <span class="tier-banner-label">${tierMeta.label}</span>
        <span class="tier-banner-prio" title="Приоритет 0–100: чем выше, тем раньше звонить">
          приоритет ${lead.priority || 0}
        </span>
      </div>
      <div class="tier-banner-hint">${escapeHtml(lead.tier_hint || tierMeta.hint)}</div>
      ${reasons ? `<ul class="tier-banner-reasons">${reasons}</ul>` : ""}
    </div>`);

  // Контакты сразу под плашкой: клиент пришёл за ними, а не за сигналом найма.
  parts.push(contactsBlock(lead));


  // Карточка из базы — это не «свежий сбор». Если не сказать этого прямо,
  // клиент считает, что контакты проверены только что.
  if (lead.reuse_note) {
    parts.push(`
      <div class="block reuse-block">
        <h3>Источник карточки</h3>
        <div class="reuse-text">${escapeHtml(lead.reuse_note)}</div>
        <div class="sub">Сайт и Telegram повторно не опрашивались — контакты взяты из базы.</div>
      </div>`);
  }

  if (lead.arbiter) {
    const a = lead.arbiter;
    const cls = a.verdict === "yes" ? "ok" : a.verdict === "no" ? "bad" : "guess";
    const label = a.verdict === "yes" ? "писать можно" : a.verdict === "no" ? "не лид" : "нужна проверка";
    const cites = (a.citations || [])
      .map((u) => `<a href="${u}" target="_blank" rel="noopener">${escapeHtml(u)}</a>`)
      .join("");
    parts.push(`
      <div class="block arbiter ${cls}">
        <h3>Арбитр <span class="arbiter-verdict ${cls}">${label}</span>
          <span class="arbiter-conf">${(a.confidence || 0).toFixed(2)}</span></h3>
        <div class="arbiter-person">${escapeHtml(a.chosen_person || "человек не выбран")}</div>
        <p class="arbiter-text">${escapeHtml(a.reasoning || "")}</p>
        ${a.next_step ? `<div class="arbiter-step">Дальше: ${escapeHtml(a.next_step)}</div>` : ""}
        ${cites ? `<div class="arbiter-cites">${cites}</div>` : ""}
        <div class="arbiter-model">модель: ${escapeHtml(a.model || "—")}</div>
      </div>`);
  }

  const notice = lead.notice && lead.notice.reg_number ? lead.notice : null;
  if (notice) {
    // Заказчик из извещения: сигнала найма у него нет и быть не может, зато
    // есть официальная публикация с бюджетом и названным человеком. Показывать
    // здесь «0 вакансий» значит отвечать на вопрос, который никто не задавал.
    const law = notice.law === "44" ? "44-ФЗ" : "223-ФЗ";
    const who = notice.contact_person || lead.person || "";
    parts.push(`
      <div class="block">
        <h3>Откуда этот лид</h3>
        <dl class="kv">
          <dt>Источник</dt><dd>извещение ЕИС, ${law}</dd>
          <dt>Номер</dt><dd>${escapeHtml(notice.reg_number)}</dd>
          <dt>Ниша сбора</dt><dd>${escapeHtml(notice.niche || "—")}</dd>
          <dt>Регион</dt><dd>${escapeHtml(notice.region || "не разобран")}</dd>
          <dt>Город</dt><dd>${escapeHtml(notice.city || "—")}</dd>
          <dt>ИНН заказчика</dt><dd>${escapeHtml(notice.customer_inn || "в извещении не указан")}</dd>
          <dt>Предмет</dt><dd>${escapeHtml(notice.subject || "—")}</dd>
          <dt>Цена закупки</dt><dd>${moneyText(notice.price)}</dd>
          <dt>Срок подачи</dt><dd>${escapeHtml(notice.deadline || "—")}</dd>
        </dl>
        <div class="notice" style="margin-top:10px">
          Заказчик сам опубликовал ответственное лицо, его почту и телефон в
          извещении. Это официальная публикация на zakupki.gov.ru, а не догадка
          по шаблону адреса.
        </div>
        ${notice.url ? `<div style="margin-top:8px;font-size:13px"><a href="${notice.url}" target="_blank" rel="noopener">открыть извещение на zakupki.gov.ru</a></div>` : ""}
      </div>`);

    parts.push(`
      <div class="block">
        <h3>Кому звонить</h3>
        <dl class="kv">
          <dt>Человек</dt><dd>${escapeHtml(who || "не указан")}</dd>
          <dt>Роль</dt><dd>${escapeHtml(lead.role || "ответственное лицо по закупке")}</dd>
          <dt>Почта</dt><dd>${notice.email ? `<a href="mailto:${escapeHtml(notice.email)}">${escapeHtml(notice.email)}</a>` : "—"}</dd>
          <dt>Телефон</dt><dd>${notice.phone ? prettyPhone(notice.phone) : "—"}</dd>
        </dl>
        <div class="notice" style="margin-top:10px">
          Повод для первого касания: закупка №${escapeHtml(notice.reg_number)}${
            notice.deadline ? `, срок подачи ${escapeHtml(notice.deadline)}` : ""
          }. Начинать разговор с предмета закупки, а не с презентации продукта.
        </div>
      </div>`);
  } else {
  parts.push(`
    <div class="block">
      <h3>Сигнал найма</h3>
      <dl class="kv">
        <dt>Сила сигнала</dt><dd><span class="chip ${lead.strength}">${STRENGTH_LABEL[lead.strength] || lead.strength}</span></dd>
        <dt>Триггерных ролей</dt><dd>${fmt(lead.trigger_vacancies)}</dd>
        <dt>Всего открытых</dt><dd>${fmt(lead.total_open)}</dd>
        <dt>Доля</dt><dd>${pct(lead.trigger_share)}</dd>
        <dt>Отрасль</dt><dd>${escapeHtml(lead.industry || "—")}</dd>
        <dt>Размер</dt><dd>${escapeHtml(lead.size || "—")}</dd>
        <dt>Рейтинг hh</dt><dd>${lead.rating ? `${lead.rating} (${lead.rating_count} отзывов)` : "—"}</dd>
      </dl>
    </div>`);
  }

  const links = [];
  if (lead.vacancy_url) {
    links.push(
      `<a href="${lead.vacancy_url}" target="_blank" rel="noopener">${
        notice ? "извещение на zakupki.gov.ru" : "вакансия-триггер"
      }</a>`
    );
  }
  if (lead.site_url) links.push(`<a href="${lead.site_url}" target="_blank" rel="noopener">страница работодателя</a>`);
  if (lead.domain) links.push(`<a href="https://${lead.domain}" target="_blank" rel="noopener">${escapeHtml(lead.domain)}</a>`);
  // Прямой карточки юрлица по ИНН не существует: `https://dadata.ru/<ИНН>`
  // отдавал 404, и ссылка «карточка ЕГРЮЛ» вела в пустоту. Ведем в сервис ФНС,
  // ИНН для поиска показан рядом в блоке «Юридическое лицо».
  if (lead.inn) links.push(`<a href="https://egrul.nalog.ru/index.html" target="_blank" rel="noopener">проверить ИНН в ФНС</a>`);
  if (links.length) {
    parts.push(`<div class="block"><h3>Ссылки</h3><div style="font-size:13px;display:flex;gap:14px;flex-wrap:wrap">${links.join("")}</div></div>`);
  }

  if (!notice && (lead.inn || lead.egrul_note)) {
    const statusClass = lead.legal_status === "ACTIVE" ? "ok-text" : "warn-text";
    // ЕГРЮЛ отдает статус кодом, человеку нужен русский текст.
    const statusText = {
      ACTIVE: "действующая",
      LIQUIDATING: "в ликвидации",
      LIQUIDATED: "ликвидирована",
      BANKRUPT: "банкротство",
      REORGANIZING: "реорганизация",
    }[lead.legal_status] || (lead.legal_status || "—").toLowerCase();
    parts.push(`
      <div class="block">
        <h3>Юридическое лицо</h3>
        <dl class="kv">
          <dt>ИНН${lead.entity_confirmed ? "" : " (по названию)"}</dt><dd>${escapeHtml(lead.inn || "не найден")}</dd>
          <dt>Название</dt><dd>${escapeHtml(lead.legal_name || "—")}</dd>
          <dt>Статус</dt><dd><span class="${statusClass}">${escapeHtml(statusText)}</span></dd>
          <dt>Директор</dt><dd>${escapeHtml(lead.director_name || "—")}${lead.director_post ? ` · ${escapeHtml(lead.director_post.toLowerCase())}` : ""}</dd>
          <dt>Подтверждение</dt><dd>${lead.entity_confirmed ? "по ИНН" : "не подтверждено"}</dd>
          ${lead.address ? `<dt>Адрес</dt><dd>${escapeHtml(lead.address)}</dd>` : ""}
        </dl>
        ${lead.egrul_note ? `<div class="notice" style="margin-top:10px">${escapeHtml(lead.egrul_note)}</div>` : ""}
      </div>`);
  }

  if (!notice && (!lead.profile_ok || !lead.domain)) {
    parts.push(`<div class="block"><div class="notice">Профиль работодателя не разобрался или домен не указан — пайплайн не смог перейти к поиску людей. Компания осталась в списке как сигнал, но без контактов.</div></div>`);
  }

  const firstPerson = lead.people[0];
  if (firstPerson && firstPerson.evidence.length) {
    const items = firstPerson.evidence.map(evidenceItem).join("");
    parts.push(`<div class="block"><h3>Доказательства</h3><ul class="ev-list">${items}</ul></div>`);
  }

  if (firstPerson && firstPerson.reasons) {
    const items = firstPerson.reasons
      .split("; ")
      .filter(Boolean)
      .map((r) => `<li>${escapeHtml(r)}</li>`)
      .join("");
    parts.push(`<div class="block"><h3>Почему такой score</h3><ul class="reasons">${items}</ul></div>`);
  }

  state.currentCompanyId = companyId;
  $("dBody").innerHTML = parts.join("");
  for (const button of $("dBody").querySelectorAll(".vd-btn")) {
    button.addEventListener("click", () => markVerdict(button));
  }
  $("drawer").classList.add("open");
  $("overlay").classList.add("open");
}

function closeDrawer() {
  $("drawer").classList.remove("open");
  $("overlay").classList.remove("open");
}

/* ---------------- запуск ---------------- */

async function startRun(event, mode = "auto") {
  event.preventDefault();
  const btn = $("runBtn");
  const baseBtn = $("baseBtn");
  btn.disabled = true;
  if (baseBtn) baseBtn.disabled = true;

  const payload = {
    query: $("query").value.trim(),
    area: $("area").value,
    region: $("region") ? $("region").value : "",
    city: $("city") ? $("city").value : "",
    pages: Number($("pages").value),
    min_strength: $("strength").value,
    limit: Number($("limit").value),
    mode,
    source: state.source || ($("source") ? $("source").value : ""),
  };
  // Для закупок пустой запрос допустим: это «все ниши».
  const needQuery = payload.source !== "tenders";
  if (needQuery && payload.query.length < 2) {
    btn.disabled = false;
    if (baseBtn) baseBtn.disabled = false;
    return;
  }

  $("progress").classList.remove("hidden");
  $("progressText").textContent =
    mode === "base" ? "Беру из базы, внешние API не трогаю…" : "Создаю прогон…";
  $("leadsTable").classList.add("hidden");
  $("empty").classList.add("hidden");

  try {
    const { run_id } = await api("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.runId = run_id;
    startPolling(run_id);
  } catch (e) {
    $("progressText").textContent = `Ошибка запуска: ${e.message}`;
    btn.disabled = false;
  }
}

// Сколько раз опрашивать прогон, прежде чем сдаться. 1,5 секунды на тик,
// то есть 20 минут: нормальный прогон на 50 компаний укладывается в минуту,
// а зависший иначе крутил бы счетчик вечно.
const MAX_POLL_TICKS = 800;

function startPolling(runId) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  $("progress").classList.remove("hidden");
  $("runBtn").disabled = true;
  if ($("baseBtn")) $("baseBtn").disabled = true;
  let ticks = 0;

  const stop = () => {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
    $("runBtn").disabled = false;
    if ($("baseBtn")) $("baseBtn").disabled = false;
  };

  const tick = async () => {
    try {
      const data = await api(`/api/runs/${runId}`);
      renderRun(data.run, data.stats);
      $("progressText").textContent = data.run.note || "Работаю…";

      if (data.run.status === "running") {
        ticks += 1;
        if (ticks >= MAX_POLL_TICKS) {
          stop();
          $("progressText").textContent =
            "Прогон не отвечает больше 20 минут. Показываю последнее состояние, "
            + "сбор остановлен. Запустите заново или откройте базу.";
          return;
        }
        return;
      }

      stop();
      $("progress").classList.add("hidden");

      if (data.run.status === "error") {
        renderEmpty("Сбор не удался", escapeHtml(data.run.note || "неизвестная ошибка"));
        return;
      }
      await loadLeads(runId);
      await loadBaseInfo();
    } catch (e) {
      stop();
      $("progressText").textContent = `Ошибка: ${e.message}`;
    }
  };

  tick();
  state.pollTimer = setInterval(tick, 1500);
}

/* ---------------- утилиты ---------------- */

// Цена закупки: в извещении это рубли с копейками, в карточке нужен порядок.
// «17 360 000,04» на экране читается как шум, «17,4 млн руб.» как факт.
function moneyText(value) {
  const number = Number(value);
  if (!value || Number.isNaN(number) || number <= 0) return "не указана";
  if (number >= 1000000) return `${(number / 1000000).toFixed(1).replace(".", ",")} млн руб.`;
  if (number >= 1000) return `${Math.round(number / 1000)} тыс. руб.`;
  return `${Math.round(number)} руб.`;
}

// Номер из извещения приходит цифрами подряд: 7 495 9886868 1085.
// Читаемый вид нужен, чтобы человек видел, куда звонить, а не строку цифр.
function prettyPhone(raw) {
  const digits = String(raw || "").replace(/\D/g, "");
  if (digits.length === 11 && (digits[0] === "7" || digits[0] === "8")) {
    return `+7 ${digits.slice(1, 4)} ${digits.slice(4, 7)}-${digits.slice(7, 9)}-${digits.slice(9, 11)}`;
  }
  if (digits.length === 10) {
    return `+7 ${digits.slice(0, 3)} ${digits.slice(3, 6)}-${digits.slice(6, 8)}-${digits.slice(8, 10)}`;
  }
  return raw || "—";
}

function plural(n, one, few, many) {
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return few;
  return many;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

$("searchForm").addEventListener("submit", startRun);

/* Ползунок «Сколько компаний».

   Раньше объём задавался только списком в блоке «Дополнительно», а он
   свернут и по умолчанию стоял 200. Человек нажимал «Найти» и ждал сбор на
   200 компаний, не понимая, почему это 20 минут. Ползунок виден сразу, а
   список в «Дополнительно» остается зеркалом: он пишет туда же, откуда
   читает форма. */
const COUNT_STEPS = [10, 20, 50, 70, 100];

function syncCount(source) {
  const range = $("countRange");
  const output = $("countValue");
  const limit = $("limit");
  if (!range || !output || !limit) return;
  if (source === "limit") {
    // Значение пришло из списка в «Дополнительно»: ставим ползунок на
    // ближайшую ступень, а если такого числа там нет (200), оставляем
    // список как есть и честно пишем это в подписи.
    const index = COUNT_STEPS.indexOf(Number(limit.value));
    if (index >= 0) {
      range.value = String(index);
      output.textContent = String(COUNT_STEPS[index]);
    } else {
      output.textContent = limit.value;
    }
    return;
  }
  const value = COUNT_STEPS[Number(range.value)] || COUNT_STEPS[0];
  limit.value = String(value);
  output.textContent = String(value);
}

const countRange = $("countRange");
if (countRange) {
  countRange.addEventListener("input", () => syncCount("range"));
  const limitSelect = $("limit");
  if (limitSelect) limitSelect.addEventListener("change", () => syncCount("limit"));
  syncCount("limit");
}

// Для закупок выбор территории значит другое: не «где искать вакансии», а
// «откуда заказчики». Поэтому при смене источника подписи меняются, иначе
// человек выбирает Москву, а получает Дагестан и не понимает почему.
/* Подсказка под полем ниши. Одна и та же строка «клининг» годится для реестра
   и для закупок, но не для вакансий: там ищут должность, а не отрасль. Без
   этой подсказки в поле писали «руководитель» и получали пустую выдачу. */
const QUERY_HINTS = {
  msp: "Пишите нишу клиента, а не должность: клининг, строительство, логистика",
  tenders: "Ниша закупки: клининг, строительство, компьютеры. Должность здесь не ищется",
  hh: "Здесь нужна должность: руководитель отдела продаж, коммерческий директор",
  list: "Ниша не нужна: компании берутся из файла data/companies.csv",
  base: "Ниша не нужна: показывается то, что уже собрано",
};

function applyQueryHint() {
  const hint = $("queryHint");
  if (!hint) return;
  const text = QUERY_HINTS[state.source] || "";
  hint.textContent = text;
  hint.classList.toggle("warn", state.source === "hh");
}

function applySourceToForm(tender) {
  const area = $("area");
  if (area) {
    const msk = area.querySelector('option[value="msk"]');
    const ru = area.querySelector('option[value="ru"]');
    if (tender) {
      if (msk) msk.textContent = "Москва и область";
      if (ru) ru.textContent = "Все регионы";
      if ($("pages")) $("pages").disabled = true;
    } else {
      if (msk) msk.textContent = "Москва";
      if (ru) ru.textContent = "Россия";
      if ($("pages")) $("pages").disabled = false;
    }
  }
  // Реестр ФНС сам решает глубину по числу найденных компаний,
  // поэтому выбор «сколько страниц hh» к нему не относится.
  if (state.source === "msp" && $("pages")) $("pages").disabled = true;
  syncAreaFromRegion();
}

function setSource(value) {
  state.source = value;
  const select = $("source");
  if (select) select.value = value;
  const box = $("sourceChips");
  if (box) {
    for (const button of box.querySelectorAll("[data-source]")) {
      button.classList.toggle("active", button.dataset.source === value);
    }
  }
  applySourceToForm(value === "tenders");
  applyQueryHint();
}

$("searchForm").addEventListener("submit", startRun);

if ($("sourceChips")) {
  for (const button of $("sourceChips").querySelectorAll("[data-source]")) {
    button.addEventListener("click", () => {
      setSource(button.dataset.source);
      loadGeo();
    });
  }
}

// --- Портрет клиента -------------------------------------------------------
//
// Разбор описания продукта. Человек видит, из чего взялись отрасли и роли, и
// может поправить текст: правила читаемы, поэтому недоверие лечится правкой,
// а не повторным запуском.

function icpTags(list) {
  if (!list || !list.length) return '<span class="icp-empty">не распознано</span>';
  return list.map((item) => `<span class="icp-tag">${escapeHtml(String(item))}</span>`).join("");
}

function renderIcp(view) {
  state.icp = view;
  const out = $("icpOut");
  if (!out) return;
  const rows = [
    ["Отрасли", icpTags(view.industries)],
    ["Размер", escapeHtml(view.size_title || "любой размер")],
    ["Кому звонить", icpTags(view.roles)],
    ["Боли", icpTags(view.pains)],
    ["Поводы", icpTags(view.triggers)],
    ["Не берем", icpTags(view.stops)],
    ["Запросы", icpTags(view.queries)],
  ];
  out.innerHTML =
    `<dl>${rows.map(([key, value]) => `<dt>${key}</dt><dd>${value}</dd>`).join("")}</dl>` +
    (view.notes && view.notes.length
      ? `<div class="icp-note">${view.notes.map(escapeHtml).join("; ")}</div>`
      : "");
  out.classList.remove("hidden");
  const apply = $("icpApply");
  if (apply) apply.classList.toggle("hidden", !(view.terms && view.terms.length));
}

if ($("icpBtn")) {
  $("icpBtn").addEventListener("click", async () => {
    const text = ($("icpText") ? $("icpText").value : "").trim();
    const out = $("icpOut");
    if (!text) {
      if (out) {
        out.classList.remove("hidden");
        out.innerHTML = '<div class="icp-note">Опишите продукт: что продаете и кому.</div>';
      }
      return;
    }
    try {
      const view = await api("/api/icp", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      renderIcp(view);
    } catch (err) {
      if (out) {
        out.classList.remove("hidden");
        out.innerHTML = `<div class="icp-note">Не удалось разобрать: ${escapeHtml(String(err.message || err))}</div>`;
      }
    }
  });
}

if ($("icpApply")) {
  $("icpApply").addEventListener("click", () => {
    const term = state.icp && state.icp.terms && state.icp.terms[0];
    if (!term) return;
    // Отрасль подставляется в поиск, а источник переключается на реестр:
    // именно он ищет компании по короткому слову и отдает ИНН.
    if ($("query")) $("query").value = term;
    setSource("msp");
  });
}

if ($("collectChips")) {
  const box = $("collectChips");
  for (const input of box.querySelectorAll("[data-collect]")) {
    state.collect[input.dataset.collect] = input.checked;
    input.addEventListener("change", () => {
      state.collect[input.dataset.collect] = input.checked;
      applyCollect();
      renderTable();
    });
  }
}

if ($("region")) {
  $("region").addEventListener("change", () => {
    fillCities();
    syncAreaFromRegion();
  });
}
if ($("city")) {
  $("city").addEventListener("change", syncAreaFromRegion);
}

applyCollect();
setSource(state.source);
loadGeo();
if ($("baseBtn")) {
  // «Из базы» — не отправка формы, а отдельный режим: показать накопленное,
  // ничего не опрашивая. Поэтому event передаём вручную.
  $("baseBtn").addEventListener("click", (event) => startRun(event, "base"));
}
if ($("exportBtn")) {
  // Выгрузка идёт обычной ссылкой, а не fetch: браузер сам сохранит файл
  // и покажет прогресс, а большой CSV не нужно держать в памяти страницы.
  $("exportBtn").addEventListener("click", () => {
    const query = ($("query").value || "").trim();
    // Выгружаем ровно открытый прогон. Иначе таблица на экране и файл
    // расходятся: в таблице закупки, в файле компании из прошлых прогонов.
    const runId = state.run && state.run.id ? `&run_id=${state.run.id}` : "";
    const url = `/api/export?limit=2000&query=${encodeURIComponent(query)}${runId}`;
    window.open(url, "_blank");
  });
}
$("dClose").addEventListener("click", closeDrawer);
$("overlay").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeDrawer();
});

init();
