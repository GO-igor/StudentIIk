// Главная: чат с Ишкой. Сообщения — в /api/chat, раз в 30 секунд /api/updates: напоминания, утренний брифинг
// и ответы, которых страница ещё не видела (перезагрузили во время ответа, написали из другой вкладки).
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const scroller = $("scroller"), messages = $("messages"), welcome = $("welcome"), page = document.querySelector(".chat-page");
  const form = $("composer"), input = $("input"), send = $("send"), counter = $("counter"), toBottom = $("to-bottom");
  const MAX = 2000, POLL = 30000, BUSY_POLL = 2500;
  const TOOLS = {
    get_schedule: "расписание", find_room: "аудитории", get_teacher: "преподаватели",
    check_travel_time: "дорога", find_food: "перекус", get_session: "сессия", get_events: "мероприятия",
    get_tpu_info: "справка о ТПУ",
    get_daily_brief: "брифинг", add_note: "заметки", add_homework_reminder: "напоминание о Д/З",
    list_notes: "заметки", delete_items: "удаление", group_announce: "объявление группе",
    group_add_homework: "Д/З группе", group_delete_post: "объявления группы",
  };
  // тонкие значки вместо эмодзи (линии 24×24, цвет — от текста)
  const ICONS = {
    bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  };
  const SUGGESTIONS = [ // как в макете главной; \n — перенос строки на кнопке, в чат уходит пробелом
    "Что завтра по\nпарам?",
    "Как найти\n234 в ГК?",
    "Где перекусить\nна перерыве?",
    "Напомни завтра\nв 9:00 прийти\nв деканат",
    "Мои заметки",
    "Сколько\nдо сессии?",
  ];
  const STAROSTA = "Объяви группе: собрание в пятницу в 15:00";

  let user = null, sending = false, polling = false, typingEl = null;
  let lastN = 0; // номер последнего показанного события из истории на сервере
  let gen = 0;   // растёт при «Новый чат»: ответы на запросы до сброса не показываем
  let sid = null; // номер входа: сменился — в другой вкладке вошли заново, куки уже от другого разговора
  let soon = null;
  let failed = null; // сообщение, ответ на которое не дошёл: если сервер его всё-таки получил, оно придёт в опросе

  function sameLogin(data) {
    if (sid && data.sid && data.sid !== sid) {
      location.reload();
      return false;
    }
    return true;
  }

  function busyNow() {
    $("reset").disabled = sending || !!typingEl; // сброс подождал бы ответа: пока Ишка отвечает, кнопка неактивна
  }

  // ---------- вывод ----------
  function linkify(text) {
    // текст ответа — только как текст; ссылки — отдельными узлами <a>
    const frag = document.createDocumentFragment();
    const re = /https?:\/\/[^\s<>"«»]+[^\s<>"«».,;:!?)]/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      frag.append(text.slice(last, m.index));
      const a = document.createElement("a");
      a.href = m[0];
      a.textContent = m[0];
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      frag.append(a);
      last = m.index + m[0].length;
    }
    frag.append(text.slice(last));
    return frag;
  }

  // ответ Ишки: блоки ```код``` — <pre><code>, `код` в строке — <code>, остальное как linkify; всё только как текст
  function rich(text) {
    const frag = document.createDocumentFragment();
    // ``` — только в начале строки; первая строка — язык, только если в ней одно слово («```python»), иначе это уже код
    const re = /^```(?:[\w+#.-]*[ \t]*\r?\n)?([\s\S]*?)\r?\n?```[ \t]*$(?:\r?\n)?/gm;
    let last = 0, m;
    const inline = (part) => {
      part.split(/(```[^`\n]+```|`[^`\n]+`)/).forEach((p, i) => {
        if (i % 2) frag.append(el("code", "", p.replace(/^`+|`+$/g, "")));
        else frag.append(linkify(p));
      });
    };
    while ((m = re.exec(text))) {
      inline(text.slice(last, m.index).replace(/\r?\n$/, ""));
      const pre = el("pre", "code");
      pre.append(el("code", "", m[1]));
      frag.append(pre);
      last = m.index + m[0].length;
    }
    inline(text.slice(last));
    return frag;
  }

  function nearBottom() {
    return scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
  }

  // автопрокрутка — мгновенно: плавная не успевает за новыми сообщениями и оставляет их под полем ввода
  function scrollDown(stick) {
    if (!stick) return toBottom.classList.toggle("show", !nearBottom());
    scroller.scrollTop = scroller.scrollHeight;
    requestAnimationFrame(() => { scroller.scrollTop = scroller.scrollHeight; });
  }

  // новое сообщение — перед «Ишка печатает», чтобы точки оставались последними
  function put(row) {
    const stick = nearBottom();
    if (typingEl) messages.insertBefore(row, typingEl);
    else messages.append(row);
    return stick;
  }

  // пустой чат: приветствие, а поле ввода — сразу под примерами (класс welcome-mode)
  function setWelcome(on) {
    welcome.hidden = !on;
    page.classList.toggle("welcome-mode", on);
  }

  function hideWelcome() {
    setWelcome(false);
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "ico");
    svg.setAttribute("aria-hidden", "true");
    svg.innerHTML = ICONS[name]; // только свои строки из ICONS, не текст сообщений
    return svg;
  }

  function ishkaPic() {
    const img = el("img", "pic");
    img.src = "/static/img/ishka.svg";
    img.alt = "";
    return img;
  }

  function addUser(text, at) {
    if (at && failed && failed.text === text) { // сервер получил сообщение, хотя ответ до страницы не дошёл
      failed.row.remove();
      failed.fb.remove();
      failed = null;
    }
    hideWelcome();
    const row = el("div", "msg user");
    const body = el("div", "body");
    const bubble = el("div", "bubble");
    bubble.append(linkify(text));
    body.append(bubble, el("div", "meta", at || timeNow()));
    row.append(body);
    scrollDown(put(row) || !at); // своё новое сообщение — всегда вниз, пришедшее из другой вкладки — как ответы
    return row;
  }

  function addReminder(text) {
    hideWelcome();
    const row = el("div", "reminder");
    const span = el("span", "text");
    span.append(linkify(text.replace(/^⏰\s*/, "")));
    const bell = icon("bell");
    bell.classList.add("bell");
    row.append(bell, span);
    scrollDown(put(row));
  }

  function addIshka(ev, onRetry) {
    if (!ev.text) return null; // запретная фраза с пустым ответом: Ишка промолчал
    hideWelcome();
    const row = el("div", `msg ishka ${ev.kind}${ev.brief ? " brief" : ""}`);
    const body = el("div", "body");
    const bubble = el("div", "bubble");
    if (ev.brief) {
      const title = el("span", "brief-title");
      title.append(icon("sun"), "Утренний брифинг");
      bubble.append(title);
    }
    bubble.append(rich(ev.text));
    if (ev.kind === "fallback" && ev.error) {
      bubble.append(el("span", "err-detail", ev.error));
    }
    if (onRetry) {
      const b = el("button", "retry", "Повторить");
      b.type = "button";
      b.addEventListener("click", () => { if (onRetry() !== false) row.remove(); });
      bubble.append(b);
    }
    const meta = el("div", "meta");
    meta.append(el("span", "", ev.at || timeNow()));
    const seen = new Set();
    for (const t of ev.tools || []) {
      const label = TOOLS[t] || t;
      if (seen.has(label)) continue;
      seen.add(label);
      const chip = el("span", "tool", label);
      chip.title = "Ишка взял это из базы, а не придумал";
      meta.append(chip);
    }
    body.append(bubble, meta);
    row.append(ishkaPic(), body);
    scrollDown(put(row));
    return row;
  }

  function render(ev) {
    if (ev.n) {
      if (ev.n <= lastN) return; // уже на странице
      lastN = ev.n;
    }
    if (ev.kind === "user") addUser(ev.text, ev.at);
    else if (ev.kind === "reminder") { addReminder(ev.text); attention("Напоминание"); }
    else addIshka(ev);
  }

  function showTyping(on, force) {
    if (on) {
      const stick = force || nearBottom();
      if (!typingEl) {
        typingEl = el("div", "msg ishka typing");
        typingEl.setAttribute("aria-label", "Ишка печатает");
        const bubble = el("div", "bubble");
        bubble.append(el("span", "dot"), el("span", "dot"), el("span", "dot"));
        const body = el("div", "body");
        body.append(bubble);
        typingEl.append(ishkaPic(), body);
      }
      // уже есть — переносим в конец, под новый вопрос (если и так последние, не трогаем: анимация не повторится)
      if (messages.lastElementChild !== typingEl) messages.append(typingEl);
      scrollDown(stick);
    } else if (!on && typingEl) {
      typingEl.remove();
      typingEl = null;
    }
    busyNow();
  }

  function timeNow() {
    return new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }

  let toastTimer = null;
  function toast(text) {
    const t = $("toast");
    t.textContent = text;
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), 2600);
  }

  // заголовок вкладки мигает, пока страница скрыта
  const baseTitle = document.title;
  function attention(text) {
    if (!document.hidden) return;
    document.title = `${text} — Ишка`;
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      document.title = baseTitle;
      poll();
    }
  });

  // ---------- пользователь ----------
  function showUser(me) {
    user = me.user;
    $("vk-connect").hidden = user.guest;
    $("user-name").textContent = user.guest ? "Гость" : user.name;
    const sub = $("user-sub");
    sub.textContent = "";
    if (user.guest) {
      sub.textContent = "без входа";
    } else {
      sub.append(user.group);
      if (user.role === "starosta") sub.append(el("span", "badge", "староста"));
    }
    $("user-chip").title = user.guest ? "Вход без аккаунта"
      : `${user.name} (${user.login}), группа ${user.group}` + (user.subgroup ? `, подгруппа ${user.subgroup}` : "");
    if (me.notice) {
      $("notice-text").textContent = me.notice.replace(/^⚠️\s*/, "");
      $("notice").hidden = false;
    }
    const list = $("suggestions");
    list.textContent = "";
    const items = SUGGESTIONS.slice(0, user.role === "starosta" ? 5 : 6);
    if (user.role === "starosta") items.push(STAROSTA);
    items.forEach((text) => {
      const b = el("button", "suggestion", text);
      b.type = "button";
      b.addEventListener("click", () => ask(text.replace(/\n/g, " ")));
      list.append(b);
    });
  }

  function toLogin() {
    location.replace("/login");
  }

  // ---------- разговор ----------
  async function ask(text) {
    text = text.trim();
    if (!text || sending) return;
    if (text.length > MAX) {
      toast(`Не больше ${MAX} символов`);
      return;
    }
    sending = true;
    updateSend();
    const row = addUser(text), mine = gen;
    input.value = "";
    autosize();
    showTyping(true, true);
    try {
      // after: в ответе будет и то, что пришло, пока сообщение ждало очереди (например, брифинг)
      const data = await Api.post("/api/chat", { text, after: lastN });
      if (mine !== gen || !sameLogin(data)) return; // пока ждали, начали заново или вошли в другой вкладке
      if (data.at) row.querySelector(".meta").textContent = data.at; // время по часам Ишки, как в истории
      showTyping(false);
      for (const ev of data.events) {
        if (ev.n === data.n) lastN = Math.max(lastN, ev.n); // само сообщение уже на странице
        else render(ev);
      }
    } catch (err) {
      showTyping(false);
      if (err.status === 401) return toLogin();
      if (mine !== gen) return;
      const fb = addIshka({ kind: "fallback", text: "Не получилось отправить сообщение", error: err.message }, () => {
        if (sending) {
          toast("Дождись ответа Ишки и нажми ещё раз");
          return false;
        }
        failed = null;
        row.remove();
        ask(text);
      });
      failed = { text: text.normalize("NFC"), row, fb };
    } finally {
      sending = false;
      updateSend();
      input.focus();
    }
  }

  async function poll() {
    if (polling || sending || !user) return;
    polling = true;
    clearTimeout(soon);
    const mine = gen;
    // брифинг собирает модель: если ответ долгий, показываем, что Ишка печатает
    const slow = setTimeout(() => showTyping(true), 1500);
    try {
      const data = await Api.get(`/api/updates?after=${lastN}`);
      clearTimeout(slow);
      if (mine !== gen || !sameLogin(data)) return;
      data.events.forEach(render);
      // занято не своим сообщением: Ишка отвечает на вопрос, отправленный до перезагрузки или из другой вкладки
      if (!sending) {
        showTyping(data.busy);
        if (data.busy) soon = setTimeout(poll, BUSY_POLL);
      }
    } catch (err) {
      clearTimeout(slow);
      if (!sending) showTyping(false);
      if (err.status === 401) toLogin();
    } finally {
      polling = false;
    }
  }

  // ---------- поле ввода ----------
  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 168) + "px";
  }

  function updateSend() {
    const n = input.value.length;
    send.disabled = sending || !input.value.trim() || n > MAX;
    busyNow();
    counter.textContent = n > MAX - 300 ? `${n} / ${MAX}` : "";
    counter.className = n > MAX ? "over" : "";
  }

  input.addEventListener("input", () => { autosize(); updateSend(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      ask(input.value);
    }
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    ask(input.value);
  });

  // ---------- кнопки ----------
  scroller.addEventListener("scroll", () => toBottom.classList.toggle("show", !nearBottom()));
  toBottom.addEventListener("click", () => scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" }));

  $("vk-connect").addEventListener("click", async () => {
    const button = $("vk-connect"), notice = $("vk-instructions");
    button.disabled = true;
    try {
      const { code, group_id } = await Api.post("/api/vk/code");
      notice.textContent = `Отправь в личные сообщения сообщества Ишки команду /link ${code}. Код действует 10 минут. Для отключения отправь /stop.`;
      if (group_id) {
        const community = el("a", "", "Открыть сообщения сообщества");
        community.href = "https://vk.me/club" + group_id;
        community.target = "_blank";
        community.rel = "noopener noreferrer";
        notice.append(" ", community);
      }
      notice.hidden = false;
      scroller.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      if (err.status === 401) return toLogin();
      toast(err.message);
    } finally {
      button.disabled = false;
    }
  });

  $("logout").addEventListener("click", async (e) => {
    e.currentTarget.disabled = true;
    try {
      await Api.post("/api/logout");
    } finally {
      toLogin();
    }
  });

  const modal = $("modal"), modalOk = $("modal-ok");
  function openModal() {
    modal.classList.add("show");
    page.inert = true; // пока открыт вопрос, остальная страница недоступна (Tab, Enter в поле ввода)
    modalOk.focus();
  }
  function closeModal() {
    if (modalOk.disabled) return; // уже сбрасываем
    modal.classList.remove("show");
    page.inert = false;
    $("reset").focus();
  }
  $("reset").addEventListener("click", openModal);
  $("modal-cancel").addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => { if (e.target === modal) closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && modal.classList.contains("show")) closeModal(); });
  modalOk.addEventListener("click", async () => {
    if (sending || typingEl) { // окно открыли раньше, чем Ишка начал отвечать
      toast("Дождись ответа Ишки");
      return closeModal();
    }
    modalOk.disabled = true;
    try {
      await Api.post("/api/reset");
      gen++;
      clearTimeout(soon);
      showTyping(false);
      messages.textContent = "";
      setWelcome(true);
      toast("Начали новый чат");
    } catch (err) {
      if (err.status === 401) return toLogin();
      toast(err.message);
    } finally {
      modalOk.disabled = false;
      modal.classList.remove("show");
      page.inert = false;
      input.focus();
    }
  });
  // маскот подпрыгивает по нажатию (наведение — в CSS)
  const mascot = $("mascot");
  mascot.addEventListener("click", () => {
    mascot.classList.remove("jump");
    void mascot.offsetWidth; // заново запустить анимацию
    mascot.classList.add("jump");
  });
  mascot.addEventListener("animationend", (e) => { if (e.target.classList.contains("mascot-svg")) mascot.classList.remove("jump"); });
  $("notice-login").addEventListener("click", async (e) => {
    e.preventDefault();
    try { await Api.post("/api/logout"); } finally { toLogin(); }
  });

  // ---------- старт ----------
  (async function start() {
    let me;
    try {
      me = await Api.get("/api/me");
    } catch (err) {
      if (err.status === 401) return toLogin();
      addIshka({ kind: "fallback", text: "Не получилось загрузить чат", error: err.message });
      return;
    }
    sid = me.sid;
    showUser(me);
    if (me.history.length) {
      me.history.forEach(render);
      scrollDown(true);
    } else if (!me.busy) {
      setWelcome(true);
    }
    if (me.busy) showTyping(true, true); // перезагрузили во время ответа: ответ придёт в poll()
    input.focus();
    poll();
    setInterval(poll, POLL);
  })();
})();
