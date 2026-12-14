"use strict";

const { play, setEnabled, setVolume, marquee, counters } = SkyeEffects;

const THEME_KEY = "skye-theme";
const LANG_KEY = "skye-lang";
const SOUND_KEY = "skye-sound";

function storedTheme() {
  const value = localStorage.getItem(THEME_KEY);
  return value === "dark" || value === "light" ? value : null;
}

function systemTheme() {
  return matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function preferredTheme() {
  return storedTheme() ?? systemTheme();
}

function withoutTransitions(apply) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
    apply();
    return;
  }
  const style = document.createElement("style");
  style.textContent = "*,*::before,*::after{transition:none !important}";
  document.head.append(style);
  apply();
  // Read a layout value so the new theme commits while the override is
  // still active, then drop it on the next frame.
  void document.body.offsetHeight;
  requestAnimationFrame(() => requestAnimationFrame(() => style.remove()));
}

function applyTheme(theme, persist = true) {
  withoutTransitions(() => {
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]').content =
      theme === "dark" ? "#000000" : "#fbfaf2";
    document.querySelector('[data-action="theme"]').setAttribute("aria-pressed", theme === "dark");
  });
  if (persist) localStorage.setItem(THEME_KEY, theme);
}

function applySound(on) {
  document.documentElement.dataset.sound = on ? "on" : "off";
  document.querySelector('[data-action="sound"]').setAttribute("aria-pressed", on);
  localStorage.setItem(SOUND_KEY, on ? "on" : "off");
  setEnabled(on);
}

function bootPreferences() {
  applyTheme(preferredTheme(), false);
  document.documentElement.lang = currentLang() === "en" ? "en" : "ru";
  const soundOn = localStorage.getItem(SOUND_KEY) === "on";
  applySound(soundOn);
  setVolume(0.62);
}

function wireHeader() {
  const langBtn = document.querySelector("[data-action='lang']");
  const themeBtn = document.querySelector("[data-action='theme']");
  const soundBtn = document.querySelector("[data-action='sound']");
  const menuBtn = document.querySelector("[data-action='menu']");
  const nav = document.querySelector(".nav-links");

  const setMenu = (open) => {
    nav?.classList.toggle("is-open", open);
    menuBtn?.setAttribute("aria-expanded", open ? "true" : "false");
  };

  langBtn?.addEventListener("click", () => {
    const next = currentLang() === "ru" ? "en" : "ru";
    localStorage.setItem(LANG_KEY, next);
    applyI18n();
    window.dispatchEvent(new Event("skye-i18n"));
  });

  themeBtn?.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next);
  });

  soundBtn?.addEventListener("click", () => {
    const on = document.documentElement.dataset.sound !== "on";
    applySound(on);
    if (on) play("ready");
  });

  menuBtn?.addEventListener("click", () => {
    const open = !nav?.classList.contains("is-open");
    setMenu(open);
    play(open ? "bloom" : "droplet");
  });

  nav?.addEventListener("click", (event) => {
    if (event.target instanceof Element && event.target.closest("a")) setMenu(false);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !nav?.classList.contains("is-open")) return;
    setMenu(false);
    menuBtn?.focus();
  });

  document.addEventListener("click", (event) => {
    if (!nav?.classList.contains("is-open")) return;
    const target = event.target;
    const insideNav = target instanceof Node && nav.contains(target);
    const insideButton = menuBtn?.contains(target);
    if (insideNav || insideButton) return;
    setMenu(false);
  });
}

