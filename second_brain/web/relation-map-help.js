import {uiText} from "./workspace-language.js";
import {el, link, node} from "./shared/dom.js";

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

function dlEntry(title, body) {
  return el("div", null, el("dt", {text: title}), el("dd", {text: body}));
}

export function relationMapHelp(params) {
  const query = params.toString();
  const back = link(uiText("← К карте связей"), query ? "#map?" + query : "#map", "back-link");
  back.addEventListener("click", event => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey || history.state?.mapParent !== back.hash) return;
    event.preventDefault();
    history.back();
  });

  const selection = node("p", "guide-selection");
  const origin = node("strong", "guide-origin");
  const relPath = node("span", "guide-path");
  const destination = node("strong", "guide-destination");
  const explanation = node("p", "map-example-explanation");

  const fieldset = el("fieldset", null,
    el("legend", {className: "sr-only", text: uiText("Пример связи")}),
    el("label", null, el("input", {type: "radio", name: "map-example", value: "work", checked: true}), node("span", "", uiText("ИТ"))),
    el("label", null, el("input", {type: "radio", name: "map-example", value: "personal"}), node("span", "", uiText("Личное"))),
    el("label", null, el("input", {type: "radio", name: "map-example", value: "perfume"}), node("span", "", uiText("Парфюмерия")))
  );

  const page = el("article", {className: "activity-guide"},
    back,
    el("header", null,
      el("h1", {text: uiText("Как читать карту связей")}),
      el("p", {text: uiText("Карта показывает, с чем связана выбранная карточка и где записана каждая связь. Например, от задачи можно пройти к её проекту или найти планы, в которые её включили.")})
    ),
    el("section", {className: "guide-links"},
      el("h2", {text: uiText("С чего начать")}),
      el("dl", null,
        dlEntry(uiText("Помните название"), uiText("Введите его или другое имя карточки в поиск по карте. При совпадении названий сверьте тип и путь.")),
        dlEntry(uiText("Знаете направление"), uiText("Выберите его на карте. Проекты, заметки и самостоятельные задачи собраны в отдельные группы. Число у группы показывает, сколько в ней связей. Откройте группу, чтобы просмотреть остальные записи.")),
        dlEntry(uiText("Ищете основание"), uiText("У связи откройте источник. Путь и номер строки указывают, в какой Markdown-карточке сохранена ссылка. Она может находиться и в карточке на другом конце связи."))
      )
    ),
    el("section", {className: "guide-links"},
      el("h2", {text: uiText("Что означает связь")}),
      el("dl", null,
        dlEntry(uiText("Проект или направление"), uiText("Принадлежность хранится в самой карточке. Задача может относиться к проекту либо непосредственно к направлению. Роли людей и состав команд можно проверить в разделе «Люди».")),
        dlEntry(uiText("Участие в плане"), uiText("Карта показывает прямой выбор работы или проекта в плане. Для закрытого плана источником служит сохранённый снимок его состава. Гант и доска OKR дают подробности по зависимостям работ и ключевым результатам.")),
        dlEntry(uiText("Записи без направления"), uiText("Проект или заметку можно оставить без направления. Записи, в которых ссылка на направление указана, но её адресат недоступен, собраны отдельно. Источник поможет проверить такую ссылку."))
      )
    ),
    el("section", {className: "guide-example"},
      el("h2", {text: uiText("Три маршрута по учебному хранилищу")}),
      fieldset,
      el("div", {"aria-live": "polite"},
        selection,
        el("div", {className: "guide-route"},
          origin,
          el("span", {className: "guide-arrow", "aria-hidden": "true"}),
          relPath,
          el("span", {className: "guide-arrow", "aria-hidden": "true"}),
          destination
        ),
        explanation
      )
    ),
    el("section", {className: "guide-changes"},
      el("h2", {text: uiText("Как вернуться")}),
      el("p", {text: uiText("Ссылка «К карте связей» вернёт вас туда, откуда вы открыли справку. При переходах по карте кнопка «Назад» браузера возвращает предыдущую карточку, группу или результаты поиска.")})
    )
  );

  function showExample(key) {
    const example = examples[key];
    selection.textContent = example.question;
    origin.textContent = example.start;
    relPath.textContent = example.relation;
    destination.textContent = example.target;
    explanation.textContent = example.explanation;
  }
  fieldset.addEventListener("change", event => showExample(event.target.value));
  showExample("work");
  return page;
}
