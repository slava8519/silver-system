import {uiText} from "./workspace-language.js";
const examples = {
  work: {
    question: uiText("В какие планы входит проверка восстановления базы?"),
    start: uiText("Проверить восстановление базы"),
    relation: uiText("входит в план"),
    target: uiText("Запуск Маяка"),
    explanation: uiText("У этой задачи две связи с планами. Выберите «Запуск Маяка» или «План недели». Источник в каждом случае ведёт в тот план, куда добавили задачу.")
  },
  personal: {
    question: uiText("Какие дела записаны прямо в направлении «Личное»?"),
    start: uiText("Личное"),
    relation: uiText("содержит задачу"),
    target: uiText("Забрать дорожный набор"),
    explanation: uiText("Откройте задачу из направления. Её карточка указывает на «Личное». От самой задачи можно перейти к плану «Подготовка к поездке».")
  },
  perfume: {
    question: uiText("К какому проекту относится сравнение кедровых проб?"),
    start: uiText("Сравнить кедровые пробы"),
    relation: uiText("относится к проекту"),
    target: uiText("Выпуск кедровой серии"),
    explanation: uiText("Проект указан в карточке задачи. Откройте основание этой связи, чтобы увидеть строку с проектом. Из проекта можно перейти к его направлению «Парфюмерия».")
  }
};

export function relationMapHelp(params) {
  const page = document.createElement("article");
  page.className = "activity-guide";
  page.innerHTML = `
    <a class="back-link" href="#map">${uiText("← К карте связей")}</a>
    <header><h1>${uiText("Как читать карту связей")}</h1>
      <p>${uiText("Карта показывает, с чем связана выбранная карточка и где записана каждая связь. Например, от задачи можно пройти к её проекту или найти планы, в которые её включили.")}</p>
    </header>
    <section class="guide-links">
      <h2>${uiText("С чего начать")}</h2>
      <dl>
        <div><dt>${uiText("Помните название")}</dt><dd>${uiText("Введите его или другое имя карточки в поиск по карте. При совпадении названий сверьте тип и путь.")}</dd></div>
        <div><dt>${uiText("Знаете направление")}</dt><dd>${uiText("Выберите его на карте. Проекты, заметки и самостоятельные задачи собраны в отдельные группы. Число у группы показывает, сколько в ней связей. Откройте группу, чтобы просмотреть остальные записи.")}</dd></div>
        <div><dt>${uiText("Ищете основание")}</dt><dd>${uiText("У связи откройте источник. Путь и номер строки указывают, в какой Markdown-карточке сохранена ссылка. Она может находиться и в карточке на другом конце связи.")}</dd></div>
      </dl>
    </section>
    <section class="guide-links">
      <h2>${uiText("Что означает связь")}</h2>
      <dl>
        <div><dt>${uiText("Проект или направление")}</dt><dd>${uiText("Принадлежность хранится в самой карточке. Задача может относиться к проекту либо непосредственно к направлению. Роли людей и состав команд можно проверить в разделе «Люди».")}</dd></div>
        <div><dt>${uiText("Участие в плане")}</dt><dd>${uiText("Карта показывает прямой выбор работы или проекта в плане. Для закрытого плана источником служит сохранённый снимок его состава. Гант и доска OKR дают подробности по зависимостям работ и ключевым результатам.")}</dd></div>
        <div><dt>${uiText("Записи без направления")}</dt><dd>${uiText("Проект или заметку можно оставить без направления. Записи, в которых ссылка на направление указана, но её адресат недоступен, собраны отдельно. Источник поможет проверить такую ссылку.")}</dd></div>
      </dl>
    </section>
    <section class="guide-example">
      <h2>${uiText("Три маршрута по учебному хранилищу")}</h2>
      <fieldset><legend class="sr-only">${uiText("Пример связи")}</legend>
        <label><input type="radio" name="map-example" value="work" checked><span>${uiText("ИТ")}</span></label>
        <label><input type="radio" name="map-example" value="personal"><span>${uiText("Личное")}</span></label>
        <label><input type="radio" name="map-example" value="perfume"><span>${uiText("Парфюмерия")}</span></label>
      </fieldset>
      <div aria-live="polite">
        <p class="guide-selection"></p>
        <div class="guide-route">
          <strong class="guide-origin"></strong><span class="guide-arrow" aria-hidden="true"></span>
          <span class="guide-path"></span><span class="guide-arrow" aria-hidden="true"></span>
          <strong class="guide-destination"></strong>
        </div>
        <p class="map-example-explanation"></p>
      </div>
    </section>
    <section class="guide-changes">
      <h2>${uiText("Как вернуться")}</h2>
      <p>${uiText("Ссылка «К карте связей» вернёт вас туда, откуда вы открыли справку. При переходах по карте кнопка «Назад» браузера возвращает предыдущую карточку, группу или результаты поиска.")}</p>
    </section>`;
  const query = params.toString();
  const back = page.querySelector(".back-link");
  if (query) back.href = "#map?" + query;
  back.addEventListener("click", event => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey || history.state?.mapParent !== back.hash) return;
    event.preventDefault();
    history.back();
  });
  function showExample(key) {
    const example = examples[key];
    page.querySelector(".guide-selection").textContent = example.question;
    page.querySelector(".guide-origin").textContent = example.start;
    page.querySelector(".guide-path").textContent = example.relation;
    page.querySelector(".guide-destination").textContent = example.target;
    page.querySelector(".map-example-explanation").textContent = example.explanation;
  }
  page.querySelector("fieldset").addEventListener("change", event => showExample(event.target.value));
  showExample("work");
  return page;
}