const examples = {
  ru: [
    [
      "С утра падает выручка. Сверь заказы с рекламой и выясни, что случилось.",
      "Просел только мобильный сайт. После 10:15 на нём перестали проходить оплаты. Реклама приводит столько же людей, как вчера. В Notion оставила разбивку по часам.",
      "Сверила заказы из CRM с расходами в Google Ads",
      "Взяла сеансы из Google Analytics и сравнила конверсию по устройствам в Python",
      "Собрала отчёт в Notion",
    ],
    [
      "Проверь, что можно выпустить в пятницу. Подготовь анонс по нашим правилам.",
      "Поиск и фильтры готовы. Экспорт пока не прошёл тесты, его в анонс не включила. Черновик уже в Notion.",
      "Сверила задачи в Linear с изменениями на GitHub",
      "Проверила результаты тестов",
      "Передала черновик агенту-редактору с навыком «Анонсы»",
    ],
    [
      "Скай, напомни, кто у нас спасает «Титаник»? И маякни, если сроки поплывут.",
      "«Титаник» у нас всё ещё новый сайт 🙂 Лена отвечает за дизайн, Миша за вёрстку. По утрам буду проверять сроки и писать сюда, если что-то отстаёт.",
      "Вспомнила прозвище проекта в группе",
      "Нашла ответственных в переписке и сверила план в Notion",
      "Настроила проверку каждый день в 9:00",
    ],
    [
      "У блога растёт трафик, а доход от рекламы падает. Разберись и предложи, что проверить первым.",
      "Новые читатели приходят на мобильные инструкции. После смены шаблона там вдвое меньше показов на страницу. Я бы начала с рекламного блока под первым абзацем.",
      "Выгрузила показы и доход из Google AdSense",
      "Сопоставила страницы с данными Google Analytics",
      "Сравнила в Python показатели до и после смены шаблона",
    ],
    [
      "По понедельникам проверяй тарифы конкурентов из нашей таблицы. Если что-то поменяется, пришли ссылки и разницу в цене.",
      "У одного сервиса цена за место выросла с 12 до 15 долларов в месяц. Обновила таблицу в Notion и приложила ссылку на новый тариф. Остальные цены прежние.",
      "Взяла список конкурентов из Notion",
      "Нашла через Exa страницы тарифов и сверила условия оплаты",
      "Сохранила новые цены и назначила проверку на следующий понедельник",
    ],
  ],
  en: [
    [
      "Revenue is down this morning. Compare orders with ad spend and find out why.",
      "Only mobile sales dropped. Payments stopped going through at 10:15. Ad traffic is steady. I put the hourly breakdown in Notion.",
      "Matched CRM orders with Google Ads spend",
      "Used Google Analytics sessions to compare conversion by device in Python",
      "Published the report in Notion",
    ],
    [
      "Check what we can ship on Friday. Draft the announcement in our usual style.",
      "Search and filters are ready. Export hasn’t passed tests yet, so I left it out. The draft is in Notion.",
      "Matched Linear issues to GitHub changes",
      "Checked test results",
      "Sent the draft to the editor agent with your release notes skill",
    ],
    [
      "Skye, who’s rescuing the Titanic again? Let us know if the dates slip.",
      "The Titanic is still our new website 🙂 Lena has design and Mike has frontend. I’ll check every morning and post here if we fall behind.",
      "Recalled the team nickname for the project",
      "Matched names in the chat to the Notion plan",
      "Scheduled a daily check at 9 am",
    ],
    [
      "Blog traffic is up but ad revenue is down. Find out why and tell me what to check first.",
      "New readers are landing on mobile guides. Impressions per page halved after the template change. I’d check the ad slot below the first paragraph first.",
      "Pulled impressions and revenue from Google AdSense",
      "Matched pages to Google Analytics data",
      "Compared metrics before and after the template change in Python",
    ],
    [
      "Check our competitors’ pricing every Monday. If anything changes, send me the links and price differences.",
      "One service went from $12 to $15 per seat per month. I updated the Notion table and linked the new plan. The other prices haven’t changed.",
      "Read the competitor list in Notion",
      "Found pricing pages with Exa and checked billing terms",
      "Saved the new prices and scheduled another check for next Monday",
    ],
  ],
};

const tasks = [...document.querySelectorAll("#tasks button")];
function showTask(index) {
  tasks.forEach((button, i) => button.setAttribute("aria-pressed", i === index));
  const [ask, reply, ...steps] = examples[currentLang()][index];
  document.querySelector(".ask").textContent = ask;
  document.querySelector(".reply").textContent = reply;
  document.querySelector(".work ol").replaceChildren(
    ...steps.map((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      return li;
    }),
  );
  const frame = document.querySelector(".app-frame");
  const results =
    currentLang() === "en"
      ? [
          "Mobile payments dropped at 10:15",
          "Release notes draft",
          "Daily check at 9 am",
          "Half as many impressions per page",
          "Price change: +$3 per seat",
        ]
      : [
          "Спад мобильных оплат в 10:15",
          "Черновик анонса релиза",
          "Ежедневная проверка в 9:00",
          "Вдвое меньше показов на страницу",
          "Цена за место выросла на 3 доллара",
        ];
  const icons = [null, "notion-icon", "google-calendar", "google-analytics", "exa"];
  const icon = frame.querySelector(".result img");
  icon.hidden = index === 0;
  if (index) icon.src = `assets/${icons[index]}.svg`;
  frame.querySelector(".result svg").style.display = index ? "none" : "block";
  frame.querySelector(".result span").textContent = results[index];
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
    frame.getAnimations({ subtree: true }).forEach((animation) => animation.cancel());
    const sequence = [
      frame.querySelector(".ask"),
      ...frame.querySelectorAll("li"),
      frame.querySelector(".result"),
      frame.querySelector(".reply"),
    ];
    sequence.forEach((el, i) => {
      const delay = 200 * i;
      el.animate(
        [
          { opacity: 0, transform: "translateY(6px)" },
          { opacity: 1, transform: "none" },
        ],
        { duration: 300, delay, fill: "backwards" },
      );
    });
  }
}

