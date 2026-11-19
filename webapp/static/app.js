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
  "?": "?",
};

const state = {
  runId: null,
  leads: [],
  labels: {},
  pollTimer: null,
  // Ручные решения по каналам: ключ "тип|значение" → "yes" | "no".
  verdicts: {},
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

async function init() {
  try {
    state.labels = await api("/api/labels");
  } catch (e) {
    state.labels = {};
  }
  await loadVerdicts();
  await loadBaseInfo();
  try {
    const data = await api("/api/runs/latest");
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
  try {
    const b = await api("/api/base");
    if (!b.domains) {
      box.classList.add("hidden");
      return;
    }
    const ttl = b.ttl_days > 0 ? `свежих (≤${b.ttl_days} дн.): ${b.domains_fresh}` : "переиспользование выключено";
    box.innerHTML =
      `<span class="base-label">в базе</span>` +
      `<span><b>${b.domains}</b> компаний</span>` +
      `<span><b>${b.people}</b> человек</span>` +
      `<span><b>${b.contacts}</b> подтверждённых контактов</span>` +
      `<span class="base-dim">${ttl}</span>`;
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
    renderPrecision(data.precision || []);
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
  websearch: "поиск в вебе",
  egrul: "ЕГРЮЛ",
  social: "соцсети",
  hh: "hh.ru",
};

/* Точность по источникам — то, ради чего петля и делалась. Пока отметок нет,
   блок скрыт: пустая таблица выглядит как поломка. */
function renderPrecision(rows) {
  const box = $("precision");
  if (!box) return;
  if (!rows.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const body = rows
    .map(
      (r) => `
      <tr>
        <td>${escapeHtml(SOURCE_LABEL[r.source] || r.source)}</td>
        <td class="num ok">${r.yes}</td>
        <td class="num bad">${r.no}</td>
        <td class="num prec">${Math.round(r.precision * 100)}%</td>
      </tr>`
    )
    .join("");
  box.innerHTML = `
    <h3>Точность по источникам <span class="muted">— по вашим отметкам</span></h3>
    <table class="prec-table">
      <thead>
        <tr><th>Источник</th><th>тот</th><th>не тот</th><th>precision</th></tr>
      </thead>
      <tbody>${body}</tbody>
    </table>`;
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
      }),
    });
    state.verdicts[verdictKey(kind, value)] = verdict;
    if (verdict === "no") {
      button.closest(".ch-item")?.remove();
    } else {
      await openLead(state.currentCompanyId);
    }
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
  renderTable();
}

/* ---------------- отрисовка ---------------- */

