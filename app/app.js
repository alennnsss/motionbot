// Приложение MotionBot. Состояние хранит сервер, здесь только черновик того, что человек выбирает на экране.
const tg = window.Telegram?.WebApp;
const view = document.getElementById("view");
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
let S, C;                 // состояние человека и неизменный каталог
let tab = "make";         // make / videos / news / me / subs / watch
let draft = null;         // {template, changes, auto} для экрана монтажа
let up = null;            // идущая загрузка {file, done, sent, size, at, cancel, xhr}
let ed = null;            // редактор субтитров {lines, options, open, pane, dirty, edited, duration}
let videos = null, watching = null, timer = 0;

const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const icon = (n, cls = "") => `<svg class="${cls}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const day = iso => new Date(iso).toLocaleDateString("ru", { day: "numeric", month: "long" });
const clock = t => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`;
const len = s => s >= 60 ? `${Math.floor(s / 60)} мин ${Math.round(s % 60)} сек` : `${Math.round(s)} сек`;
const mb = b => (b / 1048576).toFixed(b < 10485760 ? 1 : 0);
const wait = ms => new Promise(r => setTimeout(r, ms));
const tap = () => tg?.HapticFeedback?.selectionChanged?.();

function toast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.classList.add("on");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => el.classList.remove("on"), 4000);
}

// часть видео: fetch не сообщает, сколько ушло, и на медленной связи полоса минуту стоит на нуле
const sendPart = (path, me) => new Promise((ok, fail) => {
  const x = me.xhr = new XMLHttpRequest();
  x.open("POST", "/api/" + path);
  x.setRequestHeader("Authorization", "tma " + (tg?.initData || ""));
  x.timeout = 120000;   // связь зависла: часть уйдёт ещё раз
  x.upload.onprogress = e => showUpload(me, me.done + e.loaded);
  x.onload = () => ok(new Response(x.responseText, { status: x.status }));
  x.onerror = x.ontimeout = x.onabort = fail;
  x.send(me.file.slice(me.done, me.done + C.chunk));
});

async function api(path, body, method = body ? "POST" : "GET") {
  let res;
  try {
    res = body?.file ? await sendPart(path, body) :
      await fetch("/api/" + path, { method, headers: { Authorization: "tma " + (tg?.initData || "") }, body: body && JSON.stringify(body) });
  } catch {
    throw Object.assign(new Error("Нет связи с сервером. Проверь интернет и попробуй ещё раз."), { offline: true });
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || "Сервер не ответил. Попробуй ещё раз."), { status: res.status, data });
  return data;
}

// ---------- Экран «Монтаж» ----------

const LOOKS = [["subtitles", "Субтитры"], ["hook", "Заголовок в начале"], ["cta", "Финальный слайд"], ["color", "Цветокоррекция"]];
const CUTS = [["cut_silence", "Убрать паузы"], ["remove_fillers", "Убрать «э-э» и «ну»"], ["audio_clean", "Очистить звук от шума"],
  ["punch", "Менять крупность", "Наезд на лицо на каждой второй фразе"], ["reframe", "Держать человека в кадре", "Для горизонтального видео"]];
const EXTRAS = [["music", "Музыка"], ["ai_plan", "Перебивки по смыслу", "Картинки и видео подбирает ИИ"], ["facts", "Даты, цифры и названия", "Названия — с картинкой"],
  ["term_images", "Картинки к словам", "Python, Алматы, iPhone"], ["sfx", "Звуковые эффекты"]];
const RATIOS = [["9:16", "9:16"], ["1:1", "1:1"], ["4:5", "4:5"], ["orig", "Как есть"]];
const LENGTHS = [[0, "Вся"], [60, "60 сек"], [30, "30 сек"], [15, "15 сек"]];
const LANGS = [["auto", "Сам определит"], ["ru", "Русский"], ["kk", "Қазақша"]];
const SUB_LANGS = [["", "Как говорят"], ["ru", "Русский"], ["kk", "Қазақша"], ["en", "English"]];
const GRADES = [["bright", "Ярко"], ["warm", "Тепло"], ["cold", "Холодно"], ["cinema", "Кино"], ["bw", "Ч/б"]];
const VOLUMES = [["low", "Тихо"], ["mid", "Средне"], ["high", "Громко"]];

const allTemplates = () => [...S.my_templates.map(t => ({ ...t, key: "my:" + t.id })), ...C.templates];
const chosen = () => ({ ...S.session?.options, ...allTemplates().find(t => t.key === draft.template)?.options, ...draft.changes });