const source = document.querySelector("#source");
const destination = document.querySelector("#destination");
const output = document.querySelector("output");
const copy = document.querySelector(".copy");
let resetCopy;
function buildTask() {
  const en = currentLang() === "en";
  const inputs = en
    ? ["customer emails in Gmail", "new issues on GitHub", "support threads in Slack"]
    : [
        "письма клиентов в Gmail",
        "новые обращения на GitHub",
        "обсуждения в канале поддержки в Slack",
      ];
  const outputs = en
    ? [
        "update the bugs table in Notion",
        "file an issue for each bug in Linear",
        "send me the top issues in Telegram",
      ]
    : [
        "обнови таблицу ошибок в Notion",
        "заведи по задаче на каждую ошибку в Linear",
        "пришли мне список главных проблем в Telegram",
      ];
  output.value = en
    ? `Every morning, review ${inputs[source.selectedIndex]}, group duplicate reports and ${outputs[destination.selectedIndex]}.`
    : `Каждое утро проверяй ${inputs[source.selectedIndex]}, объединяй повторы и ${outputs[destination.selectedIndex]}.`;
  clearTimeout(resetCopy);
  copy.textContent = en ? "Copy task" : "Скопировать поручение";
}
copy.onclick = async () => {
  const en = currentLang() === "en";
  try {
    await navigator.clipboard.writeText(output.value);
    copy.textContent = en ? "Copied" : "Скопировано";
  } catch {
    window.getSelection().selectAllChildren(output);
    copy.textContent = en ? "Copy the selected text" : "Скопируйте выделенный текст";
  }
  clearTimeout(resetCopy);
  resetCopy = setTimeout(buildTask, 2400);
};
source.onchange = destination.onchange = buildTask;
tasks.forEach((button, index) => (button.onclick = () => showTask(index)));
window.addEventListener("skye-i18n", () => {
  showTask(tasks.findIndex((button) => button.matches("[aria-pressed=true]")));
  buildTask();
});

const motion = {
  reduced: () => matchMedia("(prefers-reduced-motion: reduce)").matches,
  fontsReady: () => document.fonts.ready,
  clamp: (x, min, max) => Math.max(min, Math.min(max, x)),
  once(root, run, options) {
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) {
        observer.disconnect();
        run();
      }
    }, options);
    observer.observe(root);
    return { destroy: () => observer.disconnect() };
  },
};

function wireAccordion(details) {
  const summary = details.querySelector("summary");
  const answer = details.querySelector("p");
  let animation;
  summary.addEventListener("click", (event) => {
    if (motion.reduced() && !animation) return;
    event.preventDefault();
    const opening = !details.open || details.classList.contains("closing");
    const start = details.getBoundingClientRect().height;
    animation?.cancel();
    details.open = true;
    details.classList.toggle("closing", !opening);
    const end =
      details.getBoundingClientRect().height -
      (opening ? 0 : answer.getBoundingClientRect().height);
    animation = details.animate(
      { height: [`${start}px`, `${end}px`] },
      {
        duration: motion.reduced() ? 0 : 280,
        easing: "cubic-bezier(.22,.8,.32,1)",
      },
    );
    const current = animation;
    current.finished.then(
      () => {
        if (current !== animation) return;
        details.open = opening;
        details.classList.remove("closing");
        animation = null;
      },
      () => {}, // A second click reversed the transition.
    );
  });
}

document.querySelectorAll(".faq details").forEach(wireAccordion);
bootPreferences();
applyI18n();
document.documentElement.dataset.ready = "1";
wireHeader();
document.querySelector(".secondary").onclick = () => showTask(0);
showTask(0);
buildTask();
marquee(document.querySelector('[data-moment="marquee-row"]'), { gap: 48 }, motion);
counters(document.querySelector(".limits"), {}, motion);

document.addEventListener("click", (event) => {
  if (event.target.closest(".cat")) play("bloom");
  else if (event.target.closest("button, summary, .btn")) play("droplet");
});
