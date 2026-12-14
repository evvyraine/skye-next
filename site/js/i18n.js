function currentLang() {
  return localStorage.getItem("skye-lang") === "en" ? "en" : "ru";
}

function applyI18n() {
  const lang = currentLang();
  document.documentElement.lang = lang;
  document.title =
    lang === "en" ? "Skye — your AI agent in Telegram" : "Skye — ваш ИИ-агент в Telegram";
  document.querySelectorAll("[data-en]").forEach((el) => {
    el.dataset.ru ??= el.textContent;
    el.textContent = el.dataset[lang];
  });
  document.querySelectorAll("[data-label]").forEach((el) => {
    el.dataset.original ??= el.getAttribute("aria-label");
    el.setAttribute("aria-label", lang === "en" ? el.dataset.label : el.dataset.original);
  });
  document.querySelectorAll("[data-doc-page]").forEach((el) => {
    el.href = `https://evvyraine.github.io/skye-next/${lang}/${el.dataset.docPage}.html`;
  });
}