const seg = (name, items, value, label) => `<div class="seg" role="group" aria-label="${esc(label)}">${items.map(([v, t]) =>
  `<button data-act="set" data-name="${name}" data-value='${esc(JSON.stringify(v))}' aria-pressed="${v === value}">${esc(t)}</button>`).join("")}</div>`;
const pick = (name, items, value, label) => `<select data-name="${name}" aria-label="${esc(label)}">${items.map(([v, t]) =>
  `<option value="${esc(v)}" ${v === value ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>`;
const toggle = ([name, title, about], on) => `<label class="item"><span>${title}${about ? `<small>${about}</small>` : ""}</span>
  <input type="checkbox" role="switch" data-name="${name}" ${on ? "checked" : ""}></label>`;

function templateStrip(active) {
  const clip = key => `<video src="/previews/${key}.mp4" muted loop playsinline ${reduced ? 'preload="metadata"' : "autoplay"}></video>`;
  return `<div class="strip">${allTemplates().map(t => `<button class="tpl" data-act="template" data-key="${esc(t.key)}" aria-pressed="${t.key === active}">
    <span class="pic">${t.id ? `<span class="none" style="font-family:'${esc(t.options.sub_font)}'">Твой вид ролика</span>` : clip(t.key)}</span>
    ${icon("check", "tick")}${esc(t.title)}<small>${esc(t.about || "Мой шаблон")}</small></button>`).join("")}</div>`;
}

function makeScreen() {
  const s = S.session, u = S.user;
  if (up) return `<h1>Загружаю видео</h1><div class="panel"><b id="up-text">${upText(up)}</b>
    <progress id="up-bar" max="${up.size}" value="${up.sent}"></progress>
    <p class="soft">Не закрывай приложение и не сворачивай Telegram. По Wi-Fi обычно быстрее. Если связь пропадёт, загрузка продолжится с того же места.</p>
    <button class="btn small" data-act="cancel-upload">Отменить загрузку</button></div>`;
  if (s?.busy) return `<h1>Монтирую ролик</h1><div class="panel"><b>${esc(s.step || "Начинаю")}</b><progress></progress>
    <p class="soft">Обычно это несколько минут. Приложение можно закрыть: готовый ролик придёт в чат с ботом.</p></div>`;
  const drop = !u.can_upload ? `<div class="panel"><p>Чтобы смонтировать ролик, сначала купи видео или Pro. Одно видео — ${C.plans[0].stars} ⭐, правки к нему бесплатные.</p>
    <button class="btn main" data-tab="me">Посмотреть тарифы</button></div>` : `<label class="drop">${icon("up")}${s ? "Загрузить другое видео" : "Выбрать видео"}
    <span class="soft">MP4, MOV или WebM, до ${u.max_mb} МБ${u.max_mb < 1000 ? ". С купленным видео или Pro — до 1000 МБ" : ""}</span>
    <input type="file" accept="video/*"></label>`;
  if (!s) return `<h1>Смонтируем ролик?</h1>${drop}<p class="soft" style="margin-top:12px">Доступно: ${esc(balance())}</p>
    <h2>Шаблоны дизайна</h2><p class="soft">Выбери вид сейчас или после загрузки.</p>${templateStrip(draft.template)}`;

  const o = chosen(), tracks = [["ai", "ИИ подберёт под ролик"], ...C.tracks.map(t => [t.key, t.title]), ["random", "Случайная"]];
  const track = C.tracks.find(t => t.key === o.music_track);
  const manual = `<h2>Вид</h2><div class="list">${LOOKS.map(x => toggle(x, o[x[0]]) + ({
      subtitles: `<div class="sub">${pick("sub_preset", [["", "Стиль: как в шаблоне"], ...C.presets.map(p => [p.key, "Стиль: " + p.title])], draft.preset || "", "Стиль субтитров")}
        ${pick("sub_lang", SUB_LANGS.map(([v, t]) => [v, "Перевод: " + t.toLowerCase()]), o.sub_lang, "Перевод субтитров")}</div>`,
      hook: `<div class="sub"><input type="text" data-name="hook_text" maxlength="80" value="${esc(o.hook_text)}" placeholder="Текст придумает ИИ" aria-label="Текст заголовка"></div>`,
      cta: `<div class="sub"><input type="text" data-name="cta_text" maxlength="150" value="${esc(o.cta_text)}" placeholder="Текст придумает ИИ" aria-label="Текст финального слайда"></div>`,
      color: `<div class="sub">${seg("color_preset", GRADES, o.color_preset, "Цвет картинки")}</div>`,
    }[o[x[0]] ? x[0] : ""] || "")).join("")}</div>
    <h2>Чистка</h2><div class="list">${CUTS.map(x => toggle(x, o[x[0]])).join("")}</div>
    <h2>Звук и картинки</h2><div class="list">${EXTRAS.map(x => toggle(x, o[x[0]]) + (x[0] === "music" && o.music ? `<div class="sub">
      ${pick("music_track", o.music_track === "custom" ? [["custom", "Твой звук"], ...tracks] : tracks, o.music_track, "Трек")}
      ${track ? `<audio controls preload="none" style="width:100%" src="/music/${encodeURIComponent(track.key)}"></audio>` : ""}
      ${seg("music_volume", VOLUMES, o.music_volume, "Громкость музыки")}</div>` : "")).join("")}</div>`;

  return `<h1>${s.has_result ? "Последний ролик" : "Видео загружено"}</h1>
    ${s.error ? `<div class="panel" style="margin-bottom:12px"><b class="bad">Монтаж не получился</b><p class="soft" style="margin:4px 0 0">${esc(s.error)} Попытка не списана, можно запустить ещё раз.</p></div>` : ""}
    ${s.video ? `<video class="player" src="${esc(s.video)}" controls playsinline preload="metadata"></video>` : `<p class="soft">Длина ${len(s.duration)}</p>`}
    ${s.has_result ? `<div class="row" style="margin-top:10px"><button class="btn" data-act="save" data-url="${esc(s.video)}">${icon("save")}Сохранить</button><button class="btn" data-act="subs" ${s.can_edit_subs ? "" : "disabled"}>${icon("text")}Субтитры</button></div>
      ${s.can_edit_subs ? "" : `<p class="soft" style="margin-top:8px">Редактор откроется после следующего монтажа этого ролика.</p>`}` : ""}
    <h2>Шаблон дизайна</h2>${templateStrip(draft.template)}
    ${s.has_result ? `<div class="row"><input type="text" id="tpl-name" maxlength="30" value="Мой шаблон ${S.my_templates.length + 1}" aria-label="Название шаблона">
      <button class="btn small" data-act="save-template" style="flex:none">Сохранить вид</button></div><p class="soft" style="margin-top:6px">Оформление этого ролика станет твоим шаблоном.</p>` : ""}
    <h2>Кадр и длина</h2><div class="panel">${seg("aspect", RATIOS, draft.auto && !("aspect" in draft.changes) ? "9:16" : o.aspect, "Формат кадра")}
      <div style="height:10px"></div>${seg("max_len", LENGTHS, o.max_len, "Длина ролика")}
      <div style="height:10px"></div>${pick("language", LANGS.map(([v, t]) => [v, "Язык речи: " + t.toLowerCase()]), o.language, "Язык речи")}</div>
    <h2>Кто решает остальное</h2><div class="seg" role="group" aria-label="Кто решает остальное">
      <button data-act="auto" data-on="1" aria-pressed="${draft.auto}">ИИ смонтирует сам</button><button data-act="auto" data-on="" aria-pressed="${!draft.auto}">Настрою сам</button></div>
    ${draft.auto ? `<p class="soft" style="margin-top:10px">ИИ посмотрит видео, уберёт паузы, подберёт перебивки, музыку и звуки. Выбранное выше не изменит.</p>` : manual}
    <h2>Новое видео</h2>${drop}
    <div class="bar"><div><span class="soft ${s.can_start ? "" : "bad"}">${esc(s.cost)}</span>
      ${s.can_start ? `<button class="btn main" data-act="go">${s.has_result ? "Перемонтировать" : "Смонтировать"}</button>`
        : `<button class="btn main" data-tab="me">Посмотреть тарифы</button>`}</div></div>`;
}

function balance() {
  const u = S.user;
  if (u.admin) return "без ограничений";
  return [u.pro_until && `Pro до ${day(u.pro_until)}`, u.free_left && `бесплатных видео: ${u.free_left}`, u.credits && `купленных видео: ${u.credits}`]
    .filter(Boolean).join(", ") || (u.next_free ? `следующее бесплатное видео ${u.next_free}` : "нет видео на балансе");
}

function upText(me) {
  const sec = (Date.now() - me.at) / 1000, left = sec * (me.size - me.sent) / me.sent;
  return `${mb(me.sent)} из ${mb(me.size)} МБ` + (sec < 5 || !me.sent ? "" : left < 60 ? ", осталось меньше минуты" : `, осталось около ${Math.round(left / 60)} мин`);
}

function showUpload(me, sent) {
  me.sent = Math.min(sent, me.size);
  const text = document.getElementById("up-text");
  if (up !== me || !text) return;
  text.textContent = upText(me);
  document.getElementById("up-bar").value = me.sent;
}

async function sendFile(file) {
  if (file.size > S.user.max_mb * 1048576) return toast(`Видео ${mb(file.size)} МБ, а можно до ${S.user.max_mb} МБ. Сожми его или выбери другое.`);
  if (S.session && !S.session.has_result && !await confirmed("Заменить загруженное видео новым?")) return;
  const me = up = { file, done: 0, sent: 0, size: file.size, at: Date.now(), cancel: false };
  tg?.enableClosingConfirmation?.();
  render();
  try {
    for (let tries = 0; ;) {
      try {
        const r = await api(`upload?offset=${me.done}&size=${me.size}`, me);
        if (me.cancel) return;
        tries = 0;
        if (r.session !== undefined) { S = r; const template = draft.template; resetDraft(); draft.template = template; break; }
        me.done = r.offset;
      } catch (e) {
        if (me.cancel) return;
        if (e.status === 409 && e.data.offset > me.done) me.done = e.data.offset;   // часть дошла, а ответ потерялся
        else if ((e.offline || e.status === 409 && "offset" in e.data || e.status >= 502 && e.status !== 507) && ++tries < 8) await wait(1000 * tries);
        else throw e;
        if (me.cancel) return;   // отменили, пока ждали связь
      }
      showUpload(me, me.done);
    }
  } catch (e) {
    toast(e.message);
  } finally {
    if (up === me) up = null;
    tg?.disableClosingConfirmation?.();
    if (tab === "make") render();
  }
}

const confirmed = text => new Promise(done => tg?.initData && tg.isVersionAtLeast("6.2") ? tg.showConfirm(text, done) : done(confirm(text)));
const resetDraft = () => { draft = { template: "", changes: {}, preset: "", auto: !S.session?.has_result }; };

// ---------- Редактор субтитров ----------

const SIZES = [["S", "Мелкий"], ["M", "Средний"], ["L", "Крупный"], ["XL", "Огромный"]];
const PLACES = [["bottom", "Снизу"], ["center", "В центре"], ["top", "Сверху"]];

async function openSubs() {
  if (!S.session?.can_edit_subs) { tab = "make"; render(); return toast("Субтитры можно править у последнего готового ролика."); }
  try {
    const r = await api("subs");
    ed = { lines: r.lines.map((ws, i) => ({ i, t0: ws[0][0], t1: ws.at(-1)[1], text: ws.map(w => w[2]).join(" "), marks: new Set(ws.flatMap((w, j) => w[3] ? [j] : [])) })),
      options: {}, open: -1, pane: "text", dirty: false, edited: r.edited, duration: r.duration };
    tab = "subs";
  } catch (e) { toast(e.message); }
  render();
}

const wordChips = (l, n) => l.text.split(/\s+/).filter(Boolean).map((w, j) =>
  `<button data-act="mark" data-n="${n}" data-j="${j}" aria-pressed="${l.marks.has(j)}">${esc(w)}</button>`).join("");

function lineRow(l, n) {
  const step = (which, label) => `<div><button class="icon" data-act="nudge" data-n="${n}" data-which="${which}" data-by="-0.1" aria-label="${label} раньше">${icon("minus")}</button>
    <span>${label} ${clock(l[which])}</span><button class="icon" data-act="nudge" data-n="${n}" data-which="${which}" data-by="0.1" aria-label="${label} позже">${icon("plus")}</button></div>`;
  return `<div class="line" data-line="${n}"><div class="top"><button class="at" data-act="seek" data-n="${n}" aria-label="Показать на видео, ${clock(l.t0)}">${clock(l.t0)}</button>
    <textarea rows="1" data-n="${n}" maxlength="300" aria-label="Текст строки ${n + 1}">${esc(l.text)}</textarea></div>
    ${ed.open === n ? `<div class="tools"><div class="times">${step("t0", "С")}${step("t1", "До")}</div>
      <div class="words" role="group" aria-label="Выделить слова цветом">${wordChips(l, n)}</div>
      <p class="soft">Нажми на слово, чтобы выделить его цветом.</p>
      <div class="row"><button class="btn small" data-act="add-line" data-n="${n}">${icon("plus")}Добавить</button>
      <button class="btn small bad" data-act="del-line" data-n="${n}">${icon("trash")}Удалить</button></div></div>` : ""}</div>`;
}

function subsScreen() {
  const o = { ...S.session.options, ...ed.options };
  const text = `${o.hook && o.sub_pos !== "bottom" ? `<p class="soft">Пока в начале виден заголовок, субтитры в этом месте кадра скрыты.</p>` : ""}${ed.lines.map(lineRow).join("")}
    ${ed.lines.length ? "" : `<p class="soft">Строк нет: субтитров в ролике не будет.</p>`}
    <button class="btn small" data-act="add-line" data-n="${ed.lines.length - 1}" style="width:100%">${icon("plus")}Добавить строку</button>
    ${ed.edited ? `<button class="btn small" data-act="reset-subs" style="width:100%;margin-top:8px">Вернуть автоматические субтитры</button>` : ""}`;
  const style = `${sample(o)}<h2>Стиль</h2><div class="faces">${C.presets.map(p => `<button class="face" data-act="preset" data-key="${p.key}" aria-pressed="${ed.preset === p.key}"
      style="${letters(p.options)}"><span>${esc(cased(p.options, "твой"))} <span style="color:${hex(p.options.sub_hl_color)}">${esc(cased(p.options, "текст"))}</span></span><small>${esc(p.title)}</small></button>`).join("")}</div>
    <h2>Цвет букв</h2>${dots("sub_color", o.sub_color)}<h2>Цвет выделения</h2>${dots("sub_hl_color", o.sub_hl_color)}
    <h2>Шрифт и место</h2><div class="panel">${pick("sub_font", C.fonts.map(f => [f.title, f.title]), o.sub_font, "Шрифт")}
      <div style="height:10px"></div>${seg("sub_size", SIZES, o.sub_size, "Размер")}<div style="height:10px"></div>${seg("sub_pos", PLACES, o.sub_pos, "Место на экране")}
      <div style="height:10px"></div>${pick("sub_anim", C.anims.map(a => [a.key, "Появление: " + a.title.toLowerCase()]), o.sub_anim, "Анимация")}</div>
    <div class="list" style="margin-top:10px">${toggle(["caps", "Все буквы заглавные"], o.sub_style === "caps")}</div>`;
  return `<div class="stick">${ed.pane === "text" ? `<video class="player" src="${esc(S.session.video)}" controls playsinline preload="metadata"></video>` : ""}
    <div class="seg" role="group" aria-label="Что править"><button data-act="pane" data-key="text" aria-pressed="${ed.pane === "text"}">Текст</button><button data-act="pane" data-key="style" aria-pressed="${ed.pane === "style"}">Оформление</button></div></div>
    ${ed.pane === "text" ? text : style}
    <div class="bar"><div><span class="soft">${ed.dirty ? "Ролик соберётся заново, это бесплатно" : "На видео пока старые субтитры"}</span><div class="row"><button class="btn" data-act="close-subs">Отмена</button>
      <button class="btn main" data-act="save-subs" ${ed.dirty ? "" : "disabled"}>Применить</button></div></div></div>`;
}

const hex = v => C.colors.find(c => c.key === v)?.hex || v;
const cased = (o, t) => o.sub_style === "caps" ? t.toUpperCase() : t;
const letters = o => `font-family:'${esc(o.sub_font)}',sans-serif;color:${esc(hex(o.sub_color))}`;
const dots = (name, value) => `<div class="dots" role="group">${C.colors.map(c => `<button data-act="set" data-name="${name}" data-value='"${c.key}"' aria-label="${esc(c.title)}"
  aria-pressed="${hex(value) === c.hex}" style="background:${c.hex}"></button>`).join("")}</div>`;
const sample = o => `<div class="sample" style="${letters(o)};font-size:${{ S: 22, M: 29, L: 33, XL: 40 }[o.sub_size]}px"><div>${["это", "сэкономит", "время"].map((w, i) =>
  `<span ${i === 1 ? `style="color:${esc(hex(o.sub_hl_color))}"` : ""}>${cased(o, w)}</span>`).join(" ")}</div></div>`;

const loaded = new Set();
function loadFonts() {
  for (const f of C.fonts) if (!loaded.has(f.title)) {
    loaded.add(f.title);
    new FontFace(f.title, `url(/fonts/${f.file})`).load().then(x => document.fonts.add(x)).catch(() => loaded.delete(f.title));
  }
}

function touchSubs() {   // правка сделана: включаем «Применить», не перерисовывая поле под пальцами
  if (ed.dirty) return;
  ed.dirty = true;
  tg?.enableClosingConfirmation?.();
  const b = view.querySelector('[data-act="save-subs"]');
  if (b) { b.disabled = false; view.querySelector(".bar .soft").textContent = "Ролик соберётся заново, это бесплатно"; }
}

function leaveSubs() {
  ed = null;
  tg?.disableClosingConfirmation?.();
  tab = "make";
  render();
}

// ---------- Ролики, новости, профиль ----------

async function loadVideos() {
  try { videos = await api("videos"); } catch (e) { videos = []; toast(e.message); }
  if (tab === "videos") render();
}

const videosScreen = () => `<h1>Мои ролики</h1>` + (!videos ? `<div class="bone"></div><div class="bone"></div>` : !videos.length ?
  `<div class="panel"><p>Здесь хранятся готовые ролики. Первый появится после монтажа.</p><button class="btn main" data-tab="make">Загрузить видео</button></div>` :
  `<div class="clips">${videos.map(v => `<button class="clip" data-act="watch" data-id="${v.id}"><span class="pic">${v.thumb ? `<img src="${esc(v.thumb)}" alt="" loading="lazy">` : ""}${icon("play")}</span>
    ${day(v.created)}${v.is_edit ? ", правка" : ""}<br><span class="soft">${esc(v.template || len(v.duration))}</span></button>`).join("")}</div>`);

const watchScreen = () => `<h1>${day(watching.created)}${watching.is_edit ? ", правка" : ""}</h1>
  <video class="player" style="max-height:62vh" src="${esc(watching.video)}" controls playsinline autoplay></video>
  <p class="soft bad" id="no-play" hidden style="margin-top:10px">Этот ролик слишком тяжёлый для просмотра здесь. Отправь его в чат и смотри там.</p>
  <div class="row" style="margin-top:12px"><button class="btn main" data-act="save" data-url="${esc(watching.video)}">${icon("save")}Сохранить</button><button class="btn" data-act="send" data-id="${watching.id}">${icon("send")}В чат</button></div>
  <p class="soft" style="margin-top:10px">Из чата ролик тоже можно сохранить на телефон или переслать.</p>`;

const newsScreen = () => `<h1>Что нового</h1>${C.news.map(n => `<article class="news"><h3>${esc(n.title)}</h3><span class="soft">${day(n.date)}</span>
  <ul>${n.items.map(i => `<li>${esc(i)}</li>`).join("")}</ul></article>`).join("")}
  <h2>Что умеет бот</h2><div class="list">${C.features.map(f => `<div class="item"><span>${esc(f.title)}<small>${esc(f.about)}</small></span></div>`).join("")}</div>`;

const meScreen = () => `<h1>Профиль</h1><div class="list">
    <div class="item"><span>Тариф</span><b>${S.user.admin ? "Админ" : S.user.pro_until ? `Pro до ${day(S.user.pro_until)}` : "Без подписки"}</b></div>
    ${C.free && `<div class="item"><span>Бесплатные видео${S.user.next_free ? `<small>Следующее ${esc(S.user.next_free)}</small>` : ""}</span><b>${S.user.free_left}</b></div>`}
    <div class="item"><span>Купленные видео</span><b>${S.user.credits}</b></div><div class="item"><span>Видео с нуля</span><b>${S.user.scratch}</b></div></div>
  <h2>Тарифы</h2><p class="soft">${C.free && `Бесплатно: ${esc(C.free)}. `}Цена за ролик известна заранее, правки ничего не стоят. Если монтаж не удался, попытка вернётся.</p>
  <div class="list">${C.plans.map(p => `<div class="item"><span>${esc(p.title)}<small>${esc(p.about)}</small></span><button class="btn small" data-act="buy" data-key="${p.key}">${p.stars} ⭐</button></div>`).join("")}</div>
  ${S.my_templates.length ? `<h2>Мои шаблоны</h2><div class="list">${S.my_templates.map(t => `<div class="item"><span>${esc(t.title)}</span>
    <button class="icon" data-act="del-template" data-id="${t.id}" aria-label="Удалить шаблон ${esc(t.title)}">${icon("trash")}</button></div>`).join("")}</div>` : ""}`;

// ---------- Отрисовка и события ----------

function render() {
  const keep = scrollY, strip = view.querySelector(".strip")?.scrollLeft;
  const same = render.last === tab;
  render.last = tab;
  view.innerHTML = ({ make: makeScreen, subs: subsScreen, videos: videosScreen, watch: watchScreen, news: newsScreen, me: meScreen })[tab]();
  view.classList.toggle("with-bar", !!view.querySelector(".bar"));
  document.body.classList.toggle("editing", tab === "subs");   // в редакторе меню внизу только мешает
  document.getElementById("tabs").hidden = tab === "subs";
  scrollTo(0, same ? keep : 0);
  if (strip && view.querySelector(".strip")) view.querySelector(".strip").scrollLeft = strip;
  for (const b of document.querySelectorAll("#tabs button")) {
    const on = b.dataset.tab === ({ subs: "make", watch: "videos" }[tab] || tab);
    on ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current");
  }
  view.querySelectorAll("textarea").forEach(grow);
  tab === "subs" || tab === "watch" ? tg?.BackButton?.show() : tg?.BackButton?.hide();
  if (tab === "subs") {
    if (ed.pane === "style") loadFonts();
    const v = view.querySelector("video");
    v?.addEventListener("timeupdate", () => view.querySelectorAll(".line").forEach((el, n) =>
      el.classList.toggle("now", v.currentTime >= ed.lines[n].t0 && v.currentTime < ed.lines[n].t1)));
  }
  if (tab === "watch") view.querySelector("video").addEventListener("error", () => { document.getElementById("no-play").hidden = false; });
  clearTimeout(timer);
  if (S.session?.busy) timer = setTimeout(poll, 3000);
}

const grow = t => { t.style.height = "auto"; t.style.height = t.scrollHeight + 2 + "px"; };

async function poll() {
  try {
    const was = JSON.stringify(S.session);
    S = await api("state");
    if (!S.session?.busy) {
      videos = null;
      resetDraft();
      toast(S.session?.error ? "Монтаж не получился" : "Ролик готов");
      if (tab === "videos") loadVideos();
    }
    if (tab === "make" && JSON.stringify(S.session) !== was) return render();
  } catch { /* связь пропала: спросим ещё раз */ }
  clearTimeout(timer);
  if (S.session?.busy) timer = setTimeout(poll, 3000);
}

async function go(next) {
  if (tab === "subs") {
    if (ed.dirty && !await confirmed("Выйти без сохранения? Правки субтитров пропадут.")) return;
    leaveSubs();
  }
  tab = next;
  if (tab === "videos" && !videos) loadVideos();
  if (tab === "news") { localStorage.setItem("news", C.news[0].date); document.getElementById("dot").hidden = true; }
  render();
}

function setOption(name, value) {
  const inEditor = tab === "subs", target = inEditor ? ed.options : draft.changes;
  if (name === "caps") { name = "sub_style"; value = value ? "caps" : "outline"; }
  if (name === "sub_preset") {
    draft.preset = value;
    Object.assign(target, C.presets.find(p => p.key === value)?.options);
  } else target[name] = value;
  if (inEditor) touchSubs();
}

const actions = {
  template: d => {
    draft.template = draft.template === d.key ? "" : d.key;
    draft.preset = "";
    for (const k of Object.keys(C.templates[0].options)) delete draft.changes[k];   // вид целиком задаёт шаблон
    render();
  },
  set: d => { setOption(d.name, JSON.parse(d.value)); render(); },
  auto: d => { draft.auto = !!d.on; render(); },
  go: async () => {
    S = await api("montage", { template: draft.template, options: draft.changes, auto: draft.auto });
    resetDraft();
    tg?.HapticFeedback?.notificationOccurred?.("success");
    render();
  },
  "cancel-upload": () => { const me = up; me.cancel = true; up = null; me.xhr?.abort(); render(); },
  "save-template": async () => {
    S = await api("templates", { title: document.getElementById("tpl-name").value });
    toast("Шаблон сохранён, он первый в списке");
    render();
  },
  "del-template": async d => {
    if (!await confirmed("Удалить шаблон?")) return;
    S = await api("templates/" + d.id, null, "DELETE");
    draft.template = "";
    render();
  },
  subs: openSubs,
  pane: d => { ed.pane = d.key; render(); },
  preset: d => { Object.assign(ed.options, C.presets.find(p => p.key === d.key).options); ed.preset = d.key; touchSubs(); render(); },
  seek: d => {
    const v = view.querySelector("video"), n = +d.n;
    if (v) v.currentTime = ed.lines[n].t0 + 0.05;
    ed.open = ed.open === n ? -1 : n;
    redrawLines();
  },
  nudge: d => {
    const l = ed.lines[+d.n], lo = d.which === "t0" ? 0 : l.t0 + 0.1, hi = d.which === "t0" ? l.t1 - 0.1 : ed.duration;
    l[d.which] = Math.round(Math.min(Math.max(l[d.which] + +d.by, lo), hi) * 100) / 100;
    touchSubs();
    redrawLines();
  },
  mark: d => {
    const m = ed.lines[+d.n].marks, j = +d.j;
    m.has(j) ? m.delete(j) : m.add(j);
    touchSubs();
    redrawLines();
  },
  "add-line": d => {
    const n = +d.n, prev = ed.lines[n], next = ed.lines[n + 1];
    const t0 = prev ? prev.t1 : 0, t1 = Math.min(next ? next.t0 : ed.duration, t0 + 2);
    if (t1 - t0 < 0.3) return toast("Между строками нет места. Сдвинь время соседних строк.");
    ed.lines.splice(n + 1, 0, { i: -1, t0, t1, text: "", marks: new Set() });
    ed.open = n + 1;
    touchSubs();
    render();
    view.querySelector(`textarea[data-n="${n + 1}"]`).focus();
  },
  "del-line": d => { ed.lines.splice(+d.n, 1); ed.open = -1; touchSubs(); render(); },
  "reset-subs": async () => {
    if (!await confirmed("Вернуть автоматические субтитры? Твои правки текста пропадут.")) return;
    S = await api("subs", { reset: true, options: ed.options });
    leaveSubs();
  },
  "close-subs": () => go("make"),
  "save-subs": async () => {
    S = await api("subs", { options: ed.options, lines: ed.lines.map(l => ({ ...l, marks: [...l.marks] })) });
    resetDraft();
    leaveSubs();
  },
  watch: d => { watching = videos.find(v => v.id === +d.id); go("watch"); },
  save: async d => {
    const url = new URL(d.url, location.href).href + "&dl=1", file_name = `motionbot-${url.match(/video\/(\d+)/)[1]}.mp4`;
    const found = await fetch(url, { method: "HEAD" }).catch(() => null);
    if (!found?.ok) return toast(found ? "Этот ролик уже не хранится на сервере. Сохрани его из чата с ботом." : "Нет связи с сервером. Проверь интернет и попробуй ещё раз.");
    if (tg?.isVersionAtLeast?.("8.0")) tg.downloadFile({ url, file_name }, ok => ok && toast("Ролик скачивается"));
    else tg?.openLink ? tg.openLink(url) : open(url);   // старый Telegram: сохранит браузер телефона
  },
  send: async d => { await api(`videos/${d.id}/send`, {}); toast("Ролик отправлен в чат с ботом"); },
  buy: async d => {
    const { link } = await api("invoice/" + d.key, {});
    tg.openInvoice(link, async status => {
      if (status !== "paid") return;
      await wait(1500);   // оплату боту Telegram присылает отдельным сообщением
      S = await api("state");
      toast(d.key === "scratch" ? "Оплачено. Опиши ролик в чате с ботом" : "Оплачено, спасибо!");
      render();
    });
  },
};

function redrawLines() {   // видео не трогаем: иначе оно начнётся сначала
  view.querySelectorAll(".line").forEach((el, n) => { el.outerHTML = lineRow(ed.lines[n], n); });
  view.querySelectorAll("textarea").forEach(grow);
}

document.addEventListener("click", async e => {
  const el = e.target.closest("[data-act],[data-tab]");
  if (!el || el.disabled) return;
  tap();
  if (el.dataset.tab) return go(el.dataset.tab);
  const busy = ["go", "save", "save-subs", "reset-subs", "send", "buy"].includes(el.dataset.act);
  if (busy) el.disabled = true;   // двойное нажатие
  try { await actions[el.dataset.act](el.dataset); } catch (err) { toast(err.message); } finally { if (busy && el.isConnected) el.disabled = false; }
});
document.addEventListener("input", e => {
  const el = e.target;
  if (el.matches("textarea[data-n]")) {
    const l = ed.lines[+el.dataset.n], before = l.text.split(/\s+/).filter(Boolean).length;
    l.text = el.value.replace(/\n/g, " ");
    if (l.text.split(/\s+/).filter(Boolean).length !== before) l.marks.clear();   // номера слов съехали
    const words = el.closest(".line").querySelector(".words");
    if (words) words.innerHTML = wordChips(l, +el.dataset.n);
    grow(el);
    touchSubs();
  } else if (el.matches("input[type=text][data-name]")) setOption(el.dataset.name, el.value);
});
document.addEventListener("change", e => {
  const el = e.target;
  if (el.type === "file") { const f = el.files[0]; el.value = ""; if (f) sendFile(f); return; }
  if (el.matches("textarea")) return;
  if (!el.dataset.name || el.type === "text") return;
  setOption(el.dataset.name, el.type === "checkbox" ? el.checked : el.value);
  render();
});

(async () => {
  view.innerHTML = `<div class="bone"></div><div class="bone"></div>`;
  tg?.ready();
  tg?.expand();
  tg?.disableVerticalSwipes?.();
  tg?.BackButton?.onClick(() => go(tab === "watch" ? "videos" : "make"));
  try {
    [S, C] = await Promise.all([api("state"), api("catalog")]);
  } catch (e) {
    document.getElementById("tabs").hidden = true;
    view.innerHTML = `<h1>Не получилось войти</h1><p>${esc(tg?.initData ? e.message : "Открой приложение из бота: кнопка «Приложение» слева от поля ввода.")}</p>`;
    return;
  }
  resetDraft();
  document.getElementById("dot").hidden = localStorage.getItem("news") === C.news[0].date;
  const want = new URLSearchParams(location.search).get("tab");
  if (want === "subs") return openSubs();
  go(["videos", "news", "me"].includes(want) ? want : "make");
})();