function renderRun(run, stats) {
  const when = (run.created_at || "").replace("T", " ");
  $("runLabel").textContent = `прогон #${run.id} · ${run.query} · ${when}`;

  const cells = [
    ["Компаний с сигналом", fmt(stats.companies)],
    ["С доменом", `${fmt(stats.with_domain)}<small> / ${fmt(stats.companies)}</small>`],
    ["Юрлицо по ИНН", `${fmt(stats.entity_confirmed)}<small> / ${fmt(stats.companies)}</small>`],
    ["Найдено людей", fmt(stats.people)],
    ["ЛПР подтверждён", fmt(stats.confirmed_leads)],
    ["Канал ЛПР", fmt(stats.channels_confirmed)],
    ["Контакты компании", `${fmt(stats.company_tg)}<small> tg · ${fmt(stats.company_mail)} mail · ${fmt(stats.company_social)} соц</small>`],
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
}

function channelCell(lead) {
  const extra = [];
  if (lead.company_tg) extra.push(`tg: @${escapeHtml(lead.company_tg)}`);
  if (lead.company_mail) extra.push(escapeHtml(lead.company_mail));
  if (lead.company_social) extra.push(`${escapeHtml(lead.company_social_kind || "")}: ${escapeHtml(lead.company_social)}`);
  const company = extra.length
    ? `<div class="channel-sub">компания: ${extra.join(" · ")}</div>`
    : "";

  if (lead.channels_valid > 0) {
    return `<span class="channel ok">${escapeHtml(lead.best_value || "")}</span>${company}`;
  }
  if (lead.channels_guess > 0) {
    return `<span class="channel guess">${escapeHtml(lead.best_value || "")}</span>${company}`;
  }
  if (lead.company_tg) {
    return `<span class="channel company">@${escapeHtml(lead.company_tg)}</span>
      <div class="channel-sub">канал компании, не ЛПР</div>`;
  }
  if (lead.company_mail) {
    return `<span class="channel company">${escapeHtml(lead.company_mail)}</span>
      <div class="channel-sub">адрес компании, не ЛПР</div>`;
  }
  if (!lead.channels_total) {
    return `<span class="channel none">не найден</span>`;
  }
  return `<span class="channel none">не прошёл проверку</span>`;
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

  body.innerHTML = state.leads
    .map((lead) => {
      const share = lead.trigger_share;
      const strength = lead.strength || "?";
      // У компаний из списка нет данных о найме. «0 / —» в этой колонке
      // читается как «вакансий нет», то есть как сигнал, которого не было.
      const hasHiring = strength !== "list";
      const statusOptions = Object.entries(state.labels)
        .map(
          ([value, label]) =>
            `<option value="${value}" ${lead.status === value ? "selected" : ""}>${label}</option>`
        )
        .join("");

      return `
      <tr data-id="${lead.id}">
        <td>
          <div class="co-name">${escapeHtml(lead.name)}${
            lead.reuse_note
              ? `<span class="tag reuse" title="${escapeHtml(lead.reuse_note)}">из базы</span>`
              : ""
          }</div>
          <div class="co-domain">${escapeHtml(lead.domain || "домен не найден")}</div>
        </td>
        <td><span class="chip ${strength}">${STRENGTH_LABEL[strength] || strength}</span></td>
        <td class="num">
          ${
            hasHiring
              ? `${fmt(lead.trigger_vacancies)} <span class="sub">/ ${fmt(lead.total_open)}</span>
                 <div class="sub">${share === null || share === undefined ? "" : pct(share)}</div>`
              : '<span class="muted" title="компании взяты из списка — данных о найме нет">—</span>'
          }
        </td>
        <td>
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
        <td>${channelCell(lead)}</td>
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

async function openLead(companyId) {
  const lead = await api(`/api/leads/${companyId}`);
  $("dName").textContent = lead.name;
  $("dDomain").textContent = lead.domain || "домен не найден";

  const parts = [];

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

  const links = [];
  if (lead.vacancy_url) links.push(`<a href="${lead.vacancy_url}" target="_blank" rel="noopener">вакансия-триггер</a>`);
  if (lead.site_url) links.push(`<a href="${lead.site_url}" target="_blank" rel="noopener">страница работодателя</a>`);
  if (lead.domain) links.push(`<a href="https://${lead.domain}" target="_blank" rel="noopener">${escapeHtml(lead.domain)}</a>`);
  if (lead.inn) links.push(`<a href="https://dadata.ru/${lead.inn}" target="_blank" rel="noopener">карточка ЕГРЮЛ</a>`);
  if (links.length) {
    parts.push(`<div class="block"><h3>Ссылки</h3><div style="font-size:13px;display:flex;gap:14px;flex-wrap:wrap">${links.join("")}</div></div>`);
  }

  if (lead.inn || lead.egrul_note) {
    const statusClass = lead.legal_status === "ACTIVE" ? "ok-text" : "warn-text";
    parts.push(`
      <div class="block">
        <h3>Юридическое лицо</h3>
        <dl class="kv">
          <dt>ИНН${lead.entity_confirmed ? "" : " (по названию)"}</dt><dd>${escapeHtml(lead.inn || "не найден")}</dd>
          <dt>Название</dt><dd>${escapeHtml(lead.legal_name || "—")}</dd>
          <dt>Статус</dt><dd><span class="${statusClass}">${escapeHtml(lead.legal_status || "—")}</span></dd>
          <dt>Директор</dt><dd>${escapeHtml(lead.director_name || "—")}${lead.director_post ? ` · ${escapeHtml(lead.director_post.toLowerCase())}` : ""}</dd>
          <dt>Подтверждение</dt><dd>${lead.entity_confirmed ? "по ИНН с сайта" : "не подтверждено"}</dd>
        </dl>
        ${lead.egrul_note ? `<div class="notice" style="margin-top:10px">${escapeHtml(lead.egrul_note)}</div>` : ""}
      </div>`);
  }

  if (lead.company_channels && lead.company_channels.length) {
    const items = lead.company_channels
      .map((ch) => {
        const cls = ch.is_valid ? "ok" : "bad";
        const mark = ch.is_valid ? "✓" : "✕";
        const short = shortCompanyNote(ch);
        const note = short
          ? `<span class="note" title="${escapeHtml(ch.check_note || "")}">${escapeHtml(short)}</span>`
          : "";
        const href = channelHref(ch);
        const label = channelLabel(ch);
        const body = href
          ? `<a class="val" href="${href}" target="_blank" rel="noopener"
                title="${escapeHtml(ch.check_note || "")}">${escapeHtml(label)}</a>`
          : `<span class="val">${escapeHtml(label)}</span>`;
        return `<li class="ch-item ${cls}">
          <span class="mark">${mark}</span>${body}${note}${verdictControls(ch, "")}</li>`;
      })
      .join("");
    parts.push(`
      <div class="block">
        <h3>Контакты компании</h3>
        <div class="legend"><span>✓ опубликован компанией</span><span>✕ не прошёл</span></div>
        <ul class="ch-list">${items}</ul>
        <div class="notice" style="margin-top:10px">Это не личный контакт ЛПР, а канал или адрес, который компания опубликовала сама на своём сайте. Годится как вход в диалог, когда личного контакта нет.</div>
      </div>`);
  }

  if (!lead.profile_ok || !lead.domain) {
    parts.push(`<div class="block"><div class="notice">Профиль работодателя не разобрался или домен не указан — пайплайн не смог перейти к поиску людей. Компания осталась в списке как сигнал, но без контактов.</div></div>`);
  }

  if (lead.people.length) {
    parts.push(`<div class="block"><h3>Найденные люди</h3>
      <div class="legend"><span>✓ подтверждён</span><span>? гипотеза</span><span>✕ не прошёл</span></div>`);
    for (const person of lead.people) {
      // Реальные каналы — вперёд, шаблоны адреса — в свёрнутую строку.
      // Семь догадок подряд в карточке читаются как «база адресов», хотя
      // это одна гипотеза, размноженная по форматам логина.
      const real = person.channels.filter((c) => !c.guessed);
      const guessed = person.channels.filter((c) => c.guessed);
      const shown = real.slice(0, 5);
      const hiddenReal = real.length - shown.length;

      const renderItem = (ch) => {
        const cls = ch.is_valid && !ch.guessed ? "ok" : ch.is_valid ? "guess" : "bad";
        const mark = cls === "ok" ? "✓" : cls === "guess" ? "?" : "✕";
        const note = shortNote(ch) ? `<span class="note">${shortNote(ch)}</span>` : "";
        const href = channelHref(ch);
        const body = href
          ? `<a class="val" href="${href}" target="_blank" rel="noopener"
                title="${escapeHtml(ch.check_note || "")}">${escapeHtml(channelLabel(ch))}</a>`
          : `<span class="val">${escapeHtml(channelLabel(ch))}</span>`;
        return `<li class="ch-item ${cls}"><span class="mark">${mark}</span>${body}${note}${verdictControls(ch, person.full_name)}</li>`;
      };

      const channels = shown.map(renderItem).join("");
      const more = hiddenReal > 0 ? `<li class="ch-more">и ещё ${hiddenReal}</li>` : "";

      let guessedBlock = "";
      if (guessed.length) {
        const rows = guessed.map(renderItem).join("");
        guessedBlock = `<details class="ch-guess">
            <summary>${guessed.length} ${plural(guessed.length, "вариант", "варианта", "вариантов")} адреса по шаблону</summary>
            <div class="ch-guess-note">Домен принимает почту (MX есть), но существует ли конкретный ящик — не проверено. Это гипотеза, а не найденный контакт.</div>
            <ul class="ch-list">${rows}</ul>
          </details>`;
      }

      const emptyNote = !real.length
        ? `<div class="person-role" style="margin-top:8px">Личных каналов не найдено — только шаблоны адреса.</div>`
        : "";

      parts.push(`
        <div class="person-card">
          <div class="person-top">
            <span class="person-name">${escapeHtml(person.full_name)}</span>
            <span class="num">${(person.score || 0).toFixed(2)}</span>
          </div>
          <div class="person-role">${escapeHtml(person.role || "роль не определена")} · ${escapeHtml(person.role_class)} · источников: ${person.sources_agree}</div>
          ${channels ? `<ul class="ch-list">${channels}${more}</ul>` : ""}
          ${emptyNote}
          ${guessedBlock}
        </div>`);
    }
    parts.push(`</div>`);
  } else {
    parts.push(`<div class="block"><h3>Люди</h3><div class="muted" style="font-size:13px">Никого не нашли. Скорее всего сайт отдал пустой HTML, закрылся от бота или это SPA.</div></div>`);
  }

  const firstPerson = lead.people[0];
  if (firstPerson && firstPerson.evidence.length) {
    const items = firstPerson.evidence
      .map(
        (ev) => `<li class="ev-item"><span class="ev-kind">${escapeHtml(ev.source_kind)}</span>
          <a href="${ev.url}" target="_blank" rel="noopener">${escapeHtml(ev.url)}</a></li>`
      )
      .join("");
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
    pages: Number($("pages").value),
    min_strength: $("strength").value,
    limit: Number($("limit").value),
    mode,
  };
  if (payload.query.length < 2) {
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

function startPolling(runId) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  $("progress").classList.remove("hidden");
  $("runBtn").disabled = true;
  if ($("baseBtn")) $("baseBtn").disabled = true;

  const tick = async () => {
    try {
      const data = await api(`/api/runs/${runId}`);
      renderRun(data.run, data.stats);
      $("progressText").textContent = data.run.note || "Работаю…";

      if (data.run.status === "running") return;

      clearInterval(state.pollTimer);
      state.pollTimer = null;
      $("runBtn").disabled = false;
      if ($("baseBtn")) $("baseBtn").disabled = false;
      $("progress").classList.add("hidden");

      if (data.run.status === "error") {
        renderEmpty("Сбор не удался", escapeHtml(data.run.note || "неизвестная ошибка"));
        return;
      }
      await loadLeads(runId);
      await loadBaseInfo();
    } catch (e) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      $("runBtn").disabled = false;
      if ($("baseBtn")) $("baseBtn").disabled = false;
      $("progressText").textContent = `Ошибка: ${e.message}`;
    }
  };

  tick();
  state.pollTimer = setInterval(tick, 1500);
}

/* ---------------- утилиты ---------------- */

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
    const url = `/api/export?limit=2000&query=${encodeURIComponent(query)}`;
    window.open(url, "_blank");
  });
}
$("dClose").addEventListener("click", closeDrawer);
$("overlay").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeDrawer();
});

init();
